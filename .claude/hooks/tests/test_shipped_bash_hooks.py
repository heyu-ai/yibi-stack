"""plugins/harness 出貨的 Bash hook：只擋「失敗時看不出來」的寫法。

直接讀 hooks.json 決定要跑哪些 hook，所以有人把格式檢查重新掛回去時，
放行案例會變紅；拿掉 rg 或零寬字元檢查時，攔截案例會變紅。

Probed. 突變驗證（2026-12-23，隔離副本）：對舊版 hook 跑，10 項變紅；把 rg 與零寬字元
檢查關掉，6 項變紅；未突變時 19 項全綠。
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[3] / "plugins" / "harness"


def _run_all(command: str) -> list[subprocess.CompletedProcess[str]]:
    """依 hooks.json 執行全部 PreToolUse Bash hook。"""
    config = json.loads((_PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(_PLUGIN)}
    return [
        subprocess.run(
            ["bash", "-c", hook["command"]],
            input=payload,
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        for entry in config["hooks"]["PreToolUse"]
        for hook in entry["hooks"]
    ]


@pytest.mark.parametrize(
    "command",
    [
        r"rg 'foo\|bar' src",
        r'rg "foo\|bar" src',
        r"cd src && rg -n 'foo\|bar'",
        "ls src\u200b/app",
        "echo a\u200cb",
        "echo a\u200db",
    ],
)
def test_silent_failures_are_blocked(command: str) -> None:
    results = _run_all(command)
    blocked = [r for r in results if r.returncode == 2]
    assert len(blocked) == 1
    assert blocked[0].stderr.strip() != ""
    assert blocked[0].stdout.strip() == ""


@pytest.mark.parametrize(
    "command",
    [
        "echo 'a \u2014 b \u2013 c'",
        "echo '\u2713 done \U0001f680'",
        'python3 -c "\nimport sys\nprint(sys.version)\n"',
        "osascript <<'EOF'\nreturn 1\nEOF",
        r'grep "foo\|bar" README.md',
        'MAIN=$(dirname "$(git rev-parse --git-dir)")',
        "VAR=$(jq -r '.key' f.json)",
        'echo "$(git rev-parse HEAD)"',
        'echo "sha: $(git rev-parse HEAD)"',
        "rg 'foo|bar' src",
        r"rg -F 'foo\|bar' src",
        r"grep 'foo\|bar' README.md",
    ],
)
def test_working_commands_are_allowed(command: str) -> None:
    results = _run_all(command)
    assert results, "hooks.json 沒有任何 PreToolUse hook"
    assert [(r.returncode, r.stderr) for r in results] == [(0, "")] * len(results)


def test_session_start_injects_short_context() -> None:
    result = subprocess.run(
        ["bash", str(_PLUGIN / "hooks" / "session-start")],
        capture_output=True,
        text=True,
        timeout=10,
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(_PLUGIN)},
    )
    context = json.loads(result.stdout)
    text = context.get("additional_context") or context["hookSpecificOutput"]["additionalContext"]
    assert r"rg 'a\|b'" in text
    assert len(text.encode("utf-8")) < 1024
