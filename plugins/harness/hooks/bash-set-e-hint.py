#!/usr/bin/env python3
"""PreToolUse hook：提醒 Bash 指令直接用 `set -e` 不會生效。只提醒，不擋。

Claude Code 以 `eval '<指令>' < /dev/null && pwd -P ...` 執行 Bash 指令。eval 位在 `&&`
左側，shell 在這個位置忽略 errexit：失敗後面的步驟照跑，exit code 只反映最後一步。

2026-12-23 與 24 實測（Claude Code 2.1.357）：zsh 5.9、bash 5.0 到 5.3 都忽略；拿掉 `&&` 就恢復。
macOS 內建的 bash 3.2 例外，`set -e` 有效。`-u` 與 `pipefail` 都有效。
script 檔以 `bash` 執行時 `set -e` 有效，以 `source` 載入時一樣忽略。
`$(...)` 裡 zsh 5.9 與 bash 5.3 忽略，bash 5.0 到 5.2 有效，所以 `$(` 後面直接是 set -e
（中間只有空白或換行）時不提醒；前面還有其他指令時仍提醒。

提醒走 stdout JSON 的 additionalContext，模型會和指令結果一起看到。
"""

import json
import re
import sys

# 依序：`<<-` 的減號、單引號標記、雙引號標記、沒有引號的標記
_HEREDOC = re.compile(r"""<<(-?)[ \t]*(?:'([^']+)'|"([^"]+)"|\\?([\w.-]+))""")
# 依序：跳脫字元、單引號字串、雙引號字串、$( 與後面的空白、註解
_LITERAL = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|\$\(\s*|(?<![^\s;&|()])\#[^\n]*""",
    re.DOTALL,
)
_SET_E = re.compile(
    r"(?:^|[;&|\n{(]|\b(?:then|do|else)\s)\s*"  # 指令開頭
    r"set(?:[ \t]+-[A-Za-z]+(?:[ \t]+[a-z]+)?)*?"  # 前面的其他選項，例如 -u、-o pipefail
    r"[ \t]+-(?:[A-Za-z]*e[A-Za-z]*|[A-Za-z]*o[ \t]+errexit)(?![\w-])"
)

_HINT = (
    "`set -e` has no effect when typed directly in a Bash command. The Bash tool runs "
    "commands as `eval '...' && ...`, where zsh and bash 5 ignore errexit. Steps after a "
    "failed one still run, and the exit code is only the last step's, so check the output for "
    "earlier failures. To stop on failure, join steps with `&&`, add `|| exit 1`, or put "
    "`set -e` inside `bash -c '...'` or a script file run with `bash`, not `source`. "
    "`-u` and `pipefail` do work."
)


def _drop_heredoc_bodies(command: str) -> str:
    """拿掉 heredoc 內文與結束標記，保留標記那一行，因為後面可能還有 `&& set -e`。"""
    lines = command.split("\n")
    detabbed = [line.lstrip("\t") for line in lines]
    kept = []
    i = 0
    while i < len(lines):
        kept.append(lines[i])
        i += 1
        for m in _HEREDOC.finditer(kept[-1]):
            tag = m[2] or m[3] or m[4]
            candidates = detabbed if m[1] else lines
            # 後面沒有結束標記就不是 heredoc，例如 $((1<<n))
            if tag in candidates[i:]:
                i = candidates.index(tag, i) + 1
    return "\n".join(kept)


def uses_top_level_set_e(command: str) -> bool:
    """指令本身（不含引號內容、註解、heredoc 內文）是否開啟 errexit。"""
    # 反斜線加換行是同一個指令的接續，換成空白；其他字面內容換成 _
    code = _LITERAL.sub(lambda m: " " if m[0] == "\\\n" else "_", _drop_heredoc_bodies(command))
    return _SET_E.search(code) is not None


def main() -> None:
    try:
        # 讀 bytes：文字模式依 locale 解碼，非 UTF-8 環境遇到中文指令會失敗而沒有提醒
        command = json.load(sys.stdin.buffer)["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(command, str) or not uses_top_level_set_e(command):
        return
    output = {"hookEventName": "PreToolUse", "additionalContext": _HINT}
    print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
