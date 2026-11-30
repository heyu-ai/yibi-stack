"""人類在 runner 之外做的明確決定：接受新的遠端 head、略過缺席的 reviewer、circuit breaker 裁決。

每個函式回傳新的 State（不修改輸入），並要求人類原話或原因；呼叫端（CLI）負責持鎖與存檔。
"""

from __future__ import annotations

from .phases import Phase
from .state import State, Status

CIRCUIT_BREAKER_CHOICES = ("false_positive", "continue_fixing", "redesign")

# 驗證綁在 head 上的 phase：head 被人類重新綁定後，這些驗證都要在新 head 上重來
_REVERIFY_PHASES = frozenset(
    {
        Phase.CI_REGISTERED,
        Phase.CI_GREEN,
        Phase.REVIEW_ROUND_N,
        Phase.CONVERGED,
        Phase.MERGE_APPROVAL,
        # 等人類手動 merge 時 head 變動：PR 仍 OPEN（已 merge 不會是 stale_head），只重綁 head 的話
        # 下一步直接請求 merge 核准，跳過 CI、human_review 與 infra gate
        Phase.MERGED,
    }
)


def _require(text: str, what: str) -> str:
    if not text.strip():
        raise ValueError(f"{what} 不可為空（statement／reason 必須是人類原話）")
    return text


def accept_remote_head(state: State, *, live_head: str, statement: str, now: float) -> State:
    """人類確認：遠端的新 head 是可接受的，之後以它為基準。

    不會自動採信新 head：呼叫端必須提供人類原話。``reviewed_head`` 一律清空。
    ``_REVERIFY_PHASES``（CI、review、CONVERGED、MERGE_APPROVAL、MERGED）退回 CI_REGISTERED 在
    新 head 上重驗：本輪還沒彙整完（或下一輪尚未開始）時，之後會重派 reviewer 審新 head；本輪
    已彙整且不開新輪時跳過 review，改要求 human_review。
    其他 phase（含 PUSH、FIXES_PUSHED）不退回。
    """
    _require(statement, "statement")
    if (state.pause or {}).get("reason") != "stale_head":  # 呼叫端在鎖內呼叫：這裡是最後一道
        raise ValueError("目前不是 stale_head 狀態，不需要 accept-head")
    new = state.clone()
    old = new.head_sha
    if new.phase in _REVERIFY_PHASES:
        if new.phase is Phase.REVIEW_ROUND_N:
            rk = str(new.round)
            new.reviewers.pop(rk, None)
            new.findings.pop(rk, None)
            new.round -= 1
            new.pending_round_bump = new.round >= 1
        new.phase = Phase.CI_REGISTERED
    # 本輪已彙整過、又不會開新輪：reviewer job 與彙整都以輪次為 key，重進 review 只會沿用舊結果
    # 並把新 head 標成已審。改為跳過 review，讓 CONVERGED 要求 human_review。
    if (
        new.phase in (Phase.CI_REGISTERED, Phase.CI_GREEN)
        and not new.pending_round_bump
        and str(new.round) in new.findings
    ):
        new.skip_review = True
    new.head_sha = live_head
    new.reviewed_head = None
    new.pause = None
    new.status = Status.RUNNING
    new.evidence.setdefault(new.phase.value, []).append(
        {"event": "accept_remote_head", "from": old, "to": live_head, "statement": statement}
    )
    new.record("accept_head", detail=f"{old}->{live_head}: {statement}", now=now)
    return new


def mark_unavailable(state: State, *, voice: str, round: int, reason: str, now: float) -> State:
    """人類明確宣告某個 reviewer 聲部不可用；原因會被揭露在 review summary 中。"""
    _require(reason, "reason")
    pause = state.pause or {}
    if pause.get("reason") != "reviewer_outstanding":
        raise ValueError("目前不是 reviewer_outstanding 狀態，沒有在等任何聲部")
    request = pause.get("request") or {}
    waiting = list(request.get("voices") or [])
    if round != request.get("round") or voice not in waiting:
        raise ValueError(
            f"runner 在等的是第 {request.get('round')} 輪的 {', '.join(waiting)}，"
            f"不是第 {round} 輪的 {voice}"
        )
    new = state.clone()
    jobs = new.reviewers.setdefault(str(round), {})
    job = jobs.get(voice, {})
    jobs[voice] = {
        **job,
        "state": "unavailable",
        "result_present": False,
        "reason": reason,
        "decided_by": "human",
    }
    remaining = [name for name in waiting if name != voice]
    if remaining:  # 還有別的聲部沒回報：保留暫停，讓人類接著宣告下一個
        new.pause = {**pause, "request": {**request, "voices": remaining}}
    else:
        new.pause = None
        new.status = Status.RUNNING
    new.record("mark_unavailable", detail=f"{voice} round {round}: {reason}", now=now)
    return new


def rule_circuit_breaker(state: State, *, choice: str, statement: str, now: float) -> State:
    """第二輪結束仍有 blocking findings：由人類裁決（沿用 pr-cycle-deep 的三選項）。"""
    if choice not in CIRCUIT_BREAKER_CHOICES:
        raise ValueError(f"choice 必須是 {', '.join(CIRCUIT_BREAKER_CHOICES)} 之一")
    _require(statement, "statement")
    pause = state.pause or {}
    if pause.get("reason") != "circuit_breaker":
        raise ValueError("目前不是 circuit_breaker 狀態，沒有需要裁決的 findings")
    request = pause.get("request") or {}
    new = state.clone()
    # 裁決綁定人類此刻看到的 head 與 findings（runner 套用前會比對）
    new.rulings[str(new.round)] = {
        "choice": choice,
        "statement": statement,
        "at": now,
        "head_sha": request.get("head_sha"),
        "findings": list(request.get("findings") or []),
    }
    new.pause = None
    new.status = Status.ABANDONED if choice == "redesign" else Status.RUNNING
    new.record("circuit_breaker_ruling", detail=f"{choice}: {statement}", now=now)
    return new
