"""invariant 純函式測試：這些是整個 autopilot 的安全邊界，不依賴 runner。"""

from __future__ import annotations

import pytest
from pr_autopilot.invariants import (
    CIObservation,
    NotFastForwardError,
    PRNotOpenError,
    StalePushError,
    can_summarize,
    check_push_allowed,
    ci_verdict,
    outstanding_reviewers,
    require_merge_sha,
)
from pr_autopilot.ports import PRView

VOICES = ("claude", "codex", "gemini")


def job(state: str, *, result: bool = True, reason: str = "") -> dict[str, object]:
    return {"state": state, "result_present": result, "reason": reason}


# ----------------------------------------------- invariant 1：reviewer outstanding


def test_all_voices_with_results_can_summarize() -> None:
    jobs = {v: job("success") for v in VOICES}
    assert outstanding_reviewers(jobs, VOICES) == []
    assert can_summarize(jobs, VOICES)


@pytest.mark.parametrize("state", ["running", "pending", "dispatched"])
def test_unfinished_job_is_outstanding(state: str) -> None:
    jobs = {"claude": job("success"), "codex": job(state)}
    assert outstanding_reviewers(jobs, ("claude", "codex")) == ["codex"]
    assert not can_summarize(jobs, ("claude", "codex"))


def test_voice_never_dispatched_is_outstanding() -> None:
    jobs = {"claude": job("success")}
    assert outstanding_reviewers(jobs, ("claude", "codex")) == ["codex"]


def test_success_without_result_is_outstanding() -> None:
    """job 自報成功但結果檔不存在：不是成功。"""
    jobs = {"claude": job("success"), "codex": job("success", result=False)}
    assert outstanding_reviewers(jobs, ("claude", "codex")) == ["codex"]
    assert not can_summarize(jobs, ("claude", "codex"))


def test_explicit_unavailable_and_failed_are_terminal() -> None:
    jobs = {
        "claude": job("success"),
        "codex": job("unavailable", reason="HTTP 502"),
        "gemini": job("failed", reason="exit 1"),
    }
    assert outstanding_reviewers(jobs, VOICES) == []
    assert can_summarize(jobs, VOICES)


def test_unavailable_without_a_reason_is_still_outstanding() -> None:
    """降級必須留下原因，否則無法在 summary 揭露。"""
    jobs = {"claude": job("success"), "codex": job("unavailable", reason="")}
    assert outstanding_reviewers(jobs, ("claude", "codex")) == ["codex"]


def test_no_expected_voices_is_an_error() -> None:
    with pytest.raises(ValueError, match="expected"):
        outstanding_reviewers({}, ())


# -------------------------------------------------- invariant 2：CI 註冊後才算失敗


def obs(at: float, *checks: tuple[str, str]) -> CIObservation:
    return CIObservation(at=at, checks=tuple(checks))


KW = {
    "started_at": 0.0,
    "settle_s": 60.0,
    "stable_polls": 2,
    "register_deadline_s": 600.0,
    "timeout_s": 7200.0,
}


def test_no_checks_yet_is_not_registered_never_failed() -> None:
    v = ci_verdict([obs(0), obs(30)], now=30.0, **KW)
    assert v.kind == "not_registered"


def test_empty_history_is_not_registered() -> None:
    assert ci_verdict([], now=1.0, **KW).kind == "not_registered"


def test_never_registered_after_deadline_is_its_own_verdict_not_failure() -> None:
    v = ci_verdict([obs(0), obs(601)], now=601.0, **KW)
    assert v.kind == "never_registered"
    assert v.kind != "failed"


def test_failure_only_counts_once_registered() -> None:
    v = ci_verdict([obs(0), obs(30, ("lint", "fail"))], now=30.0, **KW)
    assert v.kind == "failed"
    assert v.names == ("lint",)


def test_cancelled_check_counts_as_failed() -> None:
    v = ci_verdict([obs(0, ("lint", "cancel"))], now=0.0, **KW)
    assert v.kind == "failed"


def test_pending_checks_are_pending() -> None:
    v = ci_verdict([obs(0, ("lint", "pending"))], now=0.0, **KW)
    assert v.kind == "pending"


def test_green_requires_settle_window_and_stable_polls() -> None:
    history = [obs(0, ("lint", "pass")), obs(30, ("lint", "pass"))]
    # 兩次穩定，但還沒滿 60 秒的 settle window
    assert ci_verdict(history, now=30.0, **KW).kind == "settling"
    history.append(obs(60, ("lint", "pass")))
    assert ci_verdict(history, now=60.0, **KW).kind == "green"


def test_late_registered_second_check_resets_stability() -> None:
    """第一個 check 已綠、第二個才出現：不可因為前一個綠就判綠。"""
    history = [
        obs(0, ("lint", "pass")),
        obs(30, ("lint", "pass")),
        obs(60, ("lint", "pass"), ("test", "pending")),
    ]
    assert ci_verdict(history, now=60.0, **KW).kind == "pending"
    history += [obs(90, ("lint", "pass"), ("test", "pass"))]
    # 名稱集合剛變動，需要重新累積 stable polls 與 settle window
    assert ci_verdict(history, now=90.0, **KW).kind == "settling"
    history += [
        obs(120, ("lint", "pass"), ("test", "pass")),
        obs(150, ("lint", "pass"), ("test", "pass")),
    ]
    assert ci_verdict(history, now=150.0, **KW).kind == "green"


def test_required_checks_must_be_present() -> None:
    history = [obs(0, ("lint", "pass")), obs(60, ("lint", "pass")), obs(120, ("lint", "pass"))]
    v = ci_verdict(history, now=120.0, required=("lint", "test"), **KW)
    assert v.kind == "settling"
    assert "test" in v.detail


def test_stable_polls_is_enforced_independently_of_the_settle_window() -> None:
    """settle 視窗為 0 時，穩定次數仍要單獨成立（mutation 驗證抓到過兩者互相遮蔽）。"""
    kw = {**KW, "settle_s": 0.0, "stable_polls": 3}
    history = [obs(0, ("lint", "pass")), obs(1, ("lint", "pass"))]
    assert ci_verdict(history, now=1.0, **kw).kind == "settling"
    history.append(obs(2, ("lint", "pass")))
    assert ci_verdict(history, now=2.0, **kw).kind == "green"


def test_skipping_counts_as_passing() -> None:
    history = [obs(0, ("a", "pass"), ("b", "skipping")), obs(60, ("a", "pass"), ("b", "skipping"))]
    assert ci_verdict(history, now=60.0, **KW).kind == "green"


def test_timeout_when_never_settles() -> None:
    history = [obs(0, ("lint", "pending")), obs(7300, ("lint", "pending"))]
    assert ci_verdict(history, now=7300.0, **KW).kind == "timeout"


def test_failure_beats_timeout() -> None:
    history = [obs(7300, ("lint", "fail"))]
    assert ci_verdict(history, now=7300.0, **KW).kind == "failed"


# ------------------------------------------- invariant 3：push 前 re-fetch 並比對


def view(**over: object) -> PRView:
    base: dict[str, object] = {
        "number": 1,
        "state": "OPEN",
        "head_sha": "h1",
        "head_ref": "feat/x",
        "base_ref": "main",
    }
    base.update(over)
    return PRView(**base)  # type: ignore[arg-type]


def ancestor(a: str, b: str) -> bool:
    return (a, b) in {("h1", "h2"), ("h1", "h1")}


def test_push_allowed_when_open_head_matches_and_fast_forward() -> None:
    check_push_allowed(expected_head="h1", live=view(), local_head="h2", is_ancestor=ancestor)


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
def test_push_refused_when_pr_not_open(state: str) -> None:
    with pytest.raises(PRNotOpenError) as ei:
        check_push_allowed(
            expected_head="h1", live=view(state=state), local_head="h2", is_ancestor=ancestor
        )
    assert ei.value.state == state


def test_push_refused_when_remote_head_moved() -> None:
    with pytest.raises(StalePushError) as ei:
        check_push_allowed(
            expected_head="h1", live=view(head_sha="hX"), local_head="h2", is_ancestor=ancestor
        )
    assert (ei.value.expected, ei.value.actual) == ("h1", "hX")


def test_push_refused_when_not_fast_forward() -> None:
    with pytest.raises(NotFastForwardError):
        check_push_allowed(expected_head="h1", live=view(), local_head="hZ", is_ancestor=ancestor)


def test_push_checks_state_before_head() -> None:
    """已 merge 的 PR head 一定「變了」；要回報 MERGED 而不是 stale head。"""
    with pytest.raises(PRNotOpenError):
        check_push_allowed(
            expected_head="h1",
            live=view(state="MERGED", head_sha="other"),
            local_head="h2",
            is_ancestor=ancestor,
        )


# ------------------------------------------ 取得已核實 merge SHA 前不得建票


def test_require_merge_sha_accepts_a_sha() -> None:
    assert require_merge_sha("90b6066b64438a9cdd635ff6267e558e025cc86f")


@pytest.mark.parametrize("bad", [None, "", "   "])
def test_require_merge_sha_rejects_empty(bad: str | None) -> None:
    with pytest.raises(ValueError, match="merge"):
        require_merge_sha(bad)
