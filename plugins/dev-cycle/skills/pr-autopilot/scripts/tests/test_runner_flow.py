"""runner 主流程：happy path、核准閘門、冪等重跑、每個 phase 的 evidence。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import BRANCH, PR_NUMBER, FakeWorld, auto_human, digest, make_config
from harness import drive, new_store, run_once
from pr_autopilot import approvals
from pr_autopilot.phases import Phase
from pr_autopilot.state import Status

EXPECTED_ROUTE = [
    "PREFLIGHT",
    "IMPLEMENT",
    "PUSH",
    "CI_REGISTERED",
    "CI_GREEN",
    "REVIEW_ROUND_N",
    "FIXES_PUSHED",
    "CI_REGISTERED",
    "CI_GREEN",
    "REVIEW_ROUND_N",
    "CONVERGED",
    "MERGE_APPROVAL",
    "MERGED",
    "RETRO_WRITTEN",
    "FOLLOWUPS_FILED",
    "CLEANED",
]


def scenario(tmp_path: Path, **kw: object) -> FakeWorld:
    world = FakeWorld(tmp_path, commits=0, **kw)  # type: ignore[arg-type]
    world.cleanup_safe = {BRANCH}
    return world


def test_happy_path_walks_every_phase_in_order(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    state = store.load()
    assert state is not None
    assert state.phase is Phase.CLEANED
    assert state.status is Status.DONE
    route = [h["detail"].split("->")[1] for h in state.history if h["event"] == "transition"]
    assert route == EXPECTED_ROUTE[1:]


def test_happy_path_side_effects_happen_exactly_once(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    assert world.summary() == {
        "push": 2,  # 初次發佈 + review 修復
        "pr_create": 1,
        "label_add": 1,
        "label_remove": 1,
        "comment": 2,  # round 1、round 2 各一則 summary
        "issue_create": 1,  # round 1 的 verified deferred
        "retro_write": 1,
        "merge": 0,  # 預設 manual：autopilot 不執行 merge
        "cleanup_delete": 1,
        "followup_branch": 0,
        "push_to_base": 0,
    }
    assert world.counts["agent_submit:implement"] == 1
    assert world.counts["agent_submit:review_fix"] == 1
    assert world.counts["agent_submit:aggregate"] == 2
    assert world.counts["agent_submit:retro"] == 1


def test_state_records_head_sha_findings_ci_and_reviewers(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    s = store.load()
    assert s is not None
    assert s.pr == PR_NUMBER
    assert s.head_sha == world.pr["head"]
    assert s.round == 2
    assert s.findings["1"]["blocking"] == ["F1: 缺少錯誤處理"]
    assert s.findings["2"]["blocking"] == []
    assert set(s.reviewers["1"]) == {"claude", "codex"}
    assert all(j["state"] == "success" and j["result_present"] for j in s.reviewers["1"].values())
    first_head = next(iter(s.ci))
    assert s.ci[first_head]["run_ids"], "CI run id 必須被記錄"
    assert s.merge_commit == world.pr["merge_commit"]


def test_every_phase_leaves_evidence(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    s = store.load()
    assert s is not None
    for phase in Phase:
        assert s.evidence.get(phase.value), f"{phase.value} 沒有 evidence"
    assert s.evidence["MERGED"][-1]["merge_commit"] == world.pr["merge_commit"]


def test_rerunning_a_completed_state_does_nothing(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    before = world.summary()
    history_len = len(store.load().history)  # type: ignore[union-attr]
    res = run_once(world, store, config)
    assert res.status is Status.DONE
    assert world.summary() == before
    assert len(store.load().history) == history_len  # type: ignore[union-attr]


# --------------------------------------------------------------- 核准閘門


def test_nothing_is_pushed_before_the_review_contract_is_confirmed(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    res = run_once(world, store, config)
    while res.status is Status.WAITING_AGENT:  # IMPLEMENT 是 agent 工作，先等它完成
        res = run_once(world, store, config)
    assert res.status is Status.WAITING_HUMAN
    pause = store.load().pause  # type: ignore[union-attr]
    assert pause["reason"] == "approval_required"
    assert pause["kind"] == "review_contract"
    assert pause["request"] == {"body_sha256": digest(make_config().pr_body)}
    assert world.summary()["push"] == 0
    assert world.summary()["pr_create"] == 0


def test_merge_is_never_attempted_without_approval(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()

    def stop_at_merge_approval(res: object) -> bool:
        return res.phase is Phase.MERGE_APPROVAL and res.status is Status.WAITING_HUMAN  # type: ignore[attr-defined]

    drive(world, store, config, auto_merge=True, stop_on=stop_at_merge_approval)
    s = store.load()
    assert s is not None
    assert s.pause["kind"] == "merge"
    assert set(s.pause["request"]) >= {"head_sha", "ci_run_ids", "infra"}
    assert world.counts["merge"] == 0
    assert world.pr["state"] == "OPEN"
    # 再跑一次仍不 merge
    run_once(world, store, config, auto_merge=True)
    assert world.counts["merge"] == 0


def test_manual_mode_prints_the_command_and_only_observes_the_merge(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)  # 預設 manual
    assert world.counts["merge"] == 0
    assert world.counts["human_merge"] == 1
    assert world.counts["merge_instruction"] >= 1
    s = store.load()
    assert s is not None and "gh pr merge" in s.evidence["MERGE_APPROVAL"][-1]["instruction"]


def test_auto_merge_mode_merges_exactly_once_after_approval(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config(merge_mode="auto")
    drive(world, store, config, auto_merge=True)
    assert world.counts["merge"] == 1
    assert world.counts["human_merge"] == 0


def test_merge_approval_carries_the_humans_version_bump_decision(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    s = store.load()
    assert s is not None
    assert s.approvals["merge"]["extras"] == {"version_bump": "patch"}
    assert s.approvals["merge"]["statement"].startswith("我看過了")


def test_merge_without_version_bump_decision_does_not_count_as_approved(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    s = store.load()
    assert s is not None
    # 人類核准了 merge，但沒有給 version bump 決定
    s = approvals.grant(s, "merge", statement="ok", payload=s.pause["request"], now=0.0)
    store.save(s)

    res = run_once(world, store, config)

    assert res.phase is Phase.MERGE_APPROVAL
    assert res.status is Status.WAITING_HUMAN
    assert "version_bump" in store.load().pause["detail"]  # type: ignore[union-attr]
    assert world.counts["merge_instruction"] == 0
    assert world.pr["state"] == "OPEN"


def test_approved_head_that_moved_before_merge_is_not_merged(tmp_path: Path) -> None:
    """核准後遠端 head 又變了：merge 前 re-fetch 必須攔下。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config(merge_mode="auto")
    drive(
        world,
        store,
        config,
        auto_merge=True,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    auto_human(store, world)  # 人類核准
    world.external_push()  # 核准後有人又推了新 commit
    res = run_once(world, store, config, auto_merge=True)
    assert res.status is Status.BLOCKED
    assert store.load().pause["reason"] == "stale_head"  # type: ignore[union-attr]
    assert world.counts["merge"] == 0
    assert world.pr["state"] == "OPEN"


# ---------------------------------------------------------------- 起點


def test_head_moving_while_waiting_for_the_manual_merge_is_blocked(tmp_path: Path) -> None:
    """MERGED 階段自己也要 re-fetch：等人類手動 merge 的期間 head 被動過，不可繼續當作已核准。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGED and r.status is Status.WAITING_HUMAN,
    )
    assert store.load().pause["reason"] == "awaiting_manual_merge"  # type: ignore[union-attr]
    world.external_push()  # 人類還沒 merge，別人又推了新 commit

    res = run_once(world, store, config)

    assert res.status is Status.BLOCKED
    assert store.load().pause["reason"] == "stale_head"  # type: ignore[union-attr]
    assert world.pr["state"] == "OPEN" and world.counts["human_merge"] == 0


def test_refuses_to_run_on_the_base_branch(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.branch = "main"
    res = run_once(world, store, config)
    assert res.status is Status.BLOCKED
    assert store.load().pause["reason"] == "wrong_branch"  # type: ignore[union-attr]
    assert world.summary()["push"] == 0


def test_refuses_a_dirty_worktree(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path, pr_exists=True), new_store(tmp_path), make_config()
    world.clean = False
    res = run_once(world, store, config)
    assert res.status is Status.BLOCKED
    assert store.load().pause["reason"] == "dirty_worktree"  # type: ignore[union-attr]


def test_existing_open_pr_skips_implement_and_pr_creation(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=1, pr_exists=True)
    world.cleanup_safe = {BRANCH}
    store, config = new_store(tmp_path), make_config()
    drive(world, store, config)
    assert world.counts["pr_create"] == 0
    assert world.counts["agent_submit:implement"] == 0
    route = [h["detail"].split("->")[1] for h in store.load().history if h["event"] == "transition"]  # type: ignore[union-attr]
    assert "IMPLEMENT" not in route


def test_pr_already_merged_at_start_goes_straight_to_merged(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=1, pr_exists=True)
    world.cleanup_safe = {BRANCH}
    world.external_merge()
    store, config = new_store(tmp_path), make_config()
    drive(world, store, config)
    assert world.summary()["push"] == 0
    assert world.counts["agent_submit:aggregate"] == 0
    s = store.load()
    assert s is not None and s.phase is Phase.CLEANED


def test_closed_pr_is_not_claimed_and_nothing_is_pushed_without_approval(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=1, pr_exists=True)
    world.pr["state"] = "CLOSED"
    store, config = new_store(tmp_path), make_config()
    res = run_once(world, store, config)
    s = store.load()
    assert s is not None and s.pr is None
    assert res.status is Status.WAITING_HUMAN and s.pause["kind"] == "review_contract"
    assert world.summary()["push"] == 0


def test_infra_touching_pr_surfaces_terraform_and_migration_in_the_merge_request(
    tmp_path: Path,
) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.changed_paths = ["infra/main.tf", "alembic/versions/001_add.py", "src/x.py"]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    req = store.load().pause["request"]  # type: ignore[union-attr]
    assert set(req["infra"]) == {"terraform_apply", "db_migration"}


@pytest.mark.parametrize("paths", [["src/x.py"], ["README.md"]])
def test_plain_pr_has_no_infra_flags(tmp_path: Path, paths: list[str]) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.changed_paths = paths
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    assert store.load().pause["request"]["infra"] == []  # type: ignore[union-attr]
