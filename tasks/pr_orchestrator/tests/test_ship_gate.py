"""PROR-ST-06N: review, resume, and ship through the public orchestrator CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from tasks.pr_orchestrator import config, log
from tasks.pr_orchestrator.cli import cli

_FIRST = "a" * 40
_FIXED = "b" * 40
_EXTRA = "c" * 40
_REPO = "owner/target"
_PR = 42


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config, "_STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(log, "_LOG_BASE", tmp_path / "logs")
    monkeypatch.setenv("GH_REPO", _REPO)
    monkeypatch.delenv("GH_HOST", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    stub = tmp_path / "gh"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "settings = json.loads(Path('github.json').read_text())\n"
        "args = sys.argv[1:]\n"
        "if args[:3] == ['pr', 'view', '42']:\n"
        "    print(json.dumps(dict(number=42, headRefOid=settings['head'],\n"
        "                          headRefName='feature', baseRefName='main')))\n"
        "elif args[:2] == ['api', 'graphql']:\n"
        "    assert all(f in args for f in ('owner=owner', 'name=target', 'pr=42'))\n"
        "    if settings.get('api_error'):\n"
        "        sys.exit('GitHub unavailable')\n"
        "    pr = dict(number=42, state=settings.get('state', 'OPEN'),\n"
        "              headRefOid=settings['head'])\n"
        "    if 'includeCI=true' in args:\n"
        "        rollup = {'state': settings['ci']} if settings.get('ci') else None\n"
        "        commit = dict(oid=settings.get('ci_head', settings['head']),\n"
        "                      statusCheckRollup=rollup)\n"
        "        pr['commits'] = {'nodes': [{'commit': commit}]}\n"
        "    print(json.dumps({'data': {'repository': {'pullRequest': pr}}}))\n"
        "else:\n"
        "    sys.exit('unexpected GitHub operation: ' + ' '.join(args))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    _remote(tmp_path)
    _success(tmp_path, "detect")
    return tmp_path


def _remote(root: Path, head: str = _FIRST, **fields: str | bool | None) -> None:
    (root / "github.json").write_text(
        json.dumps({"head": head, "ci": "SUCCESS"} | fields), encoding="utf-8"
    )


def _call(root: Path, command: str, *args: str) -> Result:
    return CliRunner().invoke(cli, [command, "--pr", str(_PR), "--repo-root", str(root), *args])


def _success(root: Path, command: str, *args: str) -> str:
    result = _call(root, command, *args)
    assert result.exit_code == 0, result.output
    return result.output.strip()


def _advance(root: Path, *steps: str) -> None:
    for step in steps:
        _success(root, "transition", "--to", step)


def _review_to_ship(root: Path, head: str) -> None:
    _advance(root, "REVIEWING")
    _success(root, "transition", "--to", "REVIEW_DONE", "--review-head", head)
    _advance(root, "CI_WAIT", "CI_PASS", "MERGEABLE")


def _state(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_success(root, "status"))
    return data


def test_ship_checks_again_after_announcement_and_blocks_new_head(tmp_path, monkeypatch):
    """PROR-ST-060: review A, approve A, then push B; green B cannot reuse A's review."""
    root = _setup(tmp_path, monkeypatch)
    _review_to_ship(root, _FIRST)
    assert _success(root, "ship-check") == _FIRST
    _remote(root, _FIXED)

    refused = _call(root, "ship-check")

    assert refused.exit_code == 1
    assert refused.stdout == ""
    assert f"head moved after review: {_FIRST}..{_FIXED}" in refused.stderr
    state = _state(root)
    assert state["current_state"] == "BLOCKED"
    assert state["reviewed_head_sha"] == _FIRST
    assert state["blockers"][-1]["reason"] in refused.stderr


def test_findings_rerun_refreshes_detect_head_and_requires_another_review(tmp_path, monkeypatch):
    """PROR-ST-061: rejected A, review fixed B, then push C; never ship old A or unseen C."""
    root = _setup(tmp_path, monkeypatch)
    _advance(root, "REVIEWING", "BLOCKED")
    _remote(root, _FIXED)
    _advance(root, "DETECTED")
    state = _state(root)
    assert state["head_sha"] == _FIXED
    assert state["reviewed_head_sha"] is None
    assert any(t["to_state"] == "BLOCKED" for t in state["transitions"])

    _review_to_ship(root, _FIXED)
    assert _success(root, "ship-check") == _FIXED
    _remote(root, _EXTRA)
    refused = _call(root, "ship-check")
    assert refused.exit_code == 1
    assert f"{_FIXED}..{_EXTRA}" in refused.stderr


@pytest.mark.parametrize("snapshot", [None, _FIXED, _FIRST])
def test_review_completion_cannot_claim_a_new_or_moved_snapshot(tmp_path, monkeypatch, snapshot):
    """PROR-EG-060: missing receipt, restamped receipt, or original receipt after HEAD moves."""
    root = _setup(tmp_path, monkeypatch)
    _advance(root, "REVIEWING")
    _remote(root, _FIXED)
    path = config.state_path(_REPO, _PR)
    before = path.read_bytes()

    args = () if snapshot is None else ("--review-head", snapshot)
    refused = _call(root, "transition", "--to", "REVIEW_DONE", *args)

    assert refused.exit_code == 1
    assert ("遠端 HEAD 已變更" if snapshot == _FIRST else "--review-head") in refused.stderr
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "remote",
    [
        {"ci_head": _FIXED},
        {"ci": "PENDING"},
        {"ci": "FAILURE"},
        {"ci": None},
        {"head": "malformed"},
        {"api_error": True},
        {"state": "CLOSED"},
    ],
)
def test_ship_with_stale_ci_or_unavailable_github_evidence_does_not_pass(
    tmp_path, monkeypatch, remote
):
    """PROR-EG-061: query failures and CI for another commit never produce a ship SHA."""
    root = _setup(tmp_path, monkeypatch)
    _review_to_ship(root, _FIRST)
    _remote(root, **remote)
    path = config.state_path(_REPO, _PR)
    before = path.read_bytes()

    refused = _call(root, "ship-check")

    assert refused.exit_code == 1
    assert refused.stdout == ""
    assert "[FAIL]" in refused.stderr
    assert path.read_bytes() == before


def test_legacy_mergeable_state_cannot_infer_review_from_detect_sha(tmp_path, monkeypatch):
    """PROR-EG-062: a pre-upgrade MERGEABLE checkpoint has no reviewed SHA, even if CI is green."""
    root = _setup(tmp_path, monkeypatch)
    path = config.state_path(_REPO, _PR)
    legacy = json.loads(path.read_text())
    legacy.pop("reviewed_head_sha", None)
    legacy["current_state"] = "MERGEABLE"
    path.write_text(json.dumps(legacy), encoding="utf-8")

    refused = _call(root, "ship-check")

    assert refused.exit_code == 1
    assert "缺少已審 SHA" in refused.stderr
    assert _state(root)["current_state"] == "BLOCKED"
