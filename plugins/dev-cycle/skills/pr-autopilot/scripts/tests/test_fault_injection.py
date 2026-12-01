"""故障注入：在每個副作用與持久化邊界殺掉 runner，重啟後必須恰好一次地完成。

做法：先完整跑一次並記錄 runner 回報的所有邊界事件（``persist:*``、``effect:*``、
``phase:entered:*``）；再對每個事件各跑一次「在該邊界中斷 → 全新 Runner 接續」，斷言最終
世界與基準完全一致：每種不可逆副作用（push、開 PR、留言、建票、retro、清理）都恰好一次。
"""

from __future__ import annotations

import contextlib
import random
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import BRANCH, FakeWorld, SimulatedCrash, make_config
from harness import CrashAt, CrashOnFirst, Recorder, drive, new_store, run_once
from pr_autopilot.phases import Phase
from pr_autopilot.state import Status

ROUTE_KEYS = ("agent_submit:", "dispatch:")


def _scenario(tmp: Path) -> FakeWorld:
    world = FakeWorld(tmp, commits=0)  # commits=0 讓 IMPLEMENT 也被走到，涵蓋全部 13 個 phase
    world.cleanup_safe = {BRANCH}
    return world


def _fingerprint(world: FakeWorld) -> dict[str, int]:
    out: dict[str, int] = dict(world.summary())
    out.update({k: v for k, v in world.counts.items() if k.startswith(ROUTE_KEYS)})
    return out


def _route(store_path: Path) -> list[str]:
    state = new_store(store_path).load()
    assert state is not None
    return [h["detail"] for h in state.history if h["event"] == "transition"]


def _midmerge_scenario(tmp: Path) -> FakeWorld:
    """review 修復還沒推出去，PR 就被別人 merge：修復要改開新 PR。"""
    world = _scenario(tmp)
    world.on(
        "github.view_pr",
        lambda w: w.external_merge(),
        when=lambda w: w.counts["agent_work:review_fix"] >= 1,
    )
    return world


def _baseline_for(
    factory: Callable[[Path], FakeWorld],
) -> tuple[list[str], dict[str, int], list[str]]:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        world, store, rec = factory(tmp), new_store(tmp), Recorder()
        drive(world, store, make_config(), hooks=rec)
        return rec.events, _fingerprint(world), _route(tmp)


EVENTS, BASELINE, BASELINE_ROUTE = _baseline_for(_scenario)
MM_EVENTS, MM_BASELINE, MM_ROUTE = _baseline_for(_midmerge_scenario)


def test_baseline_is_the_expected_exactly_once_run() -> None:
    assert BASELINE["push"] == 2
    assert BASELINE["pr_create"] == 1
    assert BASELINE["comment"] == 2
    assert BASELINE["issue_create"] == 1
    assert BASELINE["retro_write"] == 1
    assert BASELINE["cleanup_delete"] == 1
    assert BASELINE["merge"] == 0
    assert BASELINE["push_to_base"] == 0


def test_runner_reports_boundaries_for_every_kind_of_crash_point() -> None:
    assert len(EVENTS) >= 100, "邊界事件太少，crash sweep 沒有涵蓋力"
    for needed in ("persist:before", "persist:after"):
        assert needed in EVENTS
    for stage in ("intent", "before", "after"):
        assert any(e.startswith(f"effect:{stage}:push:") for e in EVENTS), stage
        assert any(e.startswith(f"effect:{stage}:comment:") for e in EVENTS), stage
        assert any(e.startswith(f"effect:{stage}:issue:") for e in EVENTS), stage
        assert any(e.startswith(f"effect:{stage}:retro:") for e in EVENTS), stage
        assert any(e.startswith(f"effect:{stage}:pr-create:") for e in EVENTS), stage
        assert any(e.startswith(f"effect:{stage}:cleanup:") for e in EVENTS), stage


@pytest.mark.parametrize("index", range(len(EVENTS)), ids=lambda i: f"{i:03d}-{EVENTS[i]}")
def test_kill_at_every_boundary_then_resume_is_exactly_once(tmp_path: Path, index: int) -> None:
    world, store = _scenario(tmp_path), new_store(tmp_path)
    crash = CrashAt(index)
    trace = drive(world, store, make_config(), hooks=crash)

    assert crash.fired_on == EVENTS[index], "事件序列必須是決定性的"
    assert any(t.startswith("crash:") for t in trace)
    assert _fingerprint(world) == BASELINE
    state = store.load()
    assert state is not None
    assert (state.phase, state.status) == (Phase.CLEANED, Status.DONE)
    assert _route(tmp_path) == BASELINE_ROUTE, "重啟不可重複或遺漏 phase 轉移"


def test_mid_review_merge_baseline_opens_exactly_one_followup_pr() -> None:
    assert MM_BASELINE["followup_branch"] == 1
    assert MM_BASELINE["pr_create"] == 2
    assert MM_BASELINE["push"] == 2
    assert MM_BASELINE["push_to_base"] == 0
    assert any(e.startswith("effect:after:followup-branch:") for e in MM_EVENTS)
    assert any(e.startswith("effect:after:child-state:") for e in MM_EVENTS)


@pytest.mark.parametrize("index", range(len(MM_EVENTS)), ids=lambda i: f"{i:03d}-{MM_EVENTS[i]}")
def test_kill_at_every_boundary_during_mid_review_merge_followup(
    tmp_path: Path, index: int
) -> None:
    world, store = _midmerge_scenario(tmp_path), new_store(tmp_path)
    crash = CrashAt(index)
    drive(world, store, make_config(), hooks=crash)

    assert crash.fired_on == MM_EVENTS[index]
    assert _fingerprint(world) == MM_BASELINE
    assert _route(tmp_path) == MM_ROUTE
    state = store.load()
    assert state is not None and state.followup is not None
    child = store.sibling(state.followup["pr"]).load()
    assert child is not None and child.parent == {"pr": state.pr}


@pytest.mark.parametrize("phase", [p.value for p in Phase])
def test_kill_right_after_entering_each_phase(tmp_path: Path, phase: str) -> None:
    world, store = _scenario(tmp_path), new_store(tmp_path)
    crash = CrashOnFirst(lambda name: name == f"phase:entered:{phase}")
    drive(world, store, make_config(), hooks=crash)
    assert crash.fired_on == f"phase:entered:{phase}", f"基準流程沒有走到 {phase}"
    assert _fingerprint(world) == BASELINE
    assert _route(tmp_path) == BASELINE_ROUTE


def test_every_phase_is_entered_in_the_baseline() -> None:
    assert {f"phase:entered:{p.value}" for p in Phase} <= set(EVENTS)


def test_kill_twice_in_a_row_still_exactly_once() -> None:
    """連續被殺兩次：第二次發生在『剛從上一次崩潰恢復』的 runner 上。"""
    rng = random.Random(20261129)
    pairs = [(rng.randrange(len(EVENTS)), rng.randrange(60)) for _ in range(40)]
    failures: list[str] = []
    for i, (first, second) in enumerate(pairs):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            world, store = _scenario(tmp), new_store(tmp)
            drive(world, store, make_config(), hooks=[CrashAt(first), CrashAt(second)])
            if _fingerprint(world) != BASELINE or _route(tmp) != BASELINE_ROUTE:
                failures.append(f"pair#{i} first={first} second={second}")
    assert not failures, failures


def test_a_crash_never_leaves_a_corrupt_state_file() -> None:
    for index in range(0, len(EVENTS), 7):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            world, store = _scenario(tmp), new_store(tmp)
            with contextlib.suppress(SimulatedCrash):
                run_once(world, store, make_config(), hooks=CrashAt(index))
            loaded = store.load()  # 不得丟 StateCorruptError
            assert loaded is None or loaded.schema_version == 1


def test_completed_run_has_no_dangling_intent(tmp_path: Path) -> None:
    world, store = _scenario(tmp_path), new_store(tmp_path)
    drive(world, store, make_config())
    state = store.load()
    assert state is not None
    assert state.effects, "完成的流程應該有已記錄的 effect"
    dangling = [k for k, v in state.effects.items() if v["status"] != "done"]
    assert dangling == []
