"""情境測試：stale head、late CI、missing reviewer、mid-review merge、504、usage limit、清理。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fakes import BRANCH, PR_NUMBER, FakeWorld, make_config
from harness import drive, new_store, run_once
from pr_autopilot import resolve
from pr_autopilot.phases import Phase
from pr_autopilot.ports import GhError, JobStatus, UsageLimitReached
from pr_autopilot.state import LockedError, StateCorruptError, Status

GH_504 = GhError(
    "gh failed", stderr="HTTP 504: 504 Gateway Timeout (https://api.github.com/graphql)"
)


def scenario(tmp_path: Path, **kw: object) -> FakeWorld:
    world = FakeWorld(tmp_path, commits=0, **kw)  # type: ignore[arg-type]
    world.cleanup_safe = {BRANCH}
    return world


def baseline_summary() -> dict[str, int]:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        world = scenario(tmp)
        drive(world, new_store(tmp), make_config())
        return world.summary()


def blocked(res) -> bool:  # type: ignore[no-untyped-def]
    return res.status is Status.BLOCKED


# ------------------------------------------------------------ stale head SHA


def test_stale_head_blocks_the_push_and_nothing_is_pushed(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_push(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config, stop_on=blocked)

    s = store.load()
    assert s is not None and s.status is Status.BLOCKED
    assert s.pause["reason"] == "stale_head"
    assert world.summary()["push"] == 1, "只有初次發佈；review 修復不得在 head 已變的情況下推出"
    ev = s.evidence["FIXES_PUSHED"][-1]
    assert ev["expected"] != ev["actual"] and ev["actual"] == world.pr["head"]


def test_stale_head_is_resolved_only_by_a_human_who_rebinds_the_head(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_push(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config, stop_on=blocked)
    # 不重新綁定直接再跑：仍然擋住，且仍沒有推出任何東西
    again = run_once(world, store, config)
    assert again.status is Status.BLOCKED and world.summary()["push"] == 1

    # 人類把遠端的新 commit 併進本地，並明確接受新的 head
    world.local_head = world._commit(world.pr["head"])
    with store.lock():
        state = store.load()
        assert state is not None
        store.save(
            resolve.accept_remote_head(
                state,
                live_head=world.pr["head"],
                statement="我已 rebase 並看過對方的 commit",
                now=1.0,
            )
        )
    drive(world, store, config)
    assert world.summary()["push"] == 2
    final = store.load()
    assert final is not None and final.phase is Phase.CLEANED


def test_accept_remote_head_requires_a_statement() -> None:
    from pr_autopilot.state import State

    s = State.new(repo="a/b", branch="x", base="main")
    with pytest.raises(ValueError, match="statement"):
        resolve.accept_remote_head(s, live_head="h", statement=" ", now=0.0)


# ------------------------------------------------------------ late CI 註冊


def test_late_registered_check_is_not_ignored_and_ci_is_not_called_failed(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.ci_default = [
        [],
        [("lint", "pass")],
        [("lint", "pass")],  # 單看這裡，lint 已綠且穩定
        [("lint", "pass"), ("test", "pending")],  # test 晚到
        [("lint", "pass"), ("test", "pass")],
    ]
    drive(world, store, config)
    s = store.load()
    assert s is not None
    for ev in s.evidence["CI_GREEN"]:
        assert ev["names"] == ["lint", "test"], "不可在 test 註冊前就判綠"
    assert world.counts["agent_submit:ci_fix"] == 0


def test_checks_that_never_register_block_with_a_distinct_reason_not_a_fix(tmp_path: Path) -> None:
    world, store, config = (
        scenario(tmp_path),
        new_store(tmp_path),
        make_config(ci_register_deadline_s=120.0),
    )
    world.ci_default = [[]]
    drive(world, store, config, stop_on=blocked)
    s = store.load()
    assert s is not None
    assert s.pause["reason"] == "ci_never_registered"
    assert world.counts["agent_submit:ci_fix"] == 0, "沒註冊不是失敗，不能派去修 CI"
    assert sum(world.clock.sleeps) >= 120.0


def test_a_registered_failing_check_sends_a_ci_fix_and_the_new_head_is_judged_on_its_own(
    tmp_path: Path,
) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.ci_by_head["c1"] = [[], [("lint", "fail")]]  # implement 產生的第一個 head
    drive(world, store, config)
    assert world.counts["agent_submit:ci_fix"] == 1
    assert world.summary()["push"] == 3  # 初次 + CI 修復 + review 修復
    s = store.load()
    assert s is not None and len(s.ci) >= 2, "CI 結論必須按 head SHA 分開記錄"
    assert s.phase is Phase.CLEANED


# ------------------------------------------------------- missing reviewer 結果


def test_missing_reviewer_result_blocks_summary_until_a_human_decides(tmp_path: Path) -> None:
    world = scenario(tmp_path)
    store, config = new_store(tmp_path), make_config(reviewer_timeout_s=300.0)
    world.reviewer_plan[("codex", 1)] = [
        JobStatus(state="running"),
        JobStatus(state="success", result_present=False),  # 自報成功，但結果檔不存在
    ]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.status is Status.WAITING_HUMAN and r.phase is Phase.REVIEW_ROUND_N,
    )
    s = store.load()
    assert s is not None
    assert s.pause["reason"] == "reviewer_outstanding"
    assert "codex" in s.pause["detail"]
    assert world.counts["comment"] == 0, "還有 reviewer 未回報時不得貼 summary"
    assert world.counts["agent_submit:aggregate"] == 0

    with store.lock():
        s = store.load()
        assert s is not None
        store.save(
            resolve.mark_unavailable(
                s, voice="codex", round=1, reason="結果檔缺失；人類確認略過此聲部", now=1.0
            )
        )
    drive(world, store, config)
    body = world.pr["comments"][0]["body"]
    assert "codex" in body and "結果檔缺失" in body, "summary 必須揭露不可用的聲部與原因"


def test_a_reviewer_that_is_still_running_is_also_outstanding(tmp_path: Path) -> None:
    world = scenario(tmp_path)
    store, config = new_store(tmp_path), make_config(reviewer_timeout_s=300.0)
    world.reviewer_plan[("claude", 1)] = [JobStatus(state="running")]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.status is Status.WAITING_HUMAN and r.phase is Phase.REVIEW_ROUND_N,
    )
    assert world.counts["comment"] == 0
    assert world.counts["agent_submit:aggregate"] == 0


def test_a_failed_reviewer_is_terminal_but_zero_successful_voices_stops(tmp_path: Path) -> None:
    world = scenario(tmp_path)
    store, config = new_store(tmp_path), make_config()
    for voice in ("claude", "codex"):
        world.reviewer_plan[(voice, 1)] = [JobStatus(state="failed", reason="HTTP 502")]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.status is Status.WAITING_HUMAN and r.phase is Phase.REVIEW_ROUND_N,
    )
    s = store.load()
    assert s is not None and s.pause["reason"] == "no_successful_voice"
    assert world.counts["comment"] == 0


# ------------------------------------------------------------ mid-review merge


def test_merge_during_fix_moves_the_fix_to_a_new_pr_from_latest_main(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_merge(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config)

    s = store.load()
    assert s is not None
    assert s.merged_mid_review is True
    assert world.summary()["push"] == 2, "初次發佈 + follow-up 分支；已 merge 的 PR 分支不得再推"
    assert world.remote_branch[BRANCH] == world.prs[PR_NUMBER]["head"]
    assert world.summary()["followup_branch"] == 1
    assert world.summary()["pr_create"] == 2
    assert world.summary()["push_to_base"] == 0
    assert world.followup is not None
    assert world.followup["name"] == f"followup/pr-{PR_NUMBER}-fixes"
    assert s.followup["pr"] == PR_NUMBER + 1
    assert s.followup["findings"] == ["F1: 缺少錯誤處理"]
    assert world.prs[PR_NUMBER + 1]["head_ref"] == world.followup["name"]
    assert s.phase is Phase.CLEANED


def test_follow_up_pr_gets_its_own_state_linked_to_the_parent(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_merge(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config)
    child_path = store.path.parent / f"pr-{PR_NUMBER + 1}.json"
    assert child_path.is_file()
    from pr_autopilot.state import StateStore

    child = StateStore(child_path).load()
    assert child is not None
    assert child.parent == {"pr": PR_NUMBER}
    assert child.pr == PR_NUMBER + 1
    # 子 PR 的 Review Contract 是 autopilot 擬的草稿，必須從 PUSH 起跑、先經人類確認才送 review
    assert child.phase is Phase.PUSH and child.status is Status.RUNNING
    assert child.pr_body and "## Review Contract" in child.pr_body


def test_follow_up_is_never_built_from_a_stale_main(tmp_path: Path) -> None:
    """fake 的 create_followup_branch 在沒有 fetch 最新 origin/main 時會 AssertionError。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_merge(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config)
    assert world.fetched_main == world.origin_main
    assert world.counts["fetch"] >= 2


def test_merge_during_review_with_nothing_to_move_just_continues_to_merged(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on("reviewers.poll", lambda w: w.external_merge(), nth=1)
    drive(world, store, config)
    s = store.load()
    assert s is not None and s.merged_mid_review is True
    assert world.summary()["followup_branch"] == 0
    assert world.summary()["pr_create"] == 1
    assert world.summary()["comment"] == 0, "已 merge 的 PR 不再貼 review summary"
    assert world.counts["agent_submit:aggregate"] == 0, "輪詢中就發現已 merge：不該再白做彙整"
    assert s.phase is Phase.CLEANED


def test_merge_after_aggregation_files_the_unfixed_findings_as_an_issue_not_a_pr(
    tmp_path: Path,
) -> None:
    """彙整完、修復還沒開始就被 merge：沒有 code 可搬，blocking findings 改列 follow-up issue。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: w.external_merge(),
        when=lambda w: any(k.startswith("aggregate:") for k in w.agent_done),
    )
    drive(world, store, config)
    s = store.load()
    assert s is not None and s.merged_mid_review is True
    assert world.summary()["comment"] == 0, "已 merge 的 PR 不再貼 review summary"
    assert world.summary()["followup_branch"] == 0 and world.summary()["pr_create"] == 1
    assert world.summary()["issue_create"] == 1
    body = world.issues[0].body
    assert "F1: 缺少錯誤處理" in body, "merge 時尚未修復的 blocking finding 不可遺失"
    assert body.startswith(f"來源：PR #{PR_NUMBER}（merge commit {s.merge_commit}）")


def test_merged_pr_without_a_verified_merge_sha_blocks_and_files_no_issue(tmp_path: Path) -> None:
    """取得已核實的 merge commit SHA 前，不得建票（Step 10b 的前置條件）。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on(
        "github.view_pr",
        lambda w: (w.external_merge(), w.pr.update(merge_commit=None)),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    drive(world, store, config, stop_on=blocked)
    s = store.load()
    assert s is not None and s.pause["reason"] == "merge_sha_missing"
    assert world.summary()["issue_create"] == 0
    assert world.summary()["retro_write"] == 0


def test_closed_pr_mid_review_is_abandoned_and_label_removed(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.on("reviewers.poll", lambda w: w.pr.update(state="CLOSED"), nth=1)
    drive(world, store, config, stop_on=lambda r: r.status is Status.ABANDONED)
    res = store.load()
    assert res is not None and res.status is Status.ABANDONED
    assert world.counts["label_remove"] == 1
    assert world.summary()["push"] == 1


# ------------------------------------------------------------ 504／退避


@pytest.mark.parametrize(
    ("point", "counter", "expected"),
    [
        ("github.post_comment", "comment", 2),
        ("github.create_issue", "issue_create", 1),
        ("github.create_pr", "pr_create", 1),
        ("git.push", "push", 2),
    ],
)
def test_504_after_the_write_landed_does_not_duplicate_it(
    tmp_path: Path, point: str, counter: str, expected: int
) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault(point, GH_504, times=1, after_effect=True)
    drive(world, store, config)
    assert world.counts[counter] == expected
    assert 1.0 in world.clock.sleeps, "必須有第一次退避"


def test_504_before_the_write_retries_and_still_writes_once(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault("github.post_comment", GH_504, times=2, after_effect=False)
    drive(world, store, config)
    assert world.counts["comment"] == 2
    seq = world.clock.sleeps
    assert any(seq[i : i + 2] == [1.0, 2.0] for i in range(len(seq))), seq


def test_persistent_504_exhausts_retries_and_blocks_without_writing(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault("github.post_comment", GH_504, times=99, after_effect=False)
    drive(world, store, config, stop_on=blocked)
    s = store.load()
    assert s is not None and s.pause["reason"] == "retries_exhausted"
    assert world.counts["comment"] == 0
    seq = world.clock.sleeps
    assert any(seq[i : i + 3] == [1.0, 2.0, 4.0] for i in range(len(seq))), seq


def test_non_transient_error_is_not_retried(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault("github.post_comment", GhError("x", stderr="HTTP 404: Not Found"), times=1)
    drive(world, store, config, stop_on=blocked)
    s = store.load()
    assert s is not None and s.pause["reason"] == "fatal_error"
    assert world.calls["github.post_comment"] == 1


# ------------------------------------------------------------ usage limit


def test_usage_limit_pauses_writes_a_handover_and_resumes_exactly_once(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    limit = UsageLimitReached(
        "Claude usage limit reached. Your limit will reset at 5pm (Asia/Taipei)"
    )
    world.fault("agent.collect", limit, times=1)

    first = run_once(world, store, config)
    assert first.status is Status.PAUSED_USAGE_LIMIT
    s = store.load()
    assert s is not None
    assert s.pause["reason"] == "usage_limit"
    assert world.handovers, "撞到 usage limit 必須寫 handover"
    text = world.handovers[0]
    for needle in ("IMPLEMENT", "5pm", "pr_autopilot", s.head_sha or s.branch):
        assert needle in text, needle
    assert world.summary() == dict.fromkeys(world.summary(), 0), "暫停前不得有任何副作用"

    drive(world, store, config)  # 額度恢復後接續
    assert world.summary() == baseline_summary()
    assert store.load().status is Status.DONE  # type: ignore[union-attr]


def test_usage_limit_after_a_landed_write_does_not_repeat_it(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault(
        "github.post_comment",
        UsageLimitReached("You've hit your usage limit"),
        times=1,
        after_effect=True,
    )
    drive(world, store, config)
    assert world.summary() == baseline_summary()


def test_github_primary_rate_limit_is_treated_as_a_pause_not_retried(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault(
        "github.view_pr",
        GhError("x", stderr="HTTP 403: API rate limit exceeded for user ID 1."),
        times=1,
    )
    # 第一個 view_pr 發生在 CI 輪詢（PR 剛建立之後）
    drive(world, store, config, stop_on=lambda r: r.status is Status.PAUSED_USAGE_LIMIT)
    s = store.load()
    assert s is not None and s.pause["reason"] == "usage_limit"
    assert world.calls["github.view_pr"] == 1, "rate limit 不可原地重試"
    assert 1.0 not in world.clock.sleeps, "rate limit 不可走暫時性錯誤的退避"
    assert world.handovers, "暫停時必須寫 handover"


# ------------------------------------------------------------ 清理（destructive）


def _until_cleanup_request(world: FakeWorld, store, config) -> None:  # type: ignore[no-untyped-def]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.CLEANED and r.status is Status.WAITING_HUMAN,
    )


def test_cleanup_deletes_nothing_without_approval(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    _until_cleanup_request(world, store, config)
    s = store.load()
    assert s is not None
    assert s.pause["kind"] == "destructive_cleanup"
    assert s.pause["request"] == {"branches": [BRANCH], "worktrees": []}
    assert world.counts["cleanup_delete"] == 0
    run_once(world, store, config)
    assert world.counts["cleanup_delete"] == 0


def test_cleanup_only_touches_the_approved_branch(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.cleanup_safe = {BRANCH, "someone-elses"}
    world.local_branches.add("someone-elses")
    drive(world, store, config)
    assert BRANCH not in world.local_branches
    assert "someone-elses" in world.local_branches
    assert world.counts["cleanup_delete"] == 1


def test_cleanup_that_is_kept_is_a_terminal_outcome_not_a_retry_loop(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.cleanup_safe = set()
    world.cleanup_keep = {BRANCH}  # 呼叫端所在分支／被 lock 的 worktree
    drive(world, store, config)
    s = store.load()
    assert s is not None and s.status is Status.DONE
    out = s.evidence["CLEANED"][-1]
    assert out["outcome"] == "kept"
    assert "main repo" in out["hint"] or "主 repo" in out["hint"]
    assert world.counts["cleanup_delete"] == 0
    calls = world.calls["cleaner.report"]
    run_once(world, store, config)
    assert world.calls["cleaner.report"] == calls, "已終止的清理不可重新探測"


def test_cleanup_approval_for_a_different_branch_set_is_not_accepted(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    _until_cleanup_request(world, store, config)
    with store.lock():
        s = store.load()
        assert s is not None
        from pr_autopilot import approvals

        store.save(
            approvals.grant(
                s,
                "destructive_cleanup",
                statement="只核准別的分支",
                payload={"branches": ["other"]},
                now=1.0,
            )
        )
    run_once(world, store, config)
    assert world.counts["cleanup_delete"] == 0


# ------------------------------------------------------------ 其他


def test_repo_without_the_review_label_continues_and_says_so(tmp_path: Path) -> None:
    """對應 review-label.sh 的 exit 10：沒有 review-in-progress label 不是失敗，但要揭露。"""
    from pr_autopilot.adapters import LabelMissing

    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault("github.set_label", LabelMissing("review-in-progress"), times=99)
    drive(world, store, config)
    s = store.load()
    assert s is not None and s.phase is Phase.CLEANED
    notes = [e.get("note", "") for e in s.evidence["PUSH"]]
    assert any("沒有 review-in-progress 阻擋機制" in n for n in notes)
    assert world.counts["label_add"] == 0 and world.counts["label_remove"] == 0


def test_waiting_agent_is_reported_and_the_work_is_submitted_only_once(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.agent_latency_polls = 3
    trace = drive(world, store, config)
    assert sum(1 for t in trace if t == "IMPLEMENT:waiting_agent") == 3
    assert world.counts["agent_submit:implement"] == 1


def test_poll_budget_returns_waiting_external_instead_of_sleeping_forever(tmp_path: Path) -> None:
    world, store = scenario(tmp_path), new_store(tmp_path)
    config = make_config(poll_budget_s=45.0)
    seen: set[str] = set()

    def note(res) -> bool:  # type: ignore[no-untyped-def]
        seen.add(res.status.value)
        return False

    drive(world, store, config, stop_on=note)
    assert "waiting_external" in seen
    assert world.summary() == baseline_summary()


def test_corrupt_state_file_is_refused_not_overwritten(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{ truncated", encoding="utf-8")
    with pytest.raises(StateCorruptError):
        run_once(world, store, config)
    assert store.path.read_text(encoding="utf-8") == "{ truncated"
    assert world.summary() == dict.fromkeys(world.summary(), 0)


def test_second_runner_on_the_same_pr_is_refused(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    with store.lock(), pytest.raises(LockedError):
        run_once(world, store, config)
    assert world.summary() == dict.fromkeys(world.summary(), 0)
