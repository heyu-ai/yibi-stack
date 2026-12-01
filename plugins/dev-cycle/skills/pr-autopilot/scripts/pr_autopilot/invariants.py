"""invariant 純函式：autopilot 的安全邊界，不做任何 I/O，也不依賴 runner。

每條 invariant 都對應 references/state-machine.md §4，並有獨立的單元測試。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .ports import PRView

# ------------------------------------------- 1. reviewer 未收齊不得彙整

_TERMINAL_FAILURES = ("failed", "unavailable")


def outstanding_reviewers(
    jobs: Mapping[str, Mapping[str, object]], expected: Sequence[str]
) -> list[str]:
    """回傳「還沒有終態結果」的聲部。

    終態只有三種：成功且結果存在、明確失敗、明確不可用且留有原因。
    ``success`` 但結果檔缺失、``running``、從未派出，全都算 outstanding。
    """
    if not expected:
        raise ValueError("expected voices 不可為空")
    out: list[str] = []
    for voice in expected:
        job = jobs.get(voice)
        if job is None:
            out.append(voice)
            continue
        state = job.get("state")
        if state == "success" and job.get("result_present") is True:
            continue
        if state == "failed":
            continue
        if state == "unavailable" and str(job.get("reason", "")).strip():
            continue
        out.append(voice)
    return out


def can_summarize(jobs: Mapping[str, Mapping[str, object]], expected: Sequence[str]) -> bool:
    return not outstanding_reviewers(jobs, expected)


# ------------------------------------------ 2. CI 註冊後才可能失敗；且要穩定才算綠


@dataclass(frozen=True)
class CIObservation:
    at: float
    checks: tuple[tuple[str, str], ...]  # (name, bucket)


@dataclass(frozen=True)
class CIVerdict:
    kind: str  # not_registered|never_registered|pending|settling|green|failed|timeout
    detail: str = ""
    names: tuple[str, ...] = ()


_FAIL_BUCKETS = frozenset({"fail", "cancel"})
_PASS_BUCKETS = frozenset({"pass", "skipping"})


def ci_verdict(
    observations: Sequence[CIObservation],
    *,
    now: float,
    started_at: float,
    settle_s: float,
    stable_polls: int,
    register_deadline_s: float,
    timeout_s: float,
    required: Sequence[str] = (),
    ignored: Sequence[str] = (),
) -> CIVerdict:
    """依「同一個 head SHA」的觀察序列判斷 CI 結論。

    - 從未觀察到任何 check：``not_registered``（逾時則 ``never_registered``），**絕不是 failed**。
    - 有 check 之後：任一 fail／cancel 才是 ``failed``。
    - 全部通過還不夠：check 名稱集合必須連續 ``stable_polls`` 次不變，且穩定期間 ≥ ``settle_s``
      （防止「第一個 check 已綠、第二個 workflow 才晚到註冊」被誤判為綠）。
    """
    if ignored:
        # 忽略的 check 完全不參與判定：只剩它們時等同尚未註冊，不會因此變綠
        observations = [
            CIObservation(at=o.at, checks=tuple(c for c in o.checks if c[0] not in ignored))
            for o in observations
        ]
        required = [name for name in required if name not in ignored]
    registered = [o for o in observations if o.checks]
    if not registered:
        if now - started_at > register_deadline_s:
            return CIVerdict(
                "never_registered", f"超過 {register_deadline_s:.0f}s 仍沒有任何 check"
            )
        return CIVerdict("not_registered", "尚無 check 註冊")

    latest = observations[-1]
    if not latest.checks:
        return CIVerdict("settling", "最新一次觀察沒有 check（可能正在重跑）")
    failing = tuple(sorted(n for n, b in latest.checks if b in _FAIL_BUCKETS))
    if failing:
        return CIVerdict("failed", f"失敗：{', '.join(failing)}", failing)

    names = tuple(sorted(n for n, _ in latest.checks))
    timed_out = now - started_at > timeout_s
    if any(b not in _PASS_BUCKETS for _, b in latest.checks):
        if timed_out:
            return CIVerdict("timeout", f"超過 {timeout_s:.0f}s 仍有未完成的 check", names)
        return CIVerdict("pending", "仍有 check 執行中", names)

    run = _trailing_run_with_same_names(observations)
    missing = sorted(set(required) - set(names))
    if missing:
        detail = f"缺少必要 check：{', '.join(missing)}"
    elif len(run) < stable_polls:
        detail = f"名稱集合僅穩定 {len(run)}/{stable_polls} 次"
    elif latest.at - run[0].at < settle_s:
        detail = f"穩定 {latest.at - run[0].at:.0f}s，需 {settle_s:.0f}s"
    else:
        return CIVerdict("green", "", names)
    if timed_out:
        return CIVerdict("timeout", detail, names)
    return CIVerdict("settling", detail, names)


def _trailing_run_with_same_names(observations: Sequence[CIObservation]) -> list[CIObservation]:
    latest_names = frozenset(n for n, _ in observations[-1].checks)
    run: list[CIObservation] = []
    for obs in reversed(observations):
        if frozenset(n for n, _ in obs.checks) != latest_names:
            break
        run.append(obs)
    run.reverse()
    return run


# --------------------------------------------- 3. 每次 push／merge 前 re-fetch 並比對


class PushRefused(Exception):  # noqa: N818
    """push 前檢查不通過；不推、保留本地修復。"""


class PRNotOpenError(PushRefused):
    def __init__(self, state: str) -> None:
        super().__init__(f"PR 已是 {state}，不得再推送")
        self.state = state


class StalePushError(PushRefused):
    def __init__(self, expected: str, actual: str) -> None:
        super().__init__(f"PR head 已移動：預期 {expected}，實際 {actual}")
        self.expected = expected
        self.actual = actual


class NotFastForwardError(PushRefused):
    def __init__(self, expected: str, local: str) -> None:
        super().__init__(f"本地 {local} 不是 PR head {expected} 的 fast-forward")
        self.expected = expected
        self.local = local


def check_push_allowed(
    *,
    expected_head: str,
    live: PRView,
    local_head: str,
    is_ancestor: Callable[[str, str], bool],
) -> None:
    """對應 preflight-pr-push.sh：先看狀態（MERGED 的 head 一定「變了」），再看 head，再看 ff。"""
    if live.state != "OPEN":
        raise PRNotOpenError(live.state)
    if live.head_sha != expected_head:
        raise StalePushError(expected_head, live.head_sha)
    if not is_ancestor(expected_head, local_head):
        raise NotFastForwardError(expected_head, local_head)


# -------------------------------------- 4. 取得已核實的 merge SHA 前不得建票


def require_merge_sha(sha: str | None) -> str:
    if sha is None or not sha.strip():
        raise ValueError("尚未取得已核實的 merge commit SHA，不得建立 follow-up issue")
    return sha
