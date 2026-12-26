#!/usr/bin/env python3
"""PostToolUse hook：zsh 因為萬用字元沒有比對到檔案而沒執行指令時，提醒空輸出不是「搜尋不到」。

zsh 會把沒加引號的 `--include=*.py` 當成檔名樣式。沒有符合的檔案時，它印出
`(eval):1: no matches found: --include=*.py`，不執行那個指令。接了管線或後面還有指令時，
整個呼叫常常仍是 exit 0。2026-12-26 掃描本機 transcript：1,946 次有 1,729 次（89%）不算失敗。

不在執行前攔下，因為同樣的寫法多半能執行。Claude Code 2.1.339 之後，1,626 個旗標值帶有
未加引號萬用字元的指令只有 385 個（24%）失敗；含有 `$` 或換行時容易失敗，但沒有能準確預測的
特徵。路徑樣式（`ls docs/*.md`）則取決於檔案存不存在。看輸出才不會誤判。

指令失敗（exit 非 0）時 Claude Code 改送 PostToolUseFailure，輸出放在 `error`，所以兩個事件都要掛。
"""

import json
import re
import sys

# 只認 Bash tool 自己的 eval。文件引文、`zsh -c` 與 script 檔的訊息前綴不同，不提醒
_NOMATCH = re.compile(r"^\(eval\):\d+: no matches found: (.+)$", re.MULTILINE)
_MAX_SHOWN = 3

_HINT = (
    "zsh did not run the command that contains {patterns}: no file matches the unquoted glob. "
    "Empty output from it does not mean zero results. Later commands in the same call may not "
    "have run either: zsh stops there when the command is a builtin, a `for` loop, or a shell "
    "function such as Claude Code's `grep`. If the pattern is for the program, quote it, for "
    "example --include='*.py', and rerun. If it is a path, no such file exists."
)


def find_unmatched_globs(output: str) -> list[str]:
    """回傳沒有比對到檔案的樣式，依出現順序，不重複。"""
    return list(dict.fromkeys(m.strip() for m in _NOMATCH.findall(output)))


def _output_text(payload: dict[str, object]) -> str:
    response = payload.get("tool_response")
    parts = [payload.get("error")]
    if isinstance(response, dict):
        parts += [response.get("stdout"), response.get("stderr")]
    return "\n".join(part for part in parts if isinstance(part, str))


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    globs = find_unmatched_globs(_output_text(payload))
    if not globs:
        return
    shown = ", ".join(f"`{g}`" for g in globs[:_MAX_SHOWN])
    if len(globs) > _MAX_SHOWN:
        shown += f" and {len(globs) - _MAX_SHOWN} more"
    output = {
        "hookEventName": payload.get("hook_event_name", "PostToolUse"),
        "additionalContext": _HINT.format(patterns=shown),
    }
    print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
