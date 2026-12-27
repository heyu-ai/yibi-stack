#!/usr/bin/env python3
"""PreToolUse hook: block invisible zero-width characters in bash commands.

Exit code:
  0 -> allow
  2 -> block; guidance printed to stderr (Claude Code reads the block reason there)

Prohibited: zero-width chars U+200B / U+200C / U+200D. They are invisible, so a
command that contains one looks correct and then fails to match a path or pattern.
Visible Unicode (dashes, symbols, emoji) runs correctly in bash and is allowed.

Exemptions:
  - git commit -m / --message / heredoc commit message content
"""

import json
import os
import pathlib
import re
import subprocess  # nosec B404
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
try:
    from _audit_log import log_event as _log_event
except Exception:  # pragma: no cover

    def _log_event(*_a: object, **_kw: object) -> None:  # type: ignore[misc]
        pass


# plugins/harness/hooks/ は 4 層深いため parent x4 で repo root に到達
_LOG_SCRIPT = (
    pathlib.Path(__file__).parent.parent.parent.parent / "scripts" / "log_bash_hygiene_event.py"
)


def _log_block(pattern: str, cmd: str) -> None:
    if not _LOG_SCRIPT.exists():
        return
    subprocess.Popen(  # nosec B603
        # 參數預設依 locale 編碼，Linux 的非 UTF-8 環境遇到中文會丟例外，hook 就不擋了
        [sys.executable, str(_LOG_SCRIPT), "ap2", pattern, cmd.encode(), "13", "block"],
        env={**os.environ, "PYTHONUTF8": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


_AP2 = re.compile("[\u200b-\u200d]")  # ZWSP / ZWNJ / ZWJ

_COMMIT_MSG_RE = re.compile(
    r"""\s+(?:-[a-zA-Z]*m|--message)\s+(?:\"[^\"]*\"|'[^']*'|\S+)"""
    r"""|\s+--message=(?:\"[^\"]*\"|'[^']*'|\S+)"""
)

_COMMIT_HEREDOC_RE = re.compile(
    r"""\bgit\s+commit\b[^;|&\n]*-[a-zA-Z]*m\s+"\$\(cat\s+<<""",
)

_VIOLATION_MESSAGE = """\
[AP2 VIOLATION] Bash command contains an invisible zero-width character
(U+200B / U+200C / U+200D).

Retype the command without it. It usually comes from text copied out of a web page."""


def _scannable(command: str) -> str:
    """Strip git commit message payloads -- commit messages are AP2-exempt."""
    if _COMMIT_HEREDOC_RE.search(command):
        return ""
    if re.search(r"(?:^|[;\n]|&&|\|\|)\s*(?:\(\s*)?git\s+commit\b", command):
        return _COMMIT_MSG_RE.sub("", command)
    return command


def main() -> None:
    start = time.monotonic()
    try:
        # 讀 bytes：文字模式依 locale 解碼，非 UTF-8 環境遇到中文指令會失敗而放行
        data = json.load(sys.stdin.buffer)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    if data.get("tool_name") != "Bash":
        sys.exit(0)

    command = data.get("tool_input", {}).get("command", "")
    if not isinstance(command, str) or not command:
        sys.exit(0)

    m = _AP2.search(_scannable(command))
    elapsed = int((time.monotonic() - start) * 1000)
    if not m:
        _log_event("ap2", command, exit_code=0, duration_ms=elapsed, rule_id="13")
        sys.exit(0)

    char_code = f"unicode_U+{ord(m.group(0)):05X}"
    _log_block(char_code, command)
    _log_event(
        "ap2", command, exit_code=2, block_reason="ap2-unicode", duration_ms=elapsed, rule_id="13"
    )
    # stderr, not stdout: Claude Code reads a PreToolUse exit-2 block reason from
    # stderr. Empty stderr surfaces as "hook error: No stderr output".
    print(_VIOLATION_MESSAGE, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
