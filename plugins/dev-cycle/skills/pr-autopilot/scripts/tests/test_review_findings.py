"""PR review 找出的缺陷：每個測試都先在修正前以斷言失敗。

git 相關的缺陷用 **真實 git**（暫存 repo＋bare remote）驗證：記憶體 fake 回傳固定清單、
只認 ``origin/main``，正是這些缺陷當初漏網的原因。
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import BRANCH, PR_NUMBER, REPO, FakeClock, FakeWorld, SimulatedCrash, make_config
from harness import CrashOnFirst, drive, new_store, run_once
from pr_autopilot import approvals, cli, resolve
from pr_autopilot.adapters import (
    CommandReviewers,
    FileAgentWork,
    GhCli,
    GitCli,
    SubprocessShell,
)
from pr_autopilot.phases import Phase
from pr_autopilot.ports import (
    CleanupResult,
    GhError,
    JobStatus,
    Ports,
    ShellResult,
    WorkResult,
)
from pr_autopilot.retry import classify
from pr_autopilot.runner import InvariantViolation, Runner, RunResult
from pr_autopilot.state import State, StateStore, Status
from test_adapters_git import World as GitWorld
from test_adapters_git import sh, write_commit

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")


class MirrorGit(GitCli):
    """真實 GitCli；push 成功後把遠端 head 反映到記憶體 GitHub（fake 的 PR 看得到）。"""

    def __init__(self, repo: GitWorld, world: FakeWorld, *, base: str = "main") -> None:
        super().__init__(SubprocessShell(), cwd=repo.work, base=base)
        self.world = world

    def push(self, branch: str) -> None:
        super().push(branch)
        sha = self.local_branch_sha(branch)
        assert sha is not None
        self.world.remote_branch[branch] = sha


def seed(store: StateStore, *, base: str = "main", **fields: Any) -> None:
    fields.setdefault("pr", PR_NUMBER)
    fields.setdefault("branch", BRANCH)
    with store.lock():
        store.save(State.new(repo=REPO, base=base, **fields))


def load(store: StateStore) -> State:
    state = store.load()
    assert state is not None
    return state


def run(store: StateStore, ports: Ports, **config: Any) -> RunResult:
    return Runner(store, ports, make_config(**config)).run()


# ------------------------------------------------------------ K1 infra gate 綁 PR head


def _at_merge_approval(tmp_path: Path, head: str) -> tuple[FakeWorld, StateStore]:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world._new_pr(BRANCH, head)
    seed(store, head_sha=head, reviewed_head=head, round=1, phase=Phase.MERGE_APPROVAL)
    return world, store


@needs_git
def test_infra_gate_diffs_the_pr_head_even_when_the_checkout_is_the_base(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    repo.feature(BRANCH)
    head = write_commit(repo.work, "main.tf", "x\n", "infra change")
    repo.git.push(BRANCH)
    sh("checkout", "main", cwd=repo.work)
    world, store = _at_merge_approval(tmp_path, head)

    run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    pause = load(store).pause
    assert pause is not None and pause["kind"] == "terraform_apply", pause


@needs_git
def test_infra_gate_blocks_when_the_pr_head_commit_cannot_be_read(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    world, store = _at_merge_approval(tmp_path, "f" * 40)

    result = run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    assert (result.status, result.reason) == (Status.BLOCKED, "fatal_error")


# ------------------------------------------------------------ K2 非 ASCII 路徑


@needs_git
def test_infra_gate_sees_a_non_ascii_terraform_path(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    repo.feature(BRANCH)
    (repo.work / "infra").mkdir()
    head = write_commit(repo.work, "infra/主機.tf", "x\n", "infra change")
    repo.git.push(BRANCH)
    world, store = _at_merge_approval(tmp_path, head)

    run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    pause = load(store).pause
    assert pause is not None and pause["kind"] == "terraform_apply", pause


def _merged_with_unpushed_fix(
    tmp_path: Path, files: list[str], *, base: str = "main"
) -> tuple[GitWorld, FakeWorld, StateStore, str]:
    """PR head A 已推送並被 squash 進 base；修復 commit B 還沒推送。回傳的 str 是 A。"""
    repo = GitWorld(tmp_path)
    if base != "main":
        sh("push", "origin", f"main:{base}", cwd=repo.work)
        sh("fetch", "origin", cwd=repo.work)
    sh("checkout", "-b", BRANCH, f"origin/{base}", cwd=repo.work)
    pushed = write_commit(repo.work, "a.txt", "PR\n", "pr change")
    repo.git.push(BRANCH)
    sh("checkout", "-b", "squash", f"origin/{base}", cwd=repo.work)
    write_commit(repo.work, "a.txt", "PR\n", "squash of PR")
    sh("push", "origin", f"squash:{base}", cwd=repo.work)
    sh("checkout", BRANCH, cwd=repo.work)
    for name in files:
        write_commit(repo.work, name, "fix\n", f"fix {name}")

    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.base, world.agent_latency_polls = base, 0
    world._new_pr(BRANCH, pushed)
    world.external_merge()
    fix = {"kind": "review_fix", "findings": ["F1"], "seq": 1, "round": 1}
    seed(
        store,
        base=base,
        head_sha=pushed,
        round=1,
        fix=fix,
        fix_seq=1,
        phase=Phase.FIXES_PUSHED,
    )
    return repo, world, store, pushed


def _tree(repo: GitWorld, ref: str) -> set[str]:
    out = sh("-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", ref, cwd=repo.remote)
    return set(out.splitlines())


@needs_git
def test_followup_carries_non_ascii_files_too(tmp_path: Path) -> None:
    repo, world, store, _ = _merged_with_unpushed_fix(tmp_path, ["plain.txt", "說明.txt"])

    run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    assert load(store).followup is not None, load(store).pause
    assert {"plain.txt", "說明.txt"} <= _tree(repo, "followup/pr-101-fixes")


# ------------------------------------------------------------ K3 本機分支落在 base 上


def _merged_after_fix_was_reported_done(tmp_path: Path) -> tuple[FakeWorld, StateStore, str]:
    """修復已回報完成、尚未推送時 PR 被 merge。回傳的 str 是已推送（也是被 merge）的 head。"""
    world, store = FakeWorld(tmp_path, pr_exists=True), new_store(tmp_path)
    world.agent_latency_polls = 0
    pushed = world.local_head
    fix = {"kind": "review_fix", "findings": ["F1"], "seq": 1, "round": 1}
    seed(store, head_sha=pushed, round=1, fix=fix, fix_seq=1, phase=Phase.FIXES_PUSHED)
    world.external_merge()
    return world, store, pushed


@pytest.mark.parametrize("local", ["old_base", "new_base_descending_from_pushed"])
def test_a_local_branch_sitting_on_the_base_does_not_count_as_a_delivered_fix(
    tmp_path: Path, local: str
) -> None:
    world, store, pushed = _merged_after_fix_was_reported_done(tmp_path)
    if local == "new_base_descending_from_pushed":  # merge commit：base tip 是 pushed 的後代
        world.parent[world.origin_main] = pushed
        reset_to = world.origin_main
    else:
        reset_to = "b0"
    # agent 回報完成之後（修復 commit 已建立），本機分支被重設到 base
    world.on("github.view_pr", lambda w: setattr(w, "local_head", reset_to), nth=1)

    result = run(store, world.ports())

    assert (result.status, result.reason) == (Status.BLOCKED, "followup_source_unverified")


# ------------------------------------------------------------ K4 circuit breaker 裁決


def _at_circuit_breaker(tmp_path: Path) -> tuple[FakeWorld, StateStore]:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.review_plan[2] = {"blocking": ["F2"], "deferred": []}
    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.WAITING_HUMAN
          and r.phase is Phase.REVIEW_ROUND_N)  # fmt: skip
    assert (load(store).pause or {}).get("reason") == "circuit_breaker"
    return world, store


def _rule(store: StateStore, choice: str = "false_positive") -> None:
    with store.lock():
        store.save(
            resolve.rule_circuit_breaker(load(store), choice=choice, statement="誤報", now=1.0)
        )


def test_an_old_ruling_never_dismisses_findings_on_a_new_head(tmp_path: Path) -> None:
    world, store = _at_circuit_breaker(tmp_path)
    _rule(store)
    new_head = world.external_push()
    world.local_head = new_head
    assert run_once(world, store, make_config()).reason == "stale_head"
    with store.lock():
        store.save(
            resolve.accept_remote_head(load(store), live_head=new_head, statement="看過", now=1.0)
        )
    world.review_plan[2] = {"blocking": ["F3: 新的問題"], "deferred": []}

    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.WAITING_HUMAN)

    s = load(store)
    assert s.pause is not None and s.pause["reason"] == "circuit_breaker", s.pause
    assert s.pause["request"]["findings"] == ["F3: 新的問題"]
    assert s.reviewed_head != new_head


def test_a_ruling_does_not_cover_findings_the_human_did_not_see(tmp_path: Path) -> None:
    world, store = _at_circuit_breaker(tmp_path)
    _rule(store)
    with store.lock():
        state = load(store)
        state.findings["2"]["blocking"].append("F9: 裁決之後才出現")
        store.save(state)

    result = run_once(world, store, make_config())

    assert (result.phase, result.reason) == (Phase.REVIEW_ROUND_N, "circuit_breaker")


@pytest.mark.parametrize("choice", ["false_positive", "redesign"])
def test_rule_is_refused_unless_the_runner_is_waiting_for_a_ruling(
    tmp_path: Path, choice: str
) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.WAITING_HUMAN)
    assert (load(store).pause or {}).get("reason") == "approval_required"

    with pytest.raises(ValueError, match="circuit_breaker"):
        resolve.rule_circuit_breaker(load(store), choice=choice, statement="先下", now=1.0)


# ------------------------------------------------------------ K5 agent 交辦跨 PR


def _fix_waiting(tmp_path: Path, work: Path, pr: int, branch: str) -> tuple[RunResult, Path]:
    tmp_path.mkdir()
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    world.branch = branch
    head = world.local_head
    world._new_pr(branch, head, number=pr)
    fix = {"kind": "review_fix", "findings": [f"PR {pr} 的問題"], "seq": 1, "round": 1}
    seed(
        store,
        pr=pr,
        branch=branch,
        head_sha=head,
        round=1,
        fix=fix,
        fix_seq=1,
        phase=Phase.FIXES_PUSHED,
    )
    ports = dataclasses.replace(world.ports(), agent=FileAgentWork(work))
    try:
        return run(store, ports, branch=branch), work
    except ValueError as exc:
        pytest.fail(f"PR {pr} 的修復交辦失敗：{exc}")


def test_two_prs_in_one_repo_do_not_share_fix_work_items(tmp_path: Path) -> None:
    work = tmp_path / "agent-work"
    first, _ = _fix_waiting(tmp_path / "a", work, 101, "feat/x")
    assert first.status is Status.WAITING_AGENT
    request = next(work.glob("*.request.json"))
    result_file = request.with_name(request.name.replace(".request.json", ".result.json"))
    result_file.write_text(json.dumps({"ok": True, "payload": {}}), encoding="utf-8")

    second, _ = _fix_waiting(tmp_path / "b", work, 102, "feat/y")

    # 第二個 PR 有自己的請求，也不會讀到第一個 PR 的結果
    assert second.status is Status.WAITING_AGENT, second
    keys = {json.loads(f.read_text(encoding="utf-8"))["key"] for f in work.glob("*.request.json")}
    assert len(keys) == 2, keys


# ------------------------------------------------------------ K6 格式不符的 check 資料列


class ReplyShell:
    """依 argv 前綴固定回應的 shell；讓真實 GhCli 走完整的解析路徑。"""

    def __init__(self, replies: dict[tuple[str, ...], object]) -> None:
        self.replies = replies
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], **_kw: object) -> ShellResult:
        self.calls.append(argv)
        for prefix, reply in self.replies.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return ShellResult(returncode=0, stdout=json.dumps(reply), stderr="")
        raise AssertionError(f"沒有設定回應：{argv}")


def _view_json(head: str, **over: object) -> dict[str, object]:
    return {
        "number": PR_NUMBER,
        "state": "OPEN",
        "headRefOid": head,
        "headRefName": BRANCH,
        "baseRefName": "main",
        **over,
    }


PASS_ROW = {"name": "lint", "bucket": "pass"}


@pytest.mark.parametrize(
    "bad_row",
    [
        {"name": "security", "state": "FAILURE"},
        {"bucket": "fail"},
        {"name": "security", "bucket": None},
        {"name": "security", "bucket": "exploded"},
        {"name": "", "bucket": "fail"},
        "security",
    ],
)
def test_a_malformed_check_row_blocks_instead_of_turning_ci_green(
    tmp_path: Path, bad_row: object
) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    head = world.local_head
    seed(store, head_sha=head, phase=Phase.CI_GREEN)
    shell = ReplyShell(
        {
            ("gh", "pr", "view"): _view_json(head),
            ("gh", "pr", "checks"): [PASS_ROW, bad_row],
            ("gh", "run", "list"): [],
        }
    )
    ports = dataclasses.replace(world.ports(), github=GhCli(shell, repo=REPO))

    result = run(store, ports)

    assert (result.phase, result.reason) == (Phase.CI_GREEN, "fatal_error"), result


@pytest.mark.parametrize(
    ("call", "replies"),
    [
        (
            lambda gh: gh.checks(PR_NUMBER, "abc"),
            {
                ("gh", "pr", "view"): _view_json("abc"),
                ("gh", "pr", "checks"): [PASS_ROW],
                ("gh", "run", "list"): [{"databaseId": 1}],
            },
        ),
        (
            lambda gh: gh.list_issues(),
            {("gh", "api"): ["not-an-issue"]},
        ),
        (
            lambda gh: gh.set_label(PR_NUMBER, "x", True),
            {("gh", "label", "list"): [{"title": "x"}]},
        ),
        (
            lambda gh: gh.set_label(PR_NUMBER, "x", False),
            {("gh", "pr", "view"): {}},
        ),
    ],
    ids=["run-list", "issue-list", "label-list", "pr-labels"],
)
def test_malformed_rows_are_errors_not_silently_dropped(
    call: Any, replies: dict[tuple[str, ...], object]
) -> None:
    with pytest.raises(GhError, match="格式|malformed"):
        call(GhCli(ReplyShell(replies), repo=REPO))


# ------------------------------------------------------------ K7 auto merge 後 PR 仍 OPEN


class Spinning(BaseException):
    """runner 在沒有任何等待的情況下反覆查 PR；用 BaseException 穿出 runner。"""


def test_auto_merge_that_leaves_the_pr_open_waits_instead_of_spinning(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, pr_exists=True), new_store(tmp_path)
    drive(
        world,
        store,
        make_config(merge_mode="auto"),
        auto_merge=True,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    ports = world.ports(auto_merge=True)
    merged: list[str] = []
    ports.merger.merge = lambda pr, head: merged.append(head)  # type: ignore[method-assign]
    with store.lock():
        state = load(store)
        assert state.pause is not None
        store.save(
            approvals.grant(
                state,
                "merge",
                statement="同意",
                payload=state.pause["request"],
                extras={"version_bump": "none"},
                now=world.clock.now(),
            )
        )

    def tripwire(w: FakeWorld) -> None:
        raise Spinning

    world.on("github.view_pr", tripwire, when=lambda w: w.calls["github.view_pr"] > 200)

    for _ in range(2):  # 第二次 run 也只能等，不可重送 merge
        try:
            result = run(store, ports, merge_mode="auto", poll_budget_s=90.0)
        except Spinning:
            pytest.fail("merge 後 PR 仍 OPEN 時沒有任何等待就無限重查")
        assert (result.status, result.reason) == (Status.WAITING_EXTERNAL, "merge_pending")

    assert len(merged) == 1


# ------------------------------------------------------------ K8 非 main 的 base


@needs_git
def test_followup_is_built_from_the_prs_own_base_branch(tmp_path: Path) -> None:
    repo, world, store, _ = _merged_with_unpushed_fix(tmp_path, ["fix.txt"], base="develop")
    ports = dataclasses.replace(world.ports(), git=MirrorGit(repo, world, base="develop"))

    try:
        run(store, ports, base="develop")
    except ValueError as exc:
        pytest.fail(f"base=develop 的 follow-up 建不起來：{exc}")

    assert load(store).followup is not None, load(store).pause
    assert "fix.txt" in _tree(repo, "followup/pr-101-fixes")
    assert sh("rev-parse", "followup/pr-101-fixes^", cwd=repo.remote) == repo.remote_sha("develop")


# ------------------------------------------------------------ K9 ok=false 的復原路徑


def _report_failed(world: FakeWorld) -> None:
    key = next(k for k in world.agent_requests if k.startswith("fix:"))
    world.agent_done[key] = WorkResult(ok=False, payload={"reason": "沒有修復"})


def test_marking_the_fix_as_failed_lets_a_merged_pr_move_on(tmp_path: Path) -> None:
    """followup_source_unverified 指示人類把結果改成 ok=false，照做之後必須走得下去。"""
    world, store, _ = _merged_after_fix_was_reported_done(tmp_path)
    world.on("github.view_pr", lambda w: setattr(w, "local_head", "b0"), nth=1)
    assert run(store, world.ports()).reason == "followup_source_unverified"
    _report_failed(world)

    result = run(store, world.ports())

    assert result.reason != "agent_failed" and result.phase is not Phase.FIXES_PUSHED, result
    s = load(store)
    assert s.followup is None and s.carryover == ["F1"]


def test_commits_of_a_fix_reported_as_failed_are_not_pushed_as_a_followup(tmp_path: Path) -> None:
    world, store, pushed = _merged_after_fix_was_reported_done(tmp_path)
    world.local_head = unfinished = world._commit(pushed)
    key = f"fix:pr-{PR_NUMBER}:{BRANCH}:1"
    world.agent_done[key] = WorkResult(ok=False, payload={"reason": "修到一半"})

    result = run(store, world.ports())

    assert result.phase is not Phase.FIXES_PUSHED, result
    s = load(store)
    assert s.followup is None and world.counts["push"] == 0
    assert s.carryover == ["F1"]
    merged = s.evidence[Phase.FIXES_PUSHED.value][-1]
    assert merged["abandoned_commit"] == unfinished


def test_a_failed_fix_on_an_open_pr_still_blocks(tmp_path: Path) -> None:
    world, store, _ = _merged_after_fix_was_reported_done(tmp_path)
    world.pr.update(state="OPEN", merge_commit=None)
    world.agent_done[f"fix:pr-{PR_NUMBER}:{BRANCH}:1"] = WorkResult(ok=False, payload={})

    assert run(store, world.ports()).reason == "agent_failed"


# ------------------------------------------------------------ K10 .tfvars.json


def test_a_tfvars_json_only_change_needs_terraform_approval(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=1)
    world.changed_paths = ["infra/prod.tfvars.json"]
    store = new_store(tmp_path)
    head = world.local_head
    world._new_pr(BRANCH, head)
    seed(store, head_sha=head, reviewed_head=head, round=1, phase=Phase.MERGE_APPROVAL)

    run(store, world.ports())

    pause = load(store).pause
    assert pause is not None and pause["kind"] == "terraform_apply", pause


# ------------------------------------------------------------ I1 分支名／檔名不影響錯誤分類


def _bad_fix_result(tmp_path: Path, branch: str, raw: bytes) -> RunResult:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    world.branch = branch
    head = world.local_head
    world._new_pr(branch, head)
    fix = {"kind": "review_fix", "findings": ["F1"], "seq": 1, "round": 1}
    seed(
        store,
        branch=branch,
        head_sha=head,
        round=1,
        fix=fix,
        fix_seq=1,
        phase=Phase.FIXES_PUSHED,
    )
    agent = FileAgentWork(tmp_path / "agent-work")
    ports = dataclasses.replace(world.ports(), agent=agent)
    assert run(store, ports, branch=branch).status is Status.WAITING_AGENT
    request = next((tmp_path / "agent-work").glob("*.request.json"))
    request.with_name(request.name.replace(".request.json", ".result.json")).write_bytes(raw)
    try:
        return run(store, ports, branch=branch)
    except UnicodeDecodeError as exc:
        pytest.fail(f"結果檔解碼例外穿出 runner：{exc}")


def test_a_bad_result_file_blocks_as_invalid_data_whatever_its_name(tmp_path: Path) -> None:
    result = _bad_fix_result(tmp_path, "fix/request-timeout", b"{bad")

    assert (result.status, result.reason) == (Status.BLOCKED, "invalid_data"), result


@pytest.mark.parametrize(
    "stderr",
    [
        "! [remote rejected] fix/request-timeout -> fix/request-timeout (hook declined)",
        "error: pathspec 'fix/timeout' did not match any file(s) known to git",
    ],
)
def test_a_branch_name_in_stderr_does_not_make_an_error_transient(stderr: str) -> None:
    assert classify(GhError("git push 失敗", stderr=stderr)) == "fatal"


@pytest.mark.parametrize(
    "stderr",
    [
        "dial tcp 140.82.112.6:443: i/o timeout",
        "net/http: request canceled (Client.Timeout exceeded while awaiting headers)",
    ],
)
def test_network_timeouts_are_still_transient(stderr: str) -> None:
    assert classify(GhError("gh 失敗", stderr=stderr)) == "transient"


def test_malformed_gh_output_quoting_a_timeout_branch_is_fatal() -> None:
    shell = ReplyShell({("gh", "pr", "view"): {"headRefName": "chore/connection reset timeout"}})
    with pytest.raises(GhError) as info:
        GhCli(shell, repo=REPO).view_pr(PR_NUMBER)

    assert classify(info.value) == "fatal"


# ------------------------------------------------------------ I2 非 UTF-8 的結果檔


def test_a_result_file_that_is_not_utf8_blocks_as_invalid_data(tmp_path: Path) -> None:
    raw = json.dumps({"ok": True, "payload": {}}).encode("utf-16")

    result = _bad_fix_result(tmp_path, BRANCH, raw)

    assert (result.status, result.reason) == (Status.BLOCKED, "invalid_data"), result


# ------------------------------------------------------------ I3 follow-up 暫時 worktree


@needs_git
def test_the_followup_branch_can_be_checked_out_afterwards(tmp_path: Path) -> None:
    repo, world, store, _ = _merged_with_unpushed_fix(tmp_path, ["fix.txt"])
    run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))
    assert load(store).followup is not None, load(store).pause

    listed = sh("worktree", "list", "--porcelain", cwd=repo.work)

    assert listed.count("worktree ") == 1, f"暫時 worktree 沒有移除：\n{listed}"
    sh("checkout", "followup/pr-101-fixes", cwd=repo.work)  # 子 PR 要能接續


# ------------------------------------------------------------ I4 清理失敗後可重試


def test_a_failed_cleanup_is_retried_on_the_next_run(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.cleanup_safe = {BRANCH}
    real_apply = world.cleaner.apply
    attempts: list[list[str]] = []

    def flaky(only: list[str]) -> CleanupResult:
        attempts.append(only)
        if len(attempts) == 1:
            return CleanupResult(kept=tuple(only), ok=False, detail="worktree 移除失敗")
        return real_apply(only)

    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.phase is Phase.CLEANED and r.status is Status.WAITING_HUMAN,
    )
    with store.lock():
        state = load(store)
        assert state.pause is not None
        store.save(
            approvals.grant(
                state,
                "destructive_cleanup",
                statement="同意",
                payload=state.pause["request"],
                now=1.0,
            )
        )
    ports = world.ports()
    world.cleaner.apply = flaky  # type: ignore[method-assign]
    assert run(store, ports).reason == "cleanup_failed"

    result = run(store, ports)  # 排除問題後重跑

    assert result.status is Status.DONE, result
    assert len(attempts) == 2 and world.counts["cleanup_delete"] == 1


# ------------------------------------------------------------ I5 reviewer 全失敗後重派


class SlowClock(FakeClock):
    """假時間照走，另外真的睡一下，讓 reviewer 子行程有時間結束。"""

    def sleep(self, seconds: float) -> None:
        time.sleep(0.05)
        super().sleep(seconds)


@pytest.mark.parametrize("one_voice_left_unavailable", [False, True])
def test_rerunning_redispatches_failed_reviewers(
    tmp_path: Path, one_voice_left_unavailable: bool
) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    world.clock = SlowClock()
    head = world.local_head
    world._new_pr(BRANCH, head)
    seed(store, head_sha=head, round=1, phase=Phase.REVIEW_ROUND_N)
    flaky = [
        "bash",
        "-c",
        f'm="{tmp_path}/ran-$PR_AUTOPILOT_VOICE"; '
        'if [ -f "$m" ]; then echo ok > "$PR_AUTOPILOT_RESULT"; else touch "$m"; exit 1; fi',
    ]
    reviewers = CommandReviewers(tmp_path / "jobs", {"claude": flaky, "codex": flaky})
    ports = dataclasses.replace(world.ports(), reviewers=reviewers)
    assert run(store, ports, poll_interval_s=1.0).reason == "no_successful_voice"
    if one_voice_left_unavailable:  # 人類宣告過不可用的聲部：不重派，也不能拖垮逾時計算
        with store.lock():
            state = load(store)
            state.reviewers["1"]["codex"].update(state="unavailable", reason="人類宣告")
            store.save(state)
    world.clock.t += 7200  # 超過 reviewer_timeout_s 之後才重跑

    result = run(store, ports, poll_interval_s=1.0)

    assert (result.status, result.reason) == (Status.WAITING_AGENT, "agent_work"), result
    jobs = load(store).reviewers["1"]
    assert jobs["claude"]["state"] == "success"
    assert jobs["codex"]["state"] == ("unavailable" if one_voice_left_unavailable else "success")


# ------------------------------------------------------------ I6 --branch 與 checkout 不符


@pytest.mark.parametrize(
    "phase", [Phase.PREFLIGHT, Phase.IMPLEMENT, Phase.PUSH, Phase.FIXES_PUSHED]
)
def test_pre_merge_writes_require_the_requested_branch_to_be_checked_out(
    tmp_path: Path, phase: Phase
) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    world.agent_latency_polls = 0
    pushed = world.local_head
    fields: dict[str, Any] = {"phase": phase, "head_sha": pushed, "pr": None}
    if phase is Phase.FIXES_PUSHED:
        world._new_pr(BRANCH, pushed)
        world.remote_branch[BRANCH] = pushed
        fix = {"kind": "review_fix", "findings": ["F1"], "seq": 1, "round": 1}
        fields.update(pr=PR_NUMBER, fix=fix, fix_seq=1, round=1)
    seed(store, **fields)
    world.branch = "feat/unchecked"  # 目前 checkout 的是別的分支
    world.local_head = world._commit(pushed)

    result = run(store, world.ports())

    assert (result.status, result.reason) == (Status.BLOCKED, "wrong_branch"), result
    assert world.counts["push"] == 0 and world.counts["pr_create"] == 0


# ------------------------------------------------------------ I7 損毀狀態檔


def _cli(argv: list[str], world: FakeWorld, state_dir: Path) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    code = cli.main(
        [*argv, "--repo", REPO, "--state-dir", str(state_dir)],
        ports_factory=lambda _config: world.ports(),
        out=out,
    )
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


@pytest.mark.parametrize(
    ("name", "content", "extra"),
    [
        ("branch-feat-x.json", '{"pr": 7', []),
        ("branch-feat-x.json", '{"pr": 7', ["--pr", "7"]),
        ("pr-7.json", "", ["--pr", "7"]),
        ("pr-7.json", "[]", []),  # 沒帶 --pr：無法排除它就是這個分支的狀態
    ],
)
def test_a_corrupt_state_file_that_may_be_ours_is_not_replaced_by_a_fresh_one(
    tmp_path: Path, name: str, content: str, extra: list[str]
) -> None:
    world = FakeWorld(tmp_path, commits=1)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / name).write_text(content, encoding="utf-8")

    code, out = _cli(["run", "--branch", BRANCH, *extra], world, state_dir)

    assert code == 2 and "StateCorruptError" in out["error"], out
    assert sorted(f.name for f in state_dir.glob("*.json")) == [name]
    assert (state_dir / name).read_text(encoding="utf-8") == content


@pytest.mark.parametrize("name", ["branch-feat-other.json", "handover-pr-3.mycelium.json"])
def test_an_unrelated_corrupt_file_does_not_block_a_new_state(tmp_path: Path, name: str) -> None:
    world = FakeWorld(tmp_path, commits=1)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / name).write_text("{", encoding="utf-8")

    code, out = _cli(["run", "--branch", BRANCH], world, state_dir)

    assert (code, out["status"]) == (10, "waiting_human"), out


# ------------------------------------------------------------ I8 mark-unavailable 打錯


@pytest.mark.parametrize(
    ("voice", "rnd"),
    [("typo", "1"), ("codex", "9"), ("claude", "1")],
    ids=["unknown-voice", "wrong-round", "already-reported"],
)
def test_mark_unavailable_only_accepts_what_the_runner_is_waiting_for(
    tmp_path: Path, voice: str, rnd: str
) -> None:
    world = FakeWorld(tmp_path, commits=0)
    world.reviewer_plan[("codex", 1)] = [JobStatus(state="running")]
    state_dir = tmp_path / "state"
    store = StateStore(state_dir / "branch-feat-x.json", durable=False)
    drive(
        world,
        store,
        make_config(reviewer_timeout_s=300.0),
        stop_on=lambda r: r.phase is Phase.REVIEW_ROUND_N and r.status is Status.WAITING_HUMAN,
    )
    before = load(store)
    assert before.pause is not None and before.pause["request"]["voices"] == ["codex"]

    code, out = _cli(
        ["mark-unavailable", "--branch", BRANCH, "--voice", voice, "--round", rnd,
         "--reason", "人類略過"],
        world,
        state_dir,
    )  # fmt: skip

    # claude 已經回報成功，不是 runner 在等的聲部：一樣拒絕
    assert code == 2 and "codex" in out["error"], out
    assert load(store).reviewers == before.reviewers


def test_every_outstanding_voice_can_be_marked_one_after_another(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    for voice in ("claude", "codex"):
        world.reviewer_plan[(voice, 1)] = [JobStatus(state="running")]
    drive(
        world,
        store,
        make_config(reviewer_timeout_s=300.0),
        stop_on=lambda r: r.phase is Phase.REVIEW_ROUND_N and r.status is Status.WAITING_HUMAN,
    )
    state = load(store)
    for voice in ("claude", "codex"):
        state = resolve.mark_unavailable(state, voice=voice, round=1, reason="人類略過", now=1.0)

    assert state.pause is None and state.status is Status.RUNNING
    assert {j["state"] for j in state.reviewers["1"].values()} == {"unavailable"}


# ------------------------------------------------------------ I9 例外不穿過 runner 與 CLI


@needs_git
def test_a_detached_head_blocks_instead_of_raising(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    sh("checkout", "--detach", cwd=repo.work)
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    ports = dataclasses.replace(world.ports(), git=MirrorGit(repo, world))

    try:
        result = run(store, ports)
    except RuntimeError as exc:
        pytest.fail(f"例外穿出 runner：{exc}")

    assert (result.status, result.reason) == (Status.BLOCKED, "fatal_error")
    assert "detached" in (load(store).pause or {})["detail"]


@pytest.mark.parametrize("error", [ValueError("壞值"), OSError("磁碟滿了")])
def test_adapter_errors_are_saved_as_blocked(tmp_path: Path, error: Exception) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.fault("agent.submit", error)

    try:
        result = run(store, world.ports())
    except (ValueError, OSError) as exc:
        pytest.fail(f"例外穿出 runner：{exc}")

    assert (result.status, result.reason) == (Status.BLOCKED, "fatal_error")
    assert load(store).status is Status.BLOCKED


@pytest.mark.parametrize("error", [KeyError("number"), InvariantViolation("bug")])
def test_the_cli_reports_unexpected_errors_as_json(tmp_path: Path, error: Exception) -> None:
    world = FakeWorld(tmp_path, commits=0)
    world.fault("agent.submit", error)
    out = io.StringIO()

    try:
        code = cli.main(
            ["run", "--branch", BRANCH, "--repo", REPO, "--state-dir", str(tmp_path / "s")],
            ports_factory=lambda _config: world.ports(),
            out=out,
        )
    except (KeyError, InvariantViolation) as exc:
        pytest.fail(f"CLI 沒有輸出 JSON：{exc!r}")

    assert code == 2
    assert type(error).__name__ in json.loads(out.getvalue().strip().splitlines()[-1])["error"]


# ------------------------------------------------------------ I13 review 阻擋 label 與 merge

LABEL = "review-in-progress"


def _until_manual_merge(world: FakeWorld, store: StateStore) -> None:
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.phase is Phase.MERGED and r.status is Status.WAITING_HUMAN,
    )


def test_the_review_label_is_off_while_the_human_is_asked_to_merge(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)

    _until_manual_merge(world, store)

    assert (load(store).pause or {}).get("reason") == "awaiting_manual_merge"
    assert LABEL not in world.pr["labels"], "有 Review Gate 的 repo 會讓人類永遠 merge 不了"


def test_a_head_change_puts_the_label_back_until_the_next_merge_request(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    _until_manual_merge(world, store)
    new_head = world.external_push()
    world.local_head = new_head

    assert run_once(world, store, make_config()).reason == "stale_head"
    assert LABEL in world.pr["labels"], "沒審過的新 head 要重新擋住 merge"
    with store.lock():
        store.save(
            resolve.accept_remote_head(load(store), live_head=new_head, statement="看過", now=1.0)
        )
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.status is Status.WAITING_HUMAN,
    )
    assert LABEL in world.pr["labels"], "重驗期間仍要擋住"
    _until_manual_merge(world, store)
    assert LABEL not in world.pr["labels"]


def test_auto_merge_removes_the_label_before_merging(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    seen: list[bool] = []
    world.on(
        "merger.merge",
        lambda w: seen.append(LABEL in w.pr["labels"]),
        when=lambda _w: True,
    )

    drive(world, store, make_config(merge_mode="auto"), auto_merge=True)

    assert seen == [False]


# ------------------------------------------------------------ I14 撤除不在 PR 上的 label


class MergedPRWithoutLabel:
    """PR 已 merge、身上沒有 label；對它下 ``--remove-label`` 回失敗。"""

    def __init__(self, head: str) -> None:
        self.head = head
        self.edits: list[list[str]] = []

    def run(self, argv: list[str], **_kw: object) -> ShellResult:
        if argv[1:3] == ["pr", "edit"]:
            self.edits.append(argv)
            return ShellResult(1, "", f"'{LABEL}' not found")
        assert argv[1:3] == ["pr", "view"], argv
        if argv[argv.index("--json") + 1] == "labels":
            return ShellResult(0, json.dumps({"labels": []}), "")
        view = _view_json(self.head, state="MERGED", mergeCommit={"oid": "m" * 40})
        return ShellResult(0, json.dumps(view), "")


def test_removing_a_label_the_pr_does_not_have_does_not_block_after_merge(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    seed(store, head_sha=world.local_head, phase=Phase.MERGED)
    shell = MergedPRWithoutLabel(world.local_head)

    result = run(store, dataclasses.replace(world.ports(), github=GhCli(shell, repo=REPO)))

    assert (result.phase, result.status) == (Phase.RETRO_WRITTEN, Status.WAITING_AGENT), result
    assert shell.edits == []


def test_a_merged_pr_is_noticed_even_when_the_checkout_has_moved_on(tmp_path: Path) -> None:
    """人類 merge 之後 checkout 通常已切到 base：要處理 merge，不可卡在 wrong_branch。"""
    world, store = FakeWorld(tmp_path, pr_exists=True), new_store(tmp_path)
    world.agent_latency_polls = 0
    seed(store, head_sha=world.local_head, phase=Phase.PUSH)
    world.external_merge()
    world.branch, world.local_head = "main", world.origin_main

    result = run(store, world.ports())

    assert result.status is Status.DONE, result
    assert load(store).merged_mid_review and world.counts["push"] == 0


# ------------------------------------------------------------ J1 label 貼回失敗不可蓋掉 stale_head


class LabelEditShell:
    """repo 有定義 label；``gh pr edit`` 依 ``edit`` 回應，回讀時 PR 身上沒有 label。"""

    def __init__(self, edit: ShellResult) -> None:
        self.edit = edit

    def run(self, argv: list[str], **_kw: object) -> ShellResult:
        if argv[1:3] == ["label", "list"]:
            return ShellResult(0, json.dumps([{"name": LABEL}]), "")
        if argv[1:3] == ["pr", "edit"]:
            return self.edit
        assert argv[1:3] == ["pr", "view"], argv
        return ShellResult(0, json.dumps({"labels": []}), "")


class RealLabelGitHub:
    """其餘走記憶體 GitHub，只有 ``set_label`` 走真實 GhCli。"""

    def __init__(self, fake: Any, shell: LabelEditShell) -> None:
        self.fake = fake
        self.set_label = GhCli(shell, repo=REPO).set_label

    def __getattr__(self, name: str) -> Any:
        return getattr(self.fake, name)


def _stale_while_the_label_cannot_be_restored(
    tmp_path: Path, edit: ShellResult
) -> tuple[FakeWorld, StateStore, Ports]:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    _until_manual_merge(world, store)
    world.local_head = world.external_push()
    ports = world.ports()
    github: Any = RealLabelGitHub(ports.github, LabelEditShell(edit))
    return world, store, dataclasses.replace(ports, github=github)


@pytest.mark.parametrize(
    ("edit", "shown"),
    [
        (ShellResult(1, "", "HTTP 403: forbidden"), "HTTP 403"),
        (ShellResult(1, "", "HTTP 502: bad gateway"), "HTTP 502"),  # 重試用盡
        (ShellResult(0, "", ""), "read-back"),  # 指令成功但回讀沒有 label
    ],
    ids=["fatal", "retries_exhausted", "readback_mismatch"],
)
def test_a_failed_label_restore_keeps_stale_head_and_accept_head_usable(
    tmp_path: Path, edit: ShellResult, shown: str
) -> None:
    world, store, ports = _stale_while_the_label_cannot_be_restored(tmp_path, edit)

    for _ in range(2):  # 重跑再失敗仍是 stale_head
        result = run(store, ports)
        assert (result.status, result.reason) == (Status.BLOCKED, "stale_head"), load(store).pause

    s = load(store)
    assert s.pause is not None and s.pause["detail"].count(shown) == 1, s.pause["detail"]
    assert shown in s.evidence[Phase.MERGED.value][-1]["label_restore_error"]
    assert s.effects["label:add"]["status"] == "intent"

    out = io.StringIO()
    argv = ["accept-head", "--statement", "看過", "--repo", REPO, "--branch", BRANCH]
    code = cli.main(
        [*argv, "--state-dir", str(store.path.parent)],
        ports_factory=lambda _config: ports,
        out=out,
        cwd=tmp_path,
    )
    assert code == 0, out.getvalue()
    assert LABEL not in world.pr["labels"]

    run_once(world, store, make_config())  # label 恢復可寫：重驗時補貼

    assert LABEL in world.pr["labels"]


def test_a_rerun_while_still_stale_retries_the_failed_label_restore(tmp_path: Path) -> None:
    world, store, ports = _stale_while_the_label_cannot_be_restored(
        tmp_path, ShellResult(1, "", "HTTP 403: forbidden")
    )
    run(store, ports)

    result = run_once(world, store, make_config())

    assert result.reason == "stale_head" and LABEL in world.pr["labels"]
    assert "label_restore_error" not in load(store).evidence[Phase.MERGED.value][-1]


def test_a_usage_limit_during_label_restore_still_pauses(tmp_path: Path) -> None:
    _, store, ports = _stale_while_the_label_cannot_be_restored(
        tmp_path, ShellResult(1, "", "API rate limit exceeded")
    )

    assert run(store, ports).status is Status.PAUSED_USAGE_LIMIT


def test_an_interrupted_label_restore_is_finished_by_the_next_run(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    _until_manual_merge(world, store)
    world.local_head = world.external_push()
    crash = CrashOnFirst(lambda name: name == "effect:intent:label:add")
    with pytest.raises(SimulatedCrash):
        run_once(world, store, make_config(), hooks=crash)
    assert LABEL not in world.pr["labels"]

    result = run_once(world, store, make_config())

    assert result.reason == "stale_head" and LABEL in world.pr["labels"]


# ------------------------------------------------------------ J2 已併入的修復（真實 git）


def _merged_history(tmp_path: Path, case: str) -> tuple[FakeWorld, StateStore, Ports]:
    """PR commit E、A 已推送（A 是 state.head_sha），修復 B 回報完成後 PR 被 merge。

    ``case`` 決定 base 怎麼併入、被 merge 的 head（H）以及本機 PR 分支停在哪裡（L）。
    """
    repo = GitWorld(tmp_path)

    def commit_on(branch: str, start: str, name: str) -> str:
        sh("checkout", "-q", "-B", branch, start, cwd=repo.work)
        return write_commit(repo.work, name, f"{name}\n", name)

    def merge_into_main(head: str) -> str:
        sh("checkout", "-q", "-B", "m", "origin/main", cwd=repo.work)
        sh("merge", "-q", "--no-ff", "-m", "merge PR", head, cwd=repo.work)
        sh("push", "-q", "origin", "m:main", cwd=repo.work)
        return sh("rev-parse", "HEAD", cwd=repo.work)

    def squash_into_main() -> None:
        commit_on("squash", "origin/main", "squashed.txt")
        sh("push", "-q", "origin", "squash:main", cwd=repo.work)

    old_base = sh("rev-parse", "origin/main", cwd=repo.work)
    earlier = commit_on(BRANCH, "origin/main", "e.txt")
    pushed = commit_on(BRANCH, earlier, "a-change.txt")
    repo.git.push(BRANCH)
    fix = commit_on(BRANCH, pushed, "fix.txt")
    unknown = "f" * 40

    if case in ("merge_commit_head_advanced", "squash_head_advanced"):
        head = commit_on("other", fix, "c.txt")  # 他人在修復之上再推 C
        if case == "merge_commit_head_advanced":
            merge_into_main(head)
        else:
            squash_into_main()
        local = fix
    elif case == "merged_head_is_the_fix":  # 修復已推上 PR 並 merge
        merge_into_main(fix)
        head = local = fix
    elif case in ("reset_to_old_base", "reset_to_earlier_pr_commit"):
        squash_into_main()
        head = pushed
        local = old_base if case == "reset_to_old_base" else earlier
    elif case in ("reset_to_merge_commit", "reset_to_merge_commit_unknown_head"):
        local = merge_into_main(pushed)  # base tip 是 A 的後代，但不是 H 或 H 的祖先
        head = unknown if case.endswith("unknown_head") else pushed
    elif case in ("rebased_reset_to_new_base", "rewritten_without_the_fix"):
        new_base = commit_on("newbase", "origin/main", "base-moved.txt")
        sh("push", "-q", "origin", "newbase:main", cwd=repo.work)
        sh("checkout", "-q", "-B", "rewrite", pushed, cwd=repo.work)
        sh("rebase", "-q", "origin/main", cwd=repo.work)  # 他人改寫的歷史不含 B
        head = sh("rev-parse", "HEAD", cwd=repo.work)
        merge_into_main(head)
        local = new_base if case == "rebased_reset_to_new_base" else head
    else:
        assert case == "squash_unknown_head"
        squash_into_main()
        head, local = unknown, fix
    sh("checkout", "-q", "main", cwd=repo.work)
    sh("branch", "-f", BRANCH, local, cwd=repo.work)

    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.agent_latency_polls = 0
    world._new_pr(BRANCH, pushed)
    world.external_merge()
    world.pr["head"] = head
    request = {"kind": "review_fix", "findings": ["F1"], "seq": 1, "round": 1}
    seed(store, head_sha=pushed, round=1, fix=request, fix_seq=1, phase=Phase.FIXES_PUSHED)
    return world, store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world))


@needs_git
@pytest.mark.parametrize("case", ["merge_commit_head_advanced", "squash_head_advanced"])
def test_a_fix_contained_in_the_merged_head_counts_as_delivered(tmp_path: Path, case: str) -> None:
    world, store, ports = _merged_history(tmp_path, case)

    result = run(store, ports)

    assert result.status is Status.DONE, load(store).pause
    s = load(store)
    assert s.followup is None and s.carryover == [] and world.counts["pr_create"] == 0
    merged = s.evidence[Phase.FIXES_PUSHED.value][-1]
    assert (merged["unpushed_fix"], merged["findings"]) == (False, [])


@needs_git
@pytest.mark.parametrize(
    "case", ["merge_commit_head_advanced", "squash_head_advanced", "merged_head_is_the_fix"]
)
def test_findings_of_a_failed_fix_survive_even_if_its_commits_were_merged(
    tmp_path: Path, case: str
) -> None:
    world, store, ports = _merged_history(tmp_path, case)
    world.agent_done[f"fix:pr-{PR_NUMBER}:{BRANCH}:1"] = WorkResult(ok=False, payload={})

    result = run(store, ports)

    assert result.status is Status.DONE, load(store).pause
    s = load(store)
    assert s.carryover == ["F1"] and s.followup is None
    assert len(world.issues) == 1 and "- F1" in world.issues[0].body


@needs_git
@pytest.mark.parametrize(
    "case",
    [
        "reset_to_old_base",
        "reset_to_earlier_pr_commit",
        "reset_to_merge_commit",
        "reset_to_merge_commit_unknown_head",
        "rebased_reset_to_new_base",
        # 與「rebase 帶著修復再 merge」在 ref 上無法區分：本機分支 == 被 merge 的 head、非 A 的後代
        "rewritten_without_the_fix",
    ],
)
def test_a_local_branch_that_cannot_prove_the_fix_still_halts(tmp_path: Path, case: str) -> None:
    _, store, ports = _merged_history(tmp_path, case)

    result = run(store, ports)

    pause = load(store).pause
    assert (result.status, result.reason) == (Status.BLOCKED, "followup_source_unverified"), pause


@needs_git
@pytest.mark.parametrize("case", ["merge_commit_head_advanced", "squash_head_advanced"])
def test_findings_survive_a_merge_when_no_fix_was_reported(tmp_path: Path, case: str) -> None:
    """review 中被 merge：沒有任何修復回報，本機分支停在被 merge head 的祖先也不算解決。"""
    world, store, ports = _merged_history(tmp_path, case)
    pushed = load(store).head_sha
    findings = {"1": {"blocking": ["F1"], "deferred": [], "summary": ""}}
    seed(store, head_sha=pushed, round=1, findings=findings, phase=Phase.REVIEW_ROUND_N)

    run(store, ports)

    s = load(store)
    tracked = [*s.carryover, *(s.followup["findings"] if s.followup else [])]
    assert tracked == ["F1"], (s.pause, s.evidence)


@needs_git
def test_an_unreadable_merged_head_still_opens_the_followup(tmp_path: Path) -> None:
    _, store, ports = _merged_history(tmp_path, "squash_unknown_head")

    run(store, ports)

    assert load(store).followup is not None, load(store).pause
