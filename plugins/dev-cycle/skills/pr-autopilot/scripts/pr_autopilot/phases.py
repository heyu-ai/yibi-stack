"""十三個 phase 與合法轉移表（見 references/state-machine.md §1、§2）。

``REVIEW_ROUND_N`` 的 N 不放在 enum 裡，而是 ``State.round``（1 或 2）。
"""

from __future__ import annotations

from enum import StrEnum

MAX_ROUNDS = 2


class Phase(StrEnum):
    PREFLIGHT = "PREFLIGHT"
    IMPLEMENT = "IMPLEMENT"
    PUSH = "PUSH"
    CI_REGISTERED = "CI_REGISTERED"
    CI_GREEN = "CI_GREEN"
    REVIEW_ROUND_N = "REVIEW_ROUND_N"
    FIXES_PUSHED = "FIXES_PUSHED"
    CONVERGED = "CONVERGED"
    MERGE_APPROVAL = "MERGE_APPROVAL"
    MERGED = "MERGED"
    RETRO_WRITTEN = "RETRO_WRITTEN"
    FOLLOWUPS_FILED = "FOLLOWUPS_FILED"
    CLEANED = "CLEANED"


ORDER: tuple[Phase, ...] = tuple(Phase)

# PREFLIGHT 到 MERGE_APPROVAL：PR 還沒 merge 的階段。
# 這些階段觀察到 live MERGED 時，可以直接跳到 MERGED。
PRE_MERGE: frozenset[Phase] = frozenset(ORDER[: ORDER.index(Phase.MERGED)])

TRANSITIONS: dict[Phase, frozenset[Phase]] = {
    Phase.PREFLIGHT: frozenset({Phase.IMPLEMENT, Phase.PUSH}),
    Phase.IMPLEMENT: frozenset({Phase.PUSH}),
    Phase.PUSH: frozenset({Phase.CI_REGISTERED}),
    Phase.CI_REGISTERED: frozenset({Phase.CI_GREEN, Phase.FIXES_PUSHED}),
    # CI_GREEN -> CONVERGED：第二輪之後的修正沒有第三輪可審，CI 綠後直接進入收斂（需人類複查）
    Phase.CI_GREEN: frozenset({Phase.REVIEW_ROUND_N, Phase.FIXES_PUSHED, Phase.CONVERGED}),
    Phase.REVIEW_ROUND_N: frozenset({Phase.CONVERGED, Phase.FIXES_PUSHED}),
    Phase.FIXES_PUSHED: frozenset({Phase.CI_REGISTERED}),
    Phase.CONVERGED: frozenset({Phase.MERGE_APPROVAL}),
    Phase.MERGE_APPROVAL: frozenset({Phase.MERGED}),
    Phase.MERGED: frozenset({Phase.RETRO_WRITTEN}),
    Phase.RETRO_WRITTEN: frozenset({Phase.FOLLOWUPS_FILED}),
    Phase.FOLLOWUPS_FILED: frozenset({Phase.CLEANED}),
    Phase.CLEANED: frozenset(),
}


def can_transition(src: Phase, dst: Phase, *, merged_externally: bool = False) -> bool:
    """``src -> dst`` 是否合法。

    ``merged_externally``：已 live 觀察到 PR 被 merge（人或別的流程），此時任何 merge 前的
    phase 都可以直接進入 MERGED，但不會因此開出其他捷徑。
    """
    if dst in TRANSITIONS[src]:
        return True
    return merged_externally and dst is Phase.MERGED and src in PRE_MERGE
