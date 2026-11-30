"""PAUTO-FI-NNN：fault injection——在每個 phase、副作用與 persist 前後殺掉 runner 再 resume。

驗收標準：不論在哪裡被殺，resume 後的最終狀態與副作用次數都必須等於「從未被殺」的基準線
（沒有重複 push／留言／issue／retro／cleanup，也沒有漏掉）。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tasks.pr_autopilot.models import Phase, Status
from tasks.pr_autopilot.tests.fakes import FakeGateway
from tasks.pr_autopilot.tests.helpers import ALL_PHASES, World, drive, step_until


def setup_happy(gw: FakeGateway) -> None:
    del gw


def setup_ci_fail(gw: FakeGateway) -> None:
    gw.bucket["h1"] = "fail"
    gw.register_after["h1"] = 1


def setup_mid_review_merge(gw: FakeGateway) -> None:
    gw.latency = 1


def arm_gw(attr: str, k: int) -> Callable[[World], None]:
    def arm(w: World) -> None:
        setattr(w.gw, attr, k)

    return arm


def arm_store(attr: str, k: int | str) -> Callable[[World], None]:
    def arm(w: World) -> None:
        setattr(w.store, attr, k)

    return arm


SCENARIOS: dict[str, Callable[[FakeGateway], None]] = {
    "happy": setup_happy,
    "ci_fail": setup_ci_fail,
}


def run_scenario(root: Path, name: str, arm: Callable[[World], None] | None = None) -> World:
    gw = FakeGateway()
    SCENARIOS[name](gw)
    w = World(root, gw)
    if arm:
        arm(w)
    res = drive(w)
    assert res.status == Status.DONE, f"{name}: {res}"
    return w


def run_mid_review_merge(root: Path, arm: Callable[[World], None] | None = None) -> World:
    w = World(root, FakeGateway())
    if arm:
        arm(w)
    step_until(
        w,
        lambda s: s.phase == Phase.REVIEW_ROUND and s.round == 1 and bool(s.reviewers),
    )
    w.gw.merge()
    res = drive(w)
    assert res.status == Status.DONE
    return w


def assert_crash_fired(w: World, label: str) -> None:
    """崩潰設定被觸發後會被清掉；仍有殘留代表那個 kill point 根本沒被走到（掃描失效）。"""
    left = (
        w.gw.crash_before_effect,
        w.gw.crash_after_effect,
        w.store.crash_before_save,
        w.store.crash_after_save,
        w.store.crash_after_phase,
    )
    assert all(v is None for v in left), f"{label} 沒有真的崩潰：{left}"


def fingerprint(w: World) -> dict[str, object]:
    st = w.state()
    return {
        "effects": w.gw.effect_calls(),
        "pushes": list(w.gw.pushes),
        "phase": st.phase,
        "status": st.status,
        "round": st.round,
        "followup": st.followup.pr if st.followup else None,
        "issues": sorted(st.created_issues),
    }


@pytest.mark.parametrize("scenario", ["happy", "ci_fail"])
class TestKillSweep:
    def test_pauto_fi_001_kill_at_every_effect_and_save(
        self, tmp_path: Path, scenario: str
    ) -> None:
        """PAUTO-FI-001: 在每個副作用前／後、每次 persist 前／後被殺，resume 後皆等於基準線"""
        base = run_scenario(tmp_path / "base", scenario)
        want = fingerprint(base)
        n_effects = base.gw.effect_count
        n_saves = base.store.saves
        assert n_effects >= 8 and n_saves >= 30  # 掃描範圍夠大才有意義

        arms: list[tuple[str, int, Callable[[World], None]]] = []
        for k in range(1, n_effects + 1):
            arms.append(("effect-before", k, arm_gw("crash_before_effect", k)))
            arms.append(("effect-after", k, arm_gw("crash_after_effect", k)))
        for k in range(1, n_saves + 1):
            arms.append(("save-before", k, arm_store("crash_before_save", k)))
            arms.append(("save-after", k, arm_store("crash_after_save", k)))

        for kind, k, arm in arms:
            w = run_scenario(tmp_path / f"{kind}-{k}", scenario, arm)
            assert_crash_fired(w, f"{scenario} {kind} #{k}")
            assert fingerprint(w) == want, f"{scenario} 在 {kind} #{k} 被殺後結果不同"


class TestKillAfterEachPhase:
    @pytest.mark.parametrize("phase", ALL_PHASES, ids=lambda p: p.value)
    def test_pauto_fi_002_kill_right_after_phase_persisted(
        self, tmp_path: Path, phase: Phase
    ) -> None:
        """PAUTO-FI-002: 每個 phase 剛 persist 完就被殺（13 個各一次），resume 後等於基準線"""
        want = fingerprint(run_scenario(tmp_path / "base", "happy"))
        w = run_scenario(tmp_path / "killed", "happy", arm_store("crash_after_phase", phase.value))
        assert_crash_fired(w, f"phase {phase.value}")
        assert fingerprint(w) == want


class TestKillDuringMidReviewMerge:
    def test_pauto_fi_003_followup_created_exactly_once_under_kills(self, tmp_path: Path) -> None:
        """PAUTO-FI-003: 審查途中 merge 下，於每個副作用／persist 被殺，follow-up PR 仍只建一次"""
        base = run_mid_review_merge(tmp_path / "base")
        want = fingerprint(base)
        assert want["effects"]["followup"] == 1  # type: ignore[index]
        for k in range(1, base.gw.effect_count + 1):
            for kind in ("crash_before_effect", "crash_after_effect"):
                w = run_mid_review_merge(tmp_path / f"{kind}-{k}", arm_gw(kind, k))
                assert_crash_fired(w, f"{kind} #{k}")
                assert fingerprint(w) == want, f"{kind} #{k}"
        for k in range(1, base.store.saves + 1):
            for kind in ("crash_before_save", "crash_after_save"):
                w = run_mid_review_merge(tmp_path / f"{kind}-{k}", arm_store(kind, k))
                assert_crash_fired(w, f"{kind} #{k}")
                assert fingerprint(w) == want, f"{kind} #{k}"
