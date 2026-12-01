"""I13：以 CI check 實作的 review 阻擋（`Review Gate`）不是 CI 失敗。

它在 review label 貼著的期間本來就是紅的；擋 merge 是 branch protection 的工作。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeWorld, make_config
from harness import drive, new_store
from pr_autopilot.phases import Phase
from pr_autopilot.state import Status


def _drive_to_merge_request(tmp_path: Path, row: list[tuple[str, str]]):  # type: ignore[no-untyped-def]
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.review_plan = {1: {"blocking": [], "deferred": []}}
    world.ci_default = [row]
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: (
            r.status is Status.BLOCKED
            or (r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN)
        ),
    )
    state = store.load()
    assert state is not None
    return world, state


@pytest.mark.parametrize("bucket", ["fail", "cancel", "pending"])
def test_the_review_gate_check_does_not_hold_back_ci(tmp_path: Path, bucket: str) -> None:
    world, state = _drive_to_merge_request(tmp_path, [("check", "pass"), ("Review Gate", bucket)])
    assert state.phase is Phase.MERGE_APPROVAL, state.pause
    assert world.counts["agent_submit:ci_fix"] == 0


@pytest.mark.parametrize("name", ["check", "Review Gate extra", "review gate"])
def test_only_the_exact_gate_name_is_ignored(tmp_path: Path, name: str) -> None:
    world, state = _drive_to_merge_request(tmp_path, [("lint", "pass"), (name, "fail")])
    assert state.phase is not Phase.MERGE_APPROVAL
    assert world.counts["agent_submit:ci_fix"] >= 1


def test_a_pr_with_only_the_gate_check_never_counts_as_green(tmp_path: Path) -> None:
    """其他 workflow 還沒註冊時，不能因為忽略了 gate 就當成全綠。"""
    world, state = _drive_to_merge_request(tmp_path, [("Review Gate", "pass")])
    assert state.status is Status.BLOCKED
    assert state.pause is not None and state.pause["reason"] == "ci_never_registered"
    assert world.counts["agent_submit:ci_fix"] == 0
