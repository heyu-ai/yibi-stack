"""兩套實作比對時重現的缺陷（runner 層，記憶體 fake world）。每個測試都在修正前失敗。"""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pytest
from fakes import BRANCH, FakeWorld, SimulatedCrash, make_config
from harness import drive, new_store, run_once
from pr_autopilot import cli, resolve
from pr_autopilot.phases import Phase
from pr_autopilot.ports import AgentResultError, WorkResult
from pr_autopilot.state import State, StateStore, Status


class HardStop(BaseException):
    pass


def scenario(tmp_path: Path, **kw: object) -> FakeWorld:
    world = FakeWorld(tmp_path, commits=0, **kw)  # type: ignore[arg-type]
    world.cleanup_safe = {BRANCH}
    return world


def load(store: StateStore) -> State:
    state = store.load()
    assert state is not None
    return state


def accept(store: StateStore, world: FakeWorld, head: str) -> None:
    with store.lock():
        store.save(
            resolve.accept_remote_head(
                load(store), live_head=head, statement="看過了", now=world.clock.now()
            )
        )


# ------------------------------------------------------------ accept-head 不得沿用舊 review


def _stale_at_merge_approval(world: FakeWorld, store: StateStore) -> str:
    config = make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    new_head = world.external_push()
    world.local_head = new_head
    assert run_once(world, store, config).status is Status.BLOCKED
    assert load(store).pause["reason"] == "stale_head"  # type: ignore[index]
    return new_head


def test_accept_head_after_review_requires_human_review_and_never_reuses_old_reviews(
    tmp_path: Path,
) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    new_head = _stale_at_merge_approval(world, store)
    dispatched = dict(world.job_heads)
    comments = len(world.pr["comments"])

    accept(store, world, new_head)
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.status is Status.WAITING_HUMAN,
    )

    s = load(store)
    assert s.pause is not None and s.pause["kind"] == "human_review"
    assert s.reviewed_head != new_head
    assert world.job_heads == dispatched, "沒有為新 head 派 reviewer，就不能宣稱審過"
    assert len(world.pr["comments"]) == comments
    assert not any(new_head in c["body"] for c in world.pr["comments"])
    assert not s.pause["request"]["diff_range"].startswith("None")


def test_accept_head_while_awaiting_manual_merge_goes_back_through_every_gate(
    tmp_path: Path,
) -> None:
    """核准後、人類 merge 前 head 被推進：accept-head 不可只重綁 head 就請求 merge 核准。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.changed_paths = ["infra/main.tf"]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGED and r.status is Status.WAITING_HUMAN,
    )
    new_head = world.external_push()
    world.local_head = new_head
    assert run_once(world, store, config).status is Status.BLOCKED
    accept(store, world, new_head)
    assert load(store).phase is Phase.CI_REGISTERED

    asked: list[str] = []

    def human(st: StateStore, w: FakeWorld) -> str:
        from fakes import auto_human

        asked.append(str((load(st).pause or {}).get("kind")))
        return auto_human(st, w)

    drive(
        world,
        store,
        config,
        human=human,
        stop_on=lambda r: r.phase is Phase.MERGED and r.status is Status.WAITING_HUMAN,
    )
    assert [k for k in asked if k != "None"][:3] == ["human_review", "terraform_apply", "merge"]
    assert new_head in load(store).ci


def test_cli_accept_head_race_returns_json_error_not_traceback(tmp_path: Path) -> None:
    """鎖外檢查通過、鎖內狀態已改變：CLI 回 exit 2 與 JSON，不噴 traceback。"""
    world = scenario(tmp_path)
    store = StateStore(tmp_path / "state" / "pr-101.json", durable=False)
    _stale_at_merge_approval(world, store)

    def factory(_config: object) -> object:
        ports = world.ports()
        real = ports.github.view_pr

        class GH:
            def view_pr(self, pr: int) -> object:
                live = real(pr)
                accept(store, world, live.head_sha)  # 另一個人先 accept 了
                return live

        return dataclasses.replace(ports, github=GH())

    out = io.StringIO()
    rc = cli.main(
        ["accept-head", "--repo", "acme/widgets", "--state-dir", str(store.path.parent),
         "--pr", "101", "--statement", "看過了"],
        ports_factory=factory,
        out=out,
        cwd=tmp_path,
    )  # fmt: skip
    assert rc == 2
    assert "stale_head" in json.loads(out.getvalue().strip().splitlines()[-1])["error"]


def test_accept_head_outside_stale_head_is_refused(tmp_path: Path) -> None:
    """CLI 先查再取鎖：鎖內也必須再確認狀態仍是 stale_head，否則會倒退別人推進過的狀態。"""
    world, store = scenario(tmp_path), new_store(tmp_path)
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    with pytest.raises(ValueError, match="stale_head"):
        resolve.accept_remote_head(
            load(store), live_head="c99", statement="看過了", now=world.clock.now()
        )


# ------------------------------------------------------------ mid-review merge 的 follow-up 來源


def _merge_after_fix_commit(world: FakeWorld, *, checkout: str) -> dict[str, str]:
    """agent commit 完修復、尚未 push 時，人類 merge；checkout 依情境移走。"""
    seen: dict[str, str] = {}

    def act(w: FakeWorld) -> None:
        fix = w.local_head
        seen["fix"] = fix
        w.external_merge()
        if checkout == "main":  # gh pr merge：checkout 切到 main，本機分支仍在
            w.branch_heads[BRANCH] = fix
            w.branch, w.local_head = "main", w.origin_main
        elif checkout == "deleted":  # --delete-branch：本機分支也刪掉
            w.branch, w.local_head = "main", w.origin_main
        elif checkout == "stacked":
            w.branch_heads[BRANCH] = fix
            w.branch, w.local_head = "feat/stacked", w._commit(fix)

    world.on("git.remote_branch_sha", act, when=lambda w: w.counts["agent_work:review_fix"] == 1)
    return seen


@pytest.mark.parametrize("checkout", ["main", "stacked"])
def test_followup_uses_the_pr_branch_not_the_current_checkout(
    tmp_path: Path, checkout: str
) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    seen = _merge_after_fix_commit(world, checkout=checkout)
    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.WAITING_AGENT
          and r.phase is Phase.RETRO_WRITTEN)  # fmt: skip
    assert world.followup is not None, "未推送的修復不可只列成 issue 就結束"
    assert world.followup["source"] == seen["fix"]


def test_unlocatable_collected_fix_halts_instead_of_finishing(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    seen = _merge_after_fix_commit(world, checkout="deleted")
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.status in (Status.BLOCKED, Status.DONE),
    )
    s = load(store)
    assert s.status is Status.BLOCKED
    assert s.pause is not None and s.pause["reason"] == "followup_source_unverified"
    assert world.followup is None and world.counts["issue_create"] == 0

    world.branch_heads[BRANCH] = seen["fix"]  # 人類從 reflog 還原本機分支後重跑
    drive(world, store, make_config(), stop_on=lambda r: r.phase is Phase.RETRO_WRITTEN)
    assert world.followup is not None and world.followup["source"] == seen["fix"]


def test_fix_already_in_the_merged_head_needs_no_followup(tmp_path: Path) -> None:
    """push 已落地、done 尚未記錄就被殺，接著 PR 被 merge：修復已在 merge 內容裡。"""
    world, store = scenario(tmp_path), new_store(tmp_path)
    world.on(
        "git.push",
        lambda w: w.fault("git.push", HardStop(), after_effect=True),
        when=lambda w: w.counts["agent_work:review_fix"] == 1,
    )
    config = make_config()
    with pytest.raises(HardStop):  # drive 只接 SimulatedCrash，HardStop 會穿出來讓測試接手
        drive(world, store, config)
    world.external_merge()
    drive(world, store, config, stop_on=lambda r: r.phase is Phase.RETRO_WRITTEN)
    assert world.followup is None
    assert load(store).phase is Phase.RETRO_WRITTEN


def test_diverged_local_branch_is_not_used_as_followup_source(tmp_path: Path) -> None:
    """本機分支被 rebase／重設成非後代：不可把那段差異當修復搬走。"""
    world, store = scenario(tmp_path), new_store(tmp_path)

    def act(w: FakeWorld) -> None:
        w.external_merge()
        w.local_head = w._commit("b0")  # 與已推送的 head 分岔

    world.on("reviewers.poll", act)
    drive(world, store, make_config(), stop_on=lambda r: r.phase is Phase.RETRO_WRITTEN)
    assert world.followup is None


def test_merge_is_handled_before_looking_at_the_current_checkout(tmp_path: Path) -> None:
    """修復完成後 PR 已 merge、目前 checkout 停在舊 head：不可誤判成 no_fix_commit。"""
    world, store = scenario(tmp_path), new_store(tmp_path)
    config = make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.FIXES_PUSHED and r.status is Status.WAITING_AGENT,
    )
    s = load(store)
    assert s.fix is not None and s.head_sha is not None
    fix = world._commit(s.head_sha)
    key = next(k for k in world.agent_requests if k.startswith("fix:"))
    world.agent_done[key] = WorkResult(ok=True, payload={})
    world.external_merge()
    world.branch_heads[BRANCH] = fix
    world.branch, world.local_head = "main", s.head_sha

    drive(world, store, config, stop_on=lambda r: r.phase is Phase.RETRO_WRITTEN)

    assert world.followup is not None and world.followup["source"] == fix


def test_resumed_followup_does_not_adopt_a_branch_it_did_not_build(tmp_path: Path) -> None:
    """effect 只記了 intent 就被殺：resume 的 probe 不得把既有同名分支當成自己的成果。"""
    world, store = scenario(tmp_path), new_store(tmp_path)
    _merge_after_fix_commit(world, checkout="main")

    def plant(name: str) -> None:
        if name.startswith("effect:intent:followup-branch"):
            world.branch_heads["followup/pr-101-fixes"] = "b0"
            raise SimulatedCrash(name)

    drive(
        world,
        store,
        make_config(),
        hooks=plant,
        stop_on=lambda r: r.status in (Status.BLOCKED, Status.DONE),
    )

    s = load(store)
    assert s.status is Status.BLOCKED
    assert s.pause is not None and s.pause["reason"] == "followup_conflict"
    assert world.counts["followup_branch"] == 0 and world.followup is None


# ------------------------------------------------------------ 結果檔 schema


@pytest.mark.parametrize(
    "payload",
    [
        {"blocking": 5, "deferred": [], "summary": "s"},
        {"blocking": "abc", "deferred": [], "summary": "s"},
        {"blocking": [1], "deferred": [], "summary": "s"},
        {"deferred": [], "summary": "s"},
        {"blocking": [], "deferred": {"a": 1}, "summary": "s"},
    ],
)
def test_invalid_aggregate_result_blocks_without_advancing(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    original = world.agent._perform
    world.agent._perform = lambda req: (  # type: ignore[method-assign]
        WorkResult(ok=True, payload=payload) if req.kind == "aggregate" else original(req)
    )
    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.BLOCKED)
    s = load(store)
    assert s.phase is Phase.REVIEW_ROUND_N
    assert s.pause is not None and s.pause["reason"] == "invalid_data"
    assert s.findings == {} and world.counts["comment"] == 0


def test_unreadable_agent_result_blocks_instead_of_crashing(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    world.fault("agent.collect", AgentResultError("result 檔案不是合法 JSON"))
    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.BLOCKED)
    assert load(store).pause["reason"] == "invalid_data"  # type: ignore[index]


# ------------------------------------------------------------ CI 修復上限


def test_ci_fix_loop_is_capped(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    world.ci_default = [[("lint", "fail"), ("test", "pass")]]
    drive(
        world,
        store,
        make_config(max_ci_fixes=2),
        stop_on=lambda r: r.status is Status.BLOCKED,
        max_runs=300,
    )
    assert load(store).pause["reason"] == "ci_fix_limit"  # type: ignore[index]
    assert world.counts["agent_submit:ci_fix"] == 2


# ------------------------------------------------------------ Terraform／migration 獨立 gate


def test_infra_changes_need_their_own_approvals_before_merge(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    world.changed_paths = ["infra/main.tf", "alembic/versions/001_add.py"]
    asked: list[str] = []

    def human(st: StateStore, w: FakeWorld) -> str:
        from fakes import auto_human

        pause = load(st).pause or {}
        asked.append(str(pause.get("kind")))
        return auto_human(st, w)

    drive(world, store, make_config(), human=human)
    wanted = [k for k in asked if k in ("terraform_apply", "db_migration", "merge")]
    assert wanted == ["db_migration", "terraform_apply", "merge"]


def test_merge_approval_alone_does_not_pass_the_infra_gate(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    world.changed_paths = ["infra/main.tf"]
    config = make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    assert load(store).pause["kind"] == "terraform_apply"  # type: ignore[index]
