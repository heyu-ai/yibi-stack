"""phase 轉移表與 per-PR state 持久化的行為測試。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pr_autopilot import state as state_mod
from pr_autopilot.phases import MAX_ROUNDS, ORDER, TRANSITIONS, Phase, can_transition
from pr_autopilot.state import (
    LockedError,
    State,
    StateCorruptError,
    StateStore,
    Status,
    locate_state_file,
)

SPEC_PHASES = [
    "PREFLIGHT",
    "IMPLEMENT",
    "PUSH",
    "CI_REGISTERED",
    "CI_GREEN",
    "REVIEW_ROUND_N",
    "FIXES_PUSHED",
    "CONVERGED",
    "MERGE_APPROVAL",
    "MERGED",
    "RETRO_WRITTEN",
    "FOLLOWUPS_FILED",
    "CLEANED",
]


def _state(**over: object) -> State:
    return State.new(repo="acme/widgets", branch="feat/x", base="main", **over)  # type: ignore[arg-type]


# ------------------------------------------------------------------ phases


def test_phase_enum_is_exactly_the_thirteen_specified_phases() -> None:
    assert [p.value for p in Phase] == SPEC_PHASES
    assert [p.value for p in ORDER] == SPEC_PHASES


def test_max_rounds_is_two() -> None:
    assert MAX_ROUNDS == 2


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        ("PREFLIGHT", "IMPLEMENT"),
        ("PREFLIGHT", "PUSH"),
        ("IMPLEMENT", "PUSH"),
        ("PUSH", "CI_REGISTERED"),
        ("CI_REGISTERED", "CI_GREEN"),
        ("CI_REGISTERED", "FIXES_PUSHED"),
        ("CI_GREEN", "REVIEW_ROUND_N"),
        ("CI_GREEN", "FIXES_PUSHED"),
        ("REVIEW_ROUND_N", "CONVERGED"),
        ("REVIEW_ROUND_N", "FIXES_PUSHED"),
        ("FIXES_PUSHED", "CI_REGISTERED"),
        ("CONVERGED", "MERGE_APPROVAL"),
        ("MERGE_APPROVAL", "MERGED"),
        ("MERGED", "RETRO_WRITTEN"),
        ("RETRO_WRITTEN", "FOLLOWUPS_FILED"),
        ("FOLLOWUPS_FILED", "CLEANED"),
    ],
)
def test_legal_transitions(src: str, dst: str) -> None:
    assert can_transition(Phase(src), Phase(dst))


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        ("PREFLIGHT", "MERGED"),  # 不可跳過 review
        ("PUSH", "CI_GREEN"),  # 不可跳過 CI 註冊
        ("CI_REGISTERED", "REVIEW_ROUND_N"),  # CI_GREEN 不可跳過
        ("CONVERGED", "MERGED"),  # 沒有核准不可 merge
        ("MERGE_APPROVAL", "RETRO_WRITTEN"),
        ("MERGED", "CLEANED"),
        ("CLEANED", "PREFLIGHT"),  # 終點
        ("RETRO_WRITTEN", "MERGED"),  # 不可倒退
    ],
)
def test_illegal_transitions(src: str, dst: str) -> None:
    assert not can_transition(Phase(src), Phase(dst))


def test_cleaned_is_terminal() -> None:
    assert TRANSITIONS[Phase.CLEANED] == frozenset()


PRE_MERGE_PHASES = [
    Phase.PUSH,
    Phase.CI_REGISTERED,
    Phase.CI_GREEN,
    Phase.REVIEW_ROUND_N,
    Phase.FIXES_PUSHED,
    Phase.CONVERGED,
    Phase.MERGE_APPROVAL,
]


@pytest.mark.parametrize("src", PRE_MERGE_PHASES)
def test_externally_merged_pr_may_jump_to_merged_from_any_pre_merge_phase(src: Phase) -> None:
    assert can_transition(src, Phase.MERGED, merged_externally=True)


@pytest.mark.parametrize("src", [p for p in PRE_MERGE_PHASES if p is not Phase.MERGE_APPROVAL])
def test_jump_to_merged_is_illegal_without_the_external_merge_flag(src: Phase) -> None:
    assert not can_transition(src, Phase.MERGED)


def test_external_merge_does_not_open_other_jumps() -> None:
    assert not can_transition(Phase.PUSH, Phase.CLEANED, merged_externally=True)
    assert not can_transition(Phase.MERGED, Phase.PUSH, merged_externally=True)


# ------------------------------------------------------------------- state


def test_new_state_defaults() -> None:
    s = _state()
    assert s.phase is Phase.PREFLIGHT
    assert s.status is Status.RUNNING
    assert s.round == 0
    assert s.approvals == {}
    assert s.effects == {}
    assert s.schema_version == 1


def test_state_json_roundtrip_preserves_everything(tmp_path: Path) -> None:
    s = _state()
    s.head_sha = "abc"
    s.reviewers = {"1": {"codex": {"id": "j", "state": "running"}}}
    s.findings = {"1": {"blocking": ["a"], "deferred": []}}
    s.ci = {"abc": {"observations": [], "run_ids": ["1"]}}
    s.evidence = {"PUSH": [{"remote_sha": "abc"}]}
    store = StateStore(tmp_path / "pr-1.json")
    store.save(s)
    loaded = store.load()
    assert loaded is not None
    assert loaded.to_dict() == s.to_dict()


def test_load_missing_file_returns_none(tmp_path: Path) -> None:
    assert StateStore(tmp_path / "nope.json").load() is None


def test_save_is_atomic_when_replace_crashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StateStore(tmp_path / "pr-1.json")
    first = _state()
    first.head_sha = "old"
    store.save(first)
    before = (tmp_path / "pr-1.json").read_bytes()

    second = _state()
    second.head_sha = "new"

    def boom(src: str, dst: str) -> None:
        raise OSError("disk pulled")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk pulled"):
        store.save(second)
    monkeypatch.undo()

    # 舊檔位元組完全不變，且仍可解析；沒有半截 JSON
    assert (tmp_path / "pr-1.json").read_bytes() == before
    loaded = store.load()
    assert loaded is not None and loaded.head_sha == "old"


def test_save_after_crash_cleans_up_and_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StateStore(tmp_path / "pr-1.json")
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        store.save(_state())
    monkeypatch.undo()
    s = _state()
    s.head_sha = "fresh"
    store.save(s)
    loaded = store.load()
    assert loaded is not None and loaded.head_sha == "fresh"
    leftovers = [
        p.name for p in tmp_path.iterdir() if p.name != "pr-1.json" and p.suffix != ".lock"
    ]
    assert leftovers == []


def test_save_fsyncs_file_before_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(
        os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1]
    )
    StateStore(tmp_path / "pr-1.json").save(_state())
    assert order.index("fsync") < order.index("replace")
    assert order[-1] == "fsync"  # 目錄也要 fsync，rename 才耐久


def test_corrupt_json_is_refused_not_reset(tmp_path: Path) -> None:
    path = tmp_path / "pr-1.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(StateCorruptError):
        StateStore(path).load()
    assert path.read_text(encoding="utf-8") == "{ not json"  # 不得被覆寫


def test_unknown_schema_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "pr-1.json"
    data = _state().to_dict()
    data["schema_version"] = 99
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StateCorruptError, match="schema_version"):
        StateStore(path).load()


def test_unknown_phase_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "pr-1.json"
    data = _state().to_dict()
    data["phase"] = "TELEPORTED"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StateCorruptError):
        StateStore(path).load()


def test_lock_excludes_a_second_holder(tmp_path: Path) -> None:
    a = StateStore(tmp_path / "pr-1.json")
    b = StateStore(tmp_path / "pr-1.json")
    with a.lock(), pytest.raises(LockedError), b.lock():
        pass
    with b.lock():  # 釋放後可取得
        pass


def test_lock_is_released_when_body_raises(tmp_path: Path) -> None:
    a = StateStore(tmp_path / "pr-1.json")
    with pytest.raises(RuntimeError), a.lock():
        raise RuntimeError("boom")
    with a.lock():
        pass


def test_history_is_append_only_via_record() -> None:
    s = _state()
    s.record("transition", detail="PREFLIGHT->PUSH", now=1.0)
    s.record("pause", detail="x", now=2.0)
    assert [h["event"] for h in s.history] == ["transition", "pause"]


def test_state_dir_resolves_under_git_common_dir_not_worktree(tmp_path: Path) -> None:
    root = state_mod.default_state_dir(
        git_common_dir=tmp_path / "main" / ".git", repo="acme/widgets"
    )
    assert root == tmp_path / "main" / ".git" / "pr-autopilot" / "acme__widgets"


def test_locate_state_file_finds_by_pr_or_branch(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "branch-feat-x.json")
    s = _state()
    store.save(s)
    assert locate_state_file(tmp_path, pr=None, branch="feat/x") == tmp_path / "branch-feat-x.json"
    s.pr = 7
    store.save(s)
    assert locate_state_file(tmp_path, pr=7, branch=None) == tmp_path / "branch-feat-x.json"
    assert locate_state_file(tmp_path, pr=8, branch=None) is None
