#!/usr/bin/env python3
"""PreToolUse hook：提醒 Bash 指令直接用 `set -e` 不會生效。只提醒，不擋。

Claude Code 以 `eval '<指令>' < /dev/null && pwd -P ...` 執行 Bash 指令。eval 位在 `&&`
左側，shell 在這個位置忽略 errexit：失敗後面的步驟照跑，exit code 只反映最後一步。

2026-12-23 實測（Claude Code 2.1.357）：zsh 5.9、bash 5.2、bash 5.3 都忽略；拿掉 `&&` 就恢復。
macOS 內建的 bash 3.2 例外，`set -e` 有效。`-u` 與 `pipefail` 都有效。
`$(...)` 裡的結果依 bash 版本而異，所以緊接在 `$(` 後面的 set -e 不提醒。

提醒走 stdout JSON 的 additionalContext，模型會和指令結果一起看到。
"""

import json
import re
import sys

_HEREDOC = re.compile(
    r"<<-?[ \t]*\\?(['\"]?)(?P<tag>\w+)\1(?P<rest>[^\n]*)\n.*?^\t*(?P=tag)$",
    re.DOTALL | re.MULTILINE,
)
# 依序：跳脫字元、單引號字串、雙引號字串、註解
_LITERAL = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?<![^\s;&|()])\#[^\n]*""",
    re.DOTALL,
)
_SET_E = re.compile(
    r"(?:^|[;&|\n{]|(?<!\$)\(|\b(?:then|do|else)\s)\s*"  # 指令開頭
    r"set(?:[ \t]+-[A-Za-z]+(?:[ \t]+[a-z]+)?)*?"  # 前面的其他選項，例如 -u、-o pipefail
    r"[ \t]+-(?:[A-Za-z]*e[A-Za-z]*|[A-Za-z]*o[ \t]+errexit)(?![\w-])"
)

_HINT = (
    "`set -e` has no effect when typed directly in a Bash command. The Bash tool runs "
    "commands as `eval '...' && ...`, where zsh and bash 5 ignore errexit. Steps after a "
    "failed one still run, and the exit code is only the last step's, so check the output for "
    "earlier failures. To stop on failure, join steps with `&&`, add `|| exit 1`, or put "
    "`set -e` inside `bash -c '...'` or a script file. `-u` and `pipefail` do work."
)


def uses_top_level_set_e(command: str) -> bool:
    """指令本身（不含引號內容、註解、heredoc 內文）是否開啟 errexit。"""
    code = _HEREDOC.sub(lambda m: m["rest"] + "\n", command)
    code = _LITERAL.sub("_", code)
    return _SET_E.search(code) is not None


def main() -> None:
    try:
        command = json.load(sys.stdin)["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(command, str) or not uses_top_level_set_e(command):
        return
    output = {"hookEventName": "PreToolUse", "additionalContext": _HINT}
    print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
