"""人類核准：綁 kind、head SHA 與 payload，head 變動即失效，且 agent 不得自簽。"""

from __future__ import annotations

import pytest
from pr_autopilot import approvals
from pr_autopilot.state import State


def fresh(head: str = "h1") -> State:
    s = State.new(repo="acme/widgets", branch="feat/x", base="main")
    s.head_sha = head
    return s


def test_kinds_are_the_specified_set() -> None:
    assert set(approvals.KINDS) == {
        "review_contract",
        "human_review",
        "merge",
        "terraform_apply",
        "db_migration",
        "destructive_cleanup",
    }


def test_nothing_is_approved_by_default() -> None:
    s = fresh()
    for kind in approvals.KINDS:
        assert not approvals.is_granted(s, kind)


def test_grant_records_the_humans_words_verbatim() -> None:
    s = approvals.grant(fresh(), "merge", statement="看過了，修正正確", now=5.0)
    rec = s.approvals["merge"]
    assert rec["statement"] == "看過了，修正正確"
    assert rec["head_sha"] == "h1"
    assert rec["granted_at"] == 5.0
    assert approvals.is_granted(s, "merge")


@pytest.mark.parametrize("statement", ["", "   ", "\n"])
def test_grant_requires_a_statement(statement: str) -> None:
    with pytest.raises(ValueError, match="statement"):
        approvals.grant(fresh(), "merge", statement=statement, now=0.0)


def test_grant_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        approvals.grant(fresh(), "teleport", statement="ok", now=0.0)


def test_grant_does_not_mutate_the_input_state() -> None:
    s = fresh()
    approvals.grant(s, "merge", statement="ok", now=0.0)
    assert s.approvals == {}


@pytest.mark.parametrize(
    "kind", ["merge", "human_review", "terraform_apply", "db_migration", "destructive_cleanup"]
)
def test_head_bound_approvals_expire_when_head_changes(kind: str) -> None:
    s = approvals.grant(fresh("h1"), kind, statement="ok", now=0.0)
    assert approvals.is_granted(s, kind)
    s.head_sha = "h2"
    assert not approvals.is_granted(s, kind)


def test_review_contract_survives_head_changes_but_not_body_changes() -> None:
    payload = {"body_sha256": "aaa"}
    s = approvals.grant(fresh("h1"), "review_contract", statement="ok", payload=payload, now=0.0)
    s.head_sha = "h2"  # 修復 push 不改 contract
    assert approvals.is_granted(s, "review_contract", payload=payload)
    assert not approvals.is_granted(s, "review_contract", payload={"body_sha256": "bbb"})


def test_payload_is_bound_by_digest() -> None:
    s = approvals.grant(
        fresh(), "destructive_cleanup", statement="ok", payload={"branches": ["feat/x"]}, now=0.0
    )
    assert approvals.is_granted(s, "destructive_cleanup", payload={"branches": ["feat/x"]})
    assert not approvals.is_granted(
        s, "destructive_cleanup", payload={"branches": ["feat/x", "other"]}
    )


def test_payload_digest_is_order_insensitive_for_keys() -> None:
    assert approvals.digest({"a": 1, "b": 2}) == approvals.digest({"b": 2, "a": 1})


def test_approval_for_one_kind_does_not_grant_another() -> None:
    s = approvals.grant(fresh(), "merge", statement="ok", now=0.0)
    assert not approvals.is_granted(s, "destructive_cleanup")
    assert not approvals.is_granted(s, "terraform_apply")


def test_extras_are_recorded_for_merge_version_bump() -> None:
    s = approvals.grant(fresh(), "merge", statement="ok", extras={"version_bump": "minor"}, now=0.0)
    assert s.approvals["merge"]["extras"] == {"version_bump": "minor"}


def test_merge_requires_a_version_bump_decision() -> None:
    s = approvals.grant(fresh(), "merge", statement="ok", now=0.0)
    assert not approvals.is_granted(s, "merge", require_extras=("version_bump",))
    s = approvals.grant(fresh(), "merge", statement="ok", extras={"version_bump": "none"}, now=0.0)
    assert approvals.is_granted(s, "merge", require_extras=("version_bump",))


def test_runner_module_cannot_grant() -> None:
    """核准只能由 CLI／人類呼叫：runner 與 ports 不得 import grant。"""
    import inspect

    import pr_autopilot.runner as runner_mod

    assert not hasattr(runner_mod, "grant")
    assert "approvals.grant" not in inspect.getsource(runner_mod)
