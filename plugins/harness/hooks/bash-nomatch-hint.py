#!/usr/bin/env python3
"""PostToolUse 與 PostToolUseFailure hook：提醒 zsh 因萬用字元或覆寫限制沒執行指令。

zsh 會把沒加引號的 `--include=*.py` 當成檔名樣式。沒有符合的檔案時，它印出
`(eval):1: no matches found: --include=*.py`，不執行那個指令。接了管線或後面還有指令時，
整個呼叫常常仍是 exit 0。2026-12-26 掃描本機 transcript：1,946 次有 1,729 次（89%）不算失敗。

不在執行前攔下，因為同樣的寫法多半能執行。Claude Code 2.1.339 之後，1,626 個旗標值帶有
未加引號萬用字元的指令只有 385 個（24%）失敗；含有 `$` 或換行時容易失敗，但沒有能準確預測的
特徵。路徑樣式（`ls docs/*.md`）則取決於檔案存不存在。看輸出才不會誤判。

開啟 noclobber 時，`cmd > existing-file` 會印出 `(eval):N: file exists: NAME`，
在指令執行前拒絕重新導向，檔案仍是舊內容。2026 年 12 月本機 transcript 有 190 次，
其中 172 次（91%）未被回報為失敗，容易把舊內容當成新結果。這也只提醒、不攔下：
執行前解析引號、heredoc 或 awk 裡的 `>` 會誤判，先前的攔截已因誤報關閉；輸出行才是明確訊號。
Claude Code 把 /dev/stderr 接到一般檔案，`> /dev/stderr` 也會觸發此錯誤，
應用 `>&2`，避免 `>|` 截斷先前輸出。

根因是使用者的 zsh 設定；本機 prezto 的 directory 模組執行 `unsetopt CLOBBER`。
2027-01-01 在 macOS、Claude Code 2.1.358 實測：Claude Code 的 shell 是
`/bin/zsh` 5.9（Bash tool 裡 `ZSH_VERSION=5.9`），有 `CLAUDECODE=1`；
`zsh -ic`、`zsh -c` 與測試跑的是 PATH 上的 zsh 5.9.3。
`~/.zshrc` 以 `if [[ -n "${CLAUDECODE:-}" ]]; then setopt clobber; fi` 結尾時，
`CLAUDECODE=1 zsh -ic 'setopt | grep -c noclobber'` 印出 `0`；
`env -u CLAUDECODE zsh -c 'source ~/.zshrc; echo $?'` 印出 `0`，且 noclobber 仍開著。
同一檔案若以 `[[ -n "$CLAUDECODE" ]] && setopt clobber` 結尾，沒有 `CLAUDECODE` 的
`source` 會回傳 1，所以不採用。
rc 檔依序放 `setopt nounset`、`setopt noclobber` 與上述有預設值的 `if` 設定，
以 `/bin/zsh` 執行，參數為
`-f -c 'source "$1"; print -r -- "status=$? noclobber=$(setopt | grep -c noclobber)"' zsh <rc>`。
沒有 `CLAUDECODE` 印出 `status=0 noclobber=1`，`CLAUDECODE=1` 印出
`status=0 noclobber=0`。同樣的 rc 若改用沒有預設值的
`if [[ -n "$CLAUDECODE" ]]; then setopt clobber; fi`，沒有 `CLAUDECODE` 時印出
`CLAUDECODE: parameter not set` 與 `status=126 noclobber=1`，所以不採用。
Claude Code 在工作階段開始時保存 shell 選項快照
（`~/.claude/shell-snapshots/snapshot-zsh-*.sh`）：2027-01-01 07:33 左右看到的狀態是，
修改 `~/.zshrc` 之前建立的 6 個快照
都有 `setopt noclobber`，之後建立的 5 個都沒有（其中 4 個建立時是 `&&` 的寫法，
1 個是沒有預設值的 `if` 寫法）。快照檔會隨工作階段結束而被移除，這些數量事後無法重查。
`~/.zshrc` 在 08:11:46 改成 `${CLAUDECODE:-}` 的寫法後，08:16:38 建立的 1 個快照也沒有
`setopt noclobber`。
修改後重新啟動的 Claude Code 工作階段裡，`echo x > 既有檔` 成功，
檔案內容變成 `x`，沒有 file exists 的錯誤；那個工作階段的快照建立時是 `&&` 的寫法。
執行中的工作階段不會改變，仍要用 `>|`。提醒會請模型把做法告訴使用者，
未經要求不得改使用者的 shell 設定。

整個呼叫算失敗時 Claude Code 改送 PostToolUseFailure，輸出放在 `error`，所以兩個事件都要掛。

以下限制適用於兩種錯誤。輸出裡沒有一行以錯誤開頭時不會提醒：背景執行、輸出過長被截掉、
錯誤接在沒換行的文字後面、指令寫在自訂函式裡（前綴是函式名），或錯誤被外層的 `2>/dev/null` 丟掉
（例如 `{ ...; } 2>/dev/null`；直接接在該指令後面的不會）。這些是接受的限制，因為放寬比對會把引文
當成錯誤。針對萬用字元錯誤，2026-12-27 查約 12 萬次結果，錯誤接在文字後面與函式這兩種
都沒有自然發生過。
file exists 另受 C 函式庫的訊息翻譯影響：Linux 使用翻譯的 locale 時（如 zh_TW 的「檔案已存在」）
不會提醒；macOS 仍是英文。

提醒是固定文字，不抄錯誤那一行。輸出可能是檔案內容，抄進來等於讓檔案用 hook 的名義下指示。
"""

import json
import re
import shlex
import sys
from pathlib import Path

# 只認行首的 `(eval):N:`，也就是 Bash tool 的 eval 會印的前綴；`zsh -c` 與 script 檔的前綴不同。
# 印出來的舊紀錄若整行相同也會符合，是接受的誤報
_NOMATCH = re.compile(r"^\(eval\):\d+: no matches found:", re.MULTILINE)

_PLUGIN = Path(__file__).resolve().parents[1]
_INSTALLER = shlex.quote(str(_PLUGIN / "scripts" / "zsh_agent_shell.py"))
_HINT = (
    "The output has a line starting with `(eval):N: no matches found:`. Compare that line with "
    "your command. If your command caused it, zsh did not run the command that contains the "
    "glob, because it found no matching file. Empty output from it does not mean zero results, "
    "and later commands in the same call may not have run. If the glob is for the program, "
    "quote it, for example --include='*.py', and rerun. If the glob is a path, the file may "
    "still exist: quote a path whose real name contains `[ ]`, `( )` or other glob characters, "
    "and note that `*` skips dotfiles."
    " To turn off nomatch at the source, tell the user they can run "
    f"`python3 {_INSTALLER} install` (dry run, add `--apply` to write). "
    "This affects only Claude Code shells. It also removes the `cp` and `mv` aliases if they "
    "use `-i`, so they overwrite without asking. "
    "Only sessions started after this change will pick it up. "
    "Do not run it with `--apply` or edit the user's shell configuration unless they ask you to."
)

_NOCLOBBER_HINT = (
    "The output has a line starting with `(eval):N: file exists:`. Compare that line with your "
    "command. If your command caused it, zsh refused a `>` redirect to a file that already "
    "exists, because the noclobber option is on. The command with that redirect did not run, "
    "and the file still has its old content. Do not read that file as a new result, even if "
    "the call reports success; later commands in the same call may have used the old content. "
    "If the target is /dev/stdout or /dev/stderr, use `>&1` or `>&2` instead. "
    "To replace the file, rerun with `>|`. To keep it, write to a new file name."
    " To prevent this in future sessions, tell the user they can add "
    '`if [[ -n "${CLAUDECODE:-}" ]]; then setopt clobber; fi` at the end of `~/.zshrc`. '
    "This disables noclobber only in Claude Code shells and leaves the user's own terminal "
    "unchanged. "
    "Only sessions started after this change will pick it up. "
    "The current session is unchanged; keep using `>|` here. "
    "Do not edit the user's shell configuration unless they ask you to."
)

_REMINDERS = (
    (_NOMATCH, _HINT),
    (re.compile(r"^\(eval\):\d+: file exists: ", re.MULTILINE), _NOCLOBBER_HINT),
)


def _output_text(payload: dict[str, object]) -> str:
    response = payload.get("tool_response")
    parts = [payload.get("error")]
    if isinstance(response, dict):
        parts += [response.get("stdout"), response.get("stderr")]
    return "\n".join(part for part in parts if isinstance(part, str))


def main() -> None:
    try:
        # 讀 bytes：文字模式依 locale 解碼，非 UTF-8 的環境遇到中文輸出會失敗
        payload = json.load(sys.stdin.buffer)
    except (ValueError, RecursionError):
        return
    if not isinstance(payload, dict):
        return
    text = _output_text(payload)
    hints = [hint for pattern, hint in _REMINDERS if pattern.search(text)]
    if not hints:
        return
    output = {
        "hookEventName": payload.get("hook_event_name", "PostToolUse"),
        "additionalContext": "\n\n".join(hints),
    }
    print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
