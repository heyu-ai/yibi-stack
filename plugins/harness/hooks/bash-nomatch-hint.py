#!/usr/bin/env python3
"""PostToolUse 與 PostToolUseFailure hook：zsh 因萬用字元沒執行指令時，提醒空輸出不是「搜尋不到」。

zsh 會把沒加引號的 `--include=*.py` 當成檔名樣式。沒有符合的檔案時，它印出
`(eval):1: no matches found: --include=*.py`，不執行那個指令。接了管線或後面還有指令時，
整個呼叫常常仍是 exit 0。2026-12-26 掃描本機 transcript：1,946 次有 1,729 次（89%）不算失敗。

不在執行前攔下，因為同樣的寫法多半能執行。Claude Code 2.1.339 之後，1,626 個旗標值帶有
未加引號萬用字元的指令只有 385 個（24%）失敗；含有 `$` 或換行時容易失敗，但沒有能準確預測的
特徵。路徑樣式（`ls docs/*.md`）則取決於檔案存不存在。看輸出才不會誤判。

整個呼叫算失敗時 Claude Code 改送 PostToolUseFailure，輸出放在 `error`，所以兩個事件都要掛。

輸出裡沒有一行以這個錯誤開頭時不會提醒：背景執行、輸出過長被截掉、錯誤接在沒換行的文字後面、
指令寫在自訂函式裡（前綴是函式名），或錯誤被 `2>/dev/null` 丟掉。這些是接受的限制，因為放寬比對
會把引文當成錯誤。2026-12-27 查約 12 萬次結果，錯誤接在文字後面與函式這兩種都沒有自然發生過。

提醒是固定文字，不抄錯誤那一行。輸出可能是檔案內容，抄進來等於讓檔案用 hook 的名義下指示。
"""

import json
import re
import sys

# 只認 Bash tool 自己的 eval。文件引文、`zsh -c` 與 script 檔的訊息前綴不同，不提醒
_NOMATCH = re.compile(r"^\(eval\):\d+: no matches found: ", re.MULTILINE)

_HINT = (
    "The output has a line starting with `(eval):N: no matches found:`. Compare that line with "
    "your command. If your command caused it, zsh did not run the command that contains the "
    "glob, because no file matches it. Empty output from it does not mean zero results, and "
    "later commands in the same call may not have run. If the glob is for the program, quote "
    "it, for example --include='*.py', and rerun. If the glob is a path, the file may still "
    "exist: quote a path whose real name contains `[ ]`, `( )` or other glob characters, and "
    "note that `*` skips dotfiles."
)


def _output_text(payload: dict[str, object]) -> str:
    response = payload.get("tool_response")
    parts = [payload.get("error")]
    if isinstance(response, dict):
        parts += [response.get("stdout"), response.get("stderr")]
    return "\n".join(part for part in parts if isinstance(part, str))


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, RecursionError):
        return
    if not isinstance(payload, dict) or not _NOMATCH.search(_output_text(payload)):
        return
    output = {
        "hookEventName": payload.get("hook_event_name", "PostToolUse"),
        "additionalContext": _HINT,
    }
    print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
