"""plugins/harness 出貨的 Bash hook：只處理「失敗時看不出來」的寫法。

直接讀 hooks.json 決定要跑哪些 hook，所以有人把格式檢查重新掛回去時，
放行案例會變紅；拿掉 rg 或零寬字元檢查時，攔截案例會變紅。

Probed. 突變驗證（2026-12-23，隔離副本）：對舊版 hook 跑，10 項變紅；把 rg 與零寬字元
檢查關掉，6 項變紅；未突變時 19 項全綠。
set -e 提醒（2026-12-24，隔離副本）：對修正前的 hook 跑，10 項變紅；54 個突變（heredoc 標記、
引號、註解、`$(`、反斜線換行與 set 的比對、提醒文字的各項事實、錯誤輸入的處理、matcher、
改成擋下等）各至少 1 項變紅；未突變時 91 項全綠。
後來補一個命中案例、整段文字與 matcher 的斷言，抓到另外 6 個突變；未突變時 92 項全綠。
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[3] / "plugins" / "harness"


def _run_all(command: str) -> list[subprocess.CompletedProcess[str]]:
    """依 hooks.json 執行全部 PreToolUse hook，matcher 必須都是 Bash。"""
    config = json.loads((_PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))
    assert {e.get("matcher") for e in config["hooks"]["PreToolUse"]} == {"Bash"}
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
    assert [(r.returncode, r.stdout, r.stderr) for r in results] == [(0, "", "")] * len(results)


@pytest.mark.parametrize(
    "command",
    [
        "set -e; make lint; make test",
        "set -euo pipefail\nmake lint\nmake test",
        "set -o errexit; make lint; make test",
        "set -u -o pipefail -e; make lint; make test",
        "cd src && set -ex && ls; pwd",
        "( set -e; make lint; make test )",
        "if true; then set -e; make lint; fi; make test",
        "# don't stop\nset -e\nmake lint\n# it's fine\nmake test",
        "cat > a.txt <<'EOF'\nit's\nEOF\nset -e\nmake lint\nmake test",
        # set 前面的分隔符號與關鍵字
        "cd src; set -e; make lint; make test",
        "test -d src || set -e; make lint; make test",
        "{ set -e; make lint; make test; }",
        "for d in a b; do set -e; make lint; make test; done",
        "if false; then ls; else set -e; make lint; make test; fi",
        "set -xe; make lint; make test",
        # 換行前有反斜線：指令會接續，註解不會
        "cd src && \\\nset -e\nmake lint\nmake test",
        "ls # note \\\nset -e\nmake lint\nmake test",
        # heredoc 標記那一行仍是指令；`<<` 不一定是 heredoc
        "cat > a.txt <<'EOF' && set -e\nhi\nEOF\nmake lint\nmake test",
        "echo $((1<<n))\nset -e\nmake lint\nmake test",
        "cat <<<word\nset -e\nmake lint\nmake test",
        # 兩個同名 heredoc 之間；最後一個 <<EOF 後面沒有結束標記
        "cat > a <<'EOF'\na\nEOF\nset -e\ncat > b <<'EOF'\nb\nEOF\ngrep '<<EOF' a b\nmake",
        # $(...) 裡前面還有其他指令
        "OUT=$(cd src; set -e; make lint; make test)",
    ],
)
def test_ineffective_set_e_gets_a_reminder(command: str) -> None:
    """只提醒、不擋：exit 0，且不帶 permissionDecision（帶 allow 會跳過權限提示）。"""
    results = _run_all(command)
    assert [(r.returncode, r.stderr) for r in results] == [(0, "")] * len(results)
    outputs = [json.loads(r.stdout) for r in results if r.stdout]
    assert len(outputs) == 1
    hook_output = outputs[0]["hookSpecificOutput"]
    assert set(hook_output) == {"hookEventName", "additionalContext"}
    assert hook_output["hookEventName"] == "PreToolUse"
    assert "`set -e` has no effect" in hook_output["additionalContext"]


@pytest.mark.parametrize(
    "fact",
    [
        "where zsh and bash 5 ignore errexit",
        "Steps after a failed one still run",
        "the exit code is only the last step's",
        "join steps with `&&`",
        "add `|| exit 1`",
        "put `set -e` inside `bash -c '...'`",
        "a script file run with `bash`, not `source`",
        "`-u` and `pipefail` do work",
    ],
)
def test_reminder_states_each_fact(fact: str) -> None:
    (output,) = [r.stdout for r in _run_all("set -e; make lint; make test") if r.stdout]
    text = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert fact in text
    # 片段都在，整段意思仍可能相反；改寫提醒後要重讀全文，再更新這個值
    assert hashlib.sha256(text.encode()).hexdigest()[:16] == "1a9fd19a99023300"


@pytest.mark.parametrize(
    "stdin",
    [
        "",
        "not json",
        "null",
        "[]",
        "{}",
        '{"tool_input": null}',
        '{"tool_input": "set -e"}',
        '{"tool_input": {}}',
        '{"tool_input": {"command": null}}',
        '{"tool_input": {"command": 1}}',
        '{"tool_input": {"command": ["set -e"]}}',
    ],
)
def test_set_e_hint_ignores_malformed_input(stdin: str) -> None:
    result = subprocess.run(
        [sys.executable, str(_PLUGIN / "hooks" / "bash-set-e-hint.py")],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize(
    "command",
    [
        # 另起 shell 或寫進 script 檔：set -e 在那裡有效
        "bash -c '\nset -e\nmake lint\nmake test\n'",
        'docker exec app bash -c "set -e; make lint; make test"',
        "bash <<'EOF'\nset -e\nmake lint\nEOF",
        "cat > run.sh <<'EOF'\n#!/bin/bash\nset -euo pipefail\necho \"it's\"\nEOF\nbash run.sh",
        "cat > run.sh <<-EOF\n\tset -e\n\tEOF\nbash run.sh",
        'bash -c "echo \\"hi\\"; set -e; make lint; make test"',
        # heredoc 標記的各種寫法
        "cat > run.sh << 'EOF'\nset -e\nmake lint\nEOF\nbash run.sh",
        'cat > run.sh <<"EOF"\nset -e\nmake lint\nEOF\nbash run.sh',
        "cat > run.sh <<\\EOF\nset -e\nmake lint\nEOF\nbash run.sh",
        "cat > run.sh <<'END-SCRIPT'\n#!/bin/bash\nset -e\nmake lint\nEND-SCRIPT\nbash run.sh",
        "cat > run.sh <<'END OF SCRIPT'\nset -e\nmake lint\nEND OF SCRIPT\nbash run.sh",
        'cat > run.sh <<"END OF SCRIPT"\nset -e\nmake lint\nEND OF SCRIPT\nbash run.sh',
        "cat > run.sh <<END-SCRIPT\nset -e\nmake lint\nEND-SCRIPT\nbash run.sh",
        "cat > run.sh <<run.sh\nset -e\nmake lint\nrun.sh\nbash run.sh",
        "bash -s <<A 3<<B\nmake lint\nA\nset -e\nB",
        "cat > a.sh <<'EOF'\nset -e\nEOF\ncat > b.sh <<'EOF'\nset -e\nEOF\nbash a.sh",
        # 只有 <<- 的結束標記可以縮排，而且只能用 tab
        "cat > run.sh <<-EOF\n  EOF\n\tset -e\n\tEOF\nbash run.sh",
        "cat > run.sh <<'EOF'\ncat <<-EOF\n\thi\n\tEOF\nset -e\nmake lint\nEOF\nbash run.sh",
        # 只是提到 set -e
        "grep -rn 'set -e' scripts",
        "make ci # not here; set -e",
        'git commit -m "fix: drop\nset -e\nfrom hook"',
        'git commit -m "$(cat <<\'EOF\'\nfix: "quoted\n\nset -e\nEOF\n)"',
        "echo set -e",
        "git config set -e",
        "echo \\\nset -e",
        # 有沒有效依 bash 版本而異
        "OUT=$(set -e; make lint; make test)",
        "OUT=$(\nset -e\nmake lint\nmake test\n)",
        # 沒有開 errexit 的 set
        "set -o pipefail; make ci | tail -5",
        "set -uo pipefail; make ci",
        "set +e; make ci",
        "set -E; make ci",
        "set -- -e; echo done",
    ],
)
def test_other_set_usage_gets_no_reminder(command: str) -> None:
    results = _run_all(command)
    assert [(r.returncode, r.stdout, r.stderr) for r in results] == [(0, "", "")] * len(results)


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
