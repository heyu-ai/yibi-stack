"""來源身分的 CLI／持久化回歸測試；所有設定、DB 與鏡像皆隔離。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from tasks.mycelium import config, db, handover_service, retrospective_service
from tasks.mycelium.account import detect_account, detect_agent_type
from tasks.mycelium.cli import cli
from tasks.mycelium.debug_report_service import list_debug_reports, save_debug_report
from tasks.mycelium.lessons_service import (
    add_lesson,
    park_lesson,
    save_lesson,
    show_lessons_typed,
)


def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"device_id": "test-device", "default_agent": "claude"}), encoding="utf-8"
    )
    monkeypatch.setattr(config, "AGENTS_CONFIG_PATH", path)
    monkeypatch.setattr(db, "HANDOVER_DB_PATH", tmp_path / "records.db")
    for module in (handover_service, retrospective_service):
        monkeypatch.setattr(module, "HANDOVER_DB_PATH", tmp_path / "records.db")
    monkeypatch.setattr(handover_service, "HANDOVER_JSONL_PATH", tmp_path / "handover.jsonl")
    monkeypatch.setattr(retrospective_service, "RETRO_JSONL_PATH", tmp_path / "retro.jsonl")
    monkeypatch.setenv("AGENT_ACCOUNT", "test-account")
    monkeypatch.delenv("AGENT_TYPE", raising=False)


@pytest.mark.parametrize("command", ["retro", "handover"])
@pytest.mark.parametrize(
    ("env_agent", "explicit", "expected"),
    [
        (None, None, "unknown"),
        ("", None, "unknown"),
        ("   ", "   ", "unknown"),
        (" codex ", None, "codex"),
        ("gemini", None, "gemini"),
        ("claude", None, "claude"),
        ("claude", " codex ", "codex"),
        ("codex", "claude", "claude"),
        ("gemini", "unknown", "unknown"),
    ],
)
def test_agent_st_001_cli_roundtrip_does_not_guess_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    env_agent: str | None,
    explicit: str | None,
    expected: str,
) -> None:
    """AGENT-ST-001：CLI 讀回與 JSONL 必須使用同一來源，舊全域設定不冒充 session。"""
    _isolate(tmp_path, monkeypatch)
    if env_agent is not None:
        monkeypatch.setenv("AGENT_TYPE", env_agent)
    args = [command, "write", "--topic", "attribution", "--summary", "test summary"]
    args += ["--project", "test-project", "--workdir", str(tmp_path), "--branch", "test"]
    args += ["--pr-number", "282"] if command == "retro" else ["--session-type", "debug"]
    if explicit is not None:
        args += ["--agent", explicit]
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, [command, "read", "--project", "test-project", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)
    assert len(rows) == 1 and rows[0]["agent_type"] == expected
    mirror = json.loads((tmp_path / f"{command}.jsonl").read_text(encoding="utf-8"))
    assert mirror["id"] == rows[0]["id"] and mirror["agent_type"] == expected
    assert mirror["subscription_account"] == "test-account"


@pytest.mark.parametrize("command", ["retro", "handover"])
def test_agent_st_002_account_adapter_matches_resolved_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """AGENT-ST-002：環境指定 Codex 時，身分與帳號都取自 Codex，不讀 Claude adapter。"""
    from tasks.mycelium import registry
    from tasks.mycelium.adapters import codex

    _isolate(tmp_path, monkeypatch)
    monkeypatch.delenv("AGENT_ACCOUNT")
    monkeypatch.setenv("AGENT_TYPE", "codex")
    auth = tmp_path / "auth.json"
    payload = base64.urlsafe_b64encode(b'{"email":"codex@example.test"}').decode().rstrip("=")
    auth.write_text(json.dumps({"tokens": {"id_token": f"header.{payload}.signature"}}))
    monkeypatch.setattr(codex, "_DEFAULT_PATH", auth)
    monkeypatch.setattr(registry, "_DEFAULT_ACCOUNTS_PATH", tmp_path / "accounts.json")
    args = [command, "write", "--topic", "account", "--summary", "consistent attribution"]
    args += ["--project", "test-project", "--workdir", str(tmp_path), "--branch", "test"]
    args += ["--pr-number", "282"] if command == "retro" else ["--session-type", "debug"]
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, [command, "read", "--project", "test-project", "--json"])
    row = json.loads(result.output)[0]
    assert (row["agent_type"], row["subscription_account"]) == ("codex", "codex@example.test")
    assert detect_account(warn=False) == "codex@example.test"
    accounts = json.loads((tmp_path / "accounts.json").read_text(encoding="utf-8"))
    assert [(row["email"], row["agent_type"]) for row in accounts] == [
        ("codex@example.test", "codex")
    ]


@pytest.mark.parametrize("agent", [None, "codex", "gemini"])
def test_agent_st_003_other_writers_preserve_unknown_or_session_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str | None
) -> None:
    """AGENT-ST-003：lesson、memory 與 debug report 不得繞過共用判定硬寫 Claude。"""
    _isolate(tmp_path, monkeypatch)
    if agent is not None:
        monkeypatch.setenv("AGENT_TYPE", agent)
    data = {
        "project": "test-project",
        "type": "operational",
        "key": "agent-attribution",
        "insight": "Preserve the actual caller identity.",
        "source": "observed",
        "confidence": 4,
    }
    first = add_lesson(data)
    parked = park_lesson({**data, "key": "parked-attribution"})
    saved = save_lesson("Explicit identity prevents attribution errors", project="test-project")
    rows = show_lessons_typed(project="test-project", include_parked=True, include_legacy=False)
    by_id = {row["id"]: row for row in rows}
    expected = agent or "unknown"
    for result in (first, parked, saved):
        assert by_id[result["id"]]["agent_type"] == expected
    assert by_id[saved["id"]]["source_bot"] == agent
    output = tmp_path / "debug.jsonl"
    save_debug_report("identity", "report.md", "wrong agent", "missing caller", output_path=output)
    assert list_debug_reports(output_path=output)[0].agent_type == expected


def test_agent_st_004_existing_identity_is_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGENT-ST-004：新紀錄改為 unknown 不得回填／竄改既有 Claude 紀錄。"""
    _isolate(tmp_path, monkeypatch)
    first = retrospective_service.write_retrospective(
        1, "historical", "verified Claude caller", agent_type="claude"
    )
    retrospective_service.write_retrospective(2, "new", "unidentified caller")
    rows = retrospective_service.read_recent_retrospectives()
    assert next(row for row in rows if row["id"] == first.id)["agent_type"] == "claude"
    assert next(row for row in rows if row["pr_number"] == 2)["agent_type"] == "unknown"


@pytest.mark.parametrize("caller", [None, "", " \t"])
def test_agent_eg_001_empty_identity_never_inherits_machine_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str | None
) -> None:
    """AGENT-EG-001：空 caller／空環境與舊 default_agent 並存時仍回 unknown。"""
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENT_TYPE", "  ")
    assert detect_agent_type(caller=caller, default=" ") == "unknown"
