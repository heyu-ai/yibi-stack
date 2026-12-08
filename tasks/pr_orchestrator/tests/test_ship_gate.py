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
_MERGE = "d" * 40
_REPO = "owner/target"
_PR = 42


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, host: str = "github.com") -> Path:
    monkeypatch.setattr(config, "_STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(log, "_LOG_BASE", tmp_path / "logs")
    monkeypatch.setenv("GH_REPO", _REPO)
    monkeypatch.delenv("GH_HOST", raising=False)
    if host != "github.com":
        monkeypatch.delenv("GH_REPO")
        monkeypatch.setenv("GH_HOST", "github.com")
    monkeypatch.setenv("TEST_CHECKOUT_HOST", host)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    stub = tmp_path / "gh"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "settings = json.loads(Path('github.json').read_text())\n"
        "args = sys.argv[1:]\n"
        "host = os.environ['TEST_CHECKOUT_HOST']\n"
        "if args[:2] == ['repo', 'view']:\n"
        "    assert args[2] == '--json'\n"
        "    fields = dict(nameWithOwner='owner/target', url=f'https://{host}/owner/target')\n"
        "    data = json.dumps({k: fields[k] for k in args[3].split(',')})\n"
        "    subprocess.run(['jq', '-r', args[5]], input=data, text=True, check=True)\n"
        "elif args[:3] == ['pr', 'view', '42']:\n"
        "    if '--repo' in args:\n"
        "        assert args[args.index('--repo') + 1] == f'{host}/owner/target'\n"
        "    print(json.dumps(dict(number=42, headRefOid=settings['head'],\n"
        "                          headRefName='feature', baseRefName='main')))\n"
        "elif args[:2] == ['api', 'graphql']:\n"
        "    assert all(f in args for f in ('owner=owner', 'name=target', 'pr=42'))\n"
        "    selected = args[args.index('--hostname') + 1] if '--hostname' in args "
        "else os.environ.get('GH_HOST', 'github.com')\n"
        "    if selected != host:\n"
        "        print(json.dumps({'data': {'repository': None}}))\n"
        "        sys.exit(0)\n"
        "    if settings.get('api_error'):\n"
        "        sys.exit('GitHub unavailable')\n"
        "    pr = dict(number=42, state=settings.get('state', 'OPEN'),\n"
        "              headRefOid=settings['head'])\n"
        "    oid = settings.get('merge_commit')\n"
        "    if oid is not None:\n"
        "        pr['mergeCommit'] = {'oid': oid}\n"
        "    if 'includeCI=true' in args:\n"
        "        rollup = {'state': settings['ci']} if settings.get('ci') else None\n"
        "        commit = dict(oid=settings.get('ci_head', settings['head']),\n"
        "                      statusCheckRollup=rollup)\n"
        "        if not settings.get('missing_commits'):\n"
        "            pr['commits'] = {'nodes': [] if settings.get('empty_commits') else "
        "[{'commit': commit}]}\n"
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
        {"empty_commits": True},
        {"missing_commits": True},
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


def test_enterprise_checkout_keeps_host_in_detect_lookup_and_ship(tmp_path, monkeypatch):
    """PROR-ST-062: checkout and gh default host differ, and GH_REPO is unset."""
    root = _setup(tmp_path, monkeypatch, host="github.enterprise.example")
    _review_to_ship(root, _FIRST)
    assert _success(root, "ship-check") == _FIRST
    assert _state(root)["repo_selector"] == "github.enterprise.example/owner/target"


@pytest.mark.parametrize("mode", ["resume", "transition"])
def test_manual_merge_receipt_is_reconciled_without_another_merge(tmp_path, monkeypatch, mode):
    """PROR-ST-063: resume and final transition record the verified manual merge."""
    root = _setup(tmp_path, monkeypatch)
    _review_to_ship(root, _FIRST)
    assert _success(root, "ship-check") == _FIRST
    _remote(root, state="MERGED", merge_commit=_MERGE)

    if mode == "resume":
        assert "當前狀態：MERGED" in _success(root, "resume")
    else:
        _advance(root, "MERGED")

    state = _state(root)
    assert state["current_state"] == "MERGED"
    assert state["artifacts"]["merge_commit"] == _MERGE
    assert sum(t["to_state"] == "MERGED" for t in state["transitions"]) == 1
    assert "RETRO_DONE" in _success(root, "resume")


@pytest.mark.parametrize(
    "approved,head,merge_commit",
    [(False, _FIRST, _MERGE), (True, _FIXED, _MERGE), (True, _FIRST, None)],
)
def test_resume_merged_cannot_record_an_unapproved_or_missing_receipt(
    tmp_path, monkeypatch, approved, head, merge_commit
):
    """PROR-EG-063: status alone must not turn a checkpoint into MERGED."""
    root = _setup(tmp_path, monkeypatch)
    _review_to_ship(root, _FIRST)
    if approved:
        assert _success(root, "ship-check") == _FIRST
    _remote(root, head, state="MERGED", merge_commit=merge_commit)

    for cmd in (("resume",), ("transition", "--to", "MERGED")):
        result = _call(root, *cmd)
        assert result.exit_code == 1 and "無法記錄 MERGED" in result.stderr
    state = _state(root)
    assert state["current_state"] == "MERGEABLE"
    assert state["artifacts"]["merge_commit"] is None


@pytest.mark.parametrize("field", ["empty_commits", "missing_commits"])
def test_known_moved_head_blocks_even_without_ci(tmp_path, monkeypatch, field):
    """PROR-EG-064: loss of unaffiliated CI data cannot hide known HEAD drift."""
    root = _setup(tmp_path, monkeypatch)
    _review_to_ship(root, _FIRST)
    _remote(root, _FIXED, **{field: True})

    result = _call(root, "ship-check")

    assert result.exit_code == 1
    assert not result.stdout
    assert f"head moved after review: {_FIRST}..{_FIXED}" in result.stderr
    assert _state(root)["current_state"] == "BLOCKED"
