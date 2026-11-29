"""暫時性錯誤退避、usage limit 判定，以及「非冪等寫入重試前先 probe」。"""

from __future__ import annotations

import pytest
from pr_autopilot.ports import GhError, UsageLimitReached
from pr_autopilot.retry import RetriesExhausted, RetryPolicy, call_with_retry, classify

GH_504 = GhError(
    "gh failed",
    stderr="HTTP 504: 504 Gateway Timeout (https://api.github.com/repos/acme/widgets/issues/1/comments)",
)


@pytest.mark.parametrize(
    "text",
    [
        "HTTP 504: 504 Gateway Timeout (https://api.github.com/graphql)",
        "HTTP 502: Bad Gateway (https://api.github.com/graphql)",
        "HTTP 503: Service Unavailable",
        'Post "https://api.github.com/graphql": net/http: TLS handshake timeout',
        "read tcp 10.0.0.1:5000->140.82.112.6:443: read: connection reset by peer",
        "HTTP 403: You have exceeded a secondary rate limit. Please wait a few minutes",
        "operation timed out",
    ],
)
def test_known_transient_errors(text: str) -> None:
    assert classify(GhError("x", stderr=text)) == "transient"


@pytest.mark.parametrize(
    "text",
    [
        "HTTP 404: Not Found (https://api.github.com/repos/acme/nope)",
        "HTTP 401: Bad credentials",
        "GraphQL: Could not resolve to a PullRequest with the number of 99999999. (repository.pullRequest)",
        "no checks reported on the 'feat/x' branch",
    ],
)
def test_known_fatal_errors_are_not_retried(text: str) -> None:
    assert classify(GhError("x", stderr=text)) == "fatal"


@pytest.mark.parametrize(
    "text",
    [
        "Claude usage limit reached. Your limit will reset at 5pm (Asia/Taipei)",
        "You've hit your usage limit",
        "HTTP 403: API rate limit exceeded for user ID 1.",
    ],
)
def test_usage_limit_is_its_own_kind(text: str) -> None:
    assert classify(GhError("x", stderr=text)) == "usage_limit"


def test_usage_limit_exception_type_is_usage_limit() -> None:
    assert classify(UsageLimitReached("x")) == "usage_limit"


def test_non_gh_exceptions_are_fatal() -> None:
    assert classify(ValueError("bad input")) == "fatal"


def test_retries_transient_with_exponential_backoff() -> None:
    sleeps: list[float] = []
    calls: list[int] = []

    def fn() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise GH_504
        return "ok"

    out = call_with_retry(
        fn, policy=RetryPolicy(max_attempts=5, base=1.0, factor=2.0, cap=30.0), sleep=sleeps.append
    )
    assert out == "ok"
    assert sleeps == [1.0, 2.0]
    assert len(calls) == 3


def test_backoff_is_capped() -> None:
    sleeps: list[float] = []

    def fn() -> str:
        raise GH_504

    with pytest.raises(RetriesExhausted) as ei:
        call_with_retry(
            fn,
            policy=RetryPolicy(max_attempts=4, base=10.0, factor=10.0, cap=30.0),
            sleep=sleeps.append,
        )
    assert sleeps == [10.0, 30.0, 30.0]
    assert ei.value.attempts == 4
    assert isinstance(ei.value.last, GhError)


def test_fatal_error_is_raised_immediately_without_sleep() -> None:
    sleeps: list[float] = []
    calls: list[int] = []

    def fn() -> str:
        calls.append(1)
        raise GhError("x", stderr="HTTP 404: Not Found")

    with pytest.raises(GhError):
        call_with_retry(fn, policy=RetryPolicy(), sleep=sleeps.append)
    assert calls == [1] and sleeps == []


def test_usage_limit_is_not_retried_and_surfaces_as_usage_limit() -> None:
    sleeps: list[float] = []

    def fn() -> str:
        raise GhError("x", stderr="Claude usage limit reached. Your limit will reset at 5pm")

    with pytest.raises(UsageLimitReached) as ei:
        call_with_retry(fn, policy=RetryPolicy(), sleep=sleeps.append)
    assert sleeps == []
    assert "5pm" in str(ei.value)


def test_probe_short_circuits_when_the_write_already_landed() -> None:
    """504 但留言其實已送出：probe 找到就直接當成功，不可再寫第二次。"""
    writes: list[int] = []
    landed: list[str] = []

    def fn() -> str:
        writes.append(1)
        landed.append("comment-1")
        raise GH_504

    def probe() -> str | None:
        return landed[0] if landed else None

    out = call_with_retry(fn, policy=RetryPolicy(), sleep=lambda s: None, probe=probe)
    assert out == "comment-1"
    assert writes == [1]


def test_probe_none_means_retry_the_write() -> None:
    writes: list[int] = []
    landed: list[str] = []

    def fn() -> str:
        writes.append(1)
        if len(writes) == 1:
            raise GH_504  # 第一次沒落地
        landed.append("comment-1")
        return "comment-1"

    out = call_with_retry(
        fn, policy=RetryPolicy(), sleep=lambda s: None, probe=lambda: landed[0] if landed else None
    )
    assert out == "comment-1"
    assert writes == [1, 1]
    assert landed == ["comment-1"]  # 只落地一次


def test_probe_is_not_called_on_first_attempt_success() -> None:
    probed: list[int] = []
    out = call_with_retry(
        lambda: "ok", policy=RetryPolicy(), sleep=lambda s: None, probe=lambda: probed.append(1)
    )
    assert out == "ok" and probed == []


def test_probe_that_itself_hits_a_transient_error_is_retried_not_trusted() -> None:
    state = {"probes": 0, "writes": 0}

    def fn() -> str:
        state["writes"] += 1
        raise GH_504

    def probe() -> str | None:
        state["probes"] += 1
        if state["probes"] == 1:
            raise GH_504
        return "found"

    out = call_with_retry(fn, policy=RetryPolicy(max_attempts=5), sleep=lambda s: None, probe=probe)
    assert out == "found"
    assert state["writes"] == 1  # probe 失敗時不能當作「沒落地」而再寫一次
