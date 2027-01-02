#!/usr/bin/env python3
"""PreToolUse(Bash) hook：gate 失敗時 push／commit 仍會執行的指令，擋下來。

opt-in：本檔**沒有**註冊在 `hooks.json`（plugin 的政策是只提醒、不擋）。安裝方式見
`plugins/harness/README.md`「piped-push gate（opt-in）」。

`&&` 讀的是管線最後一段的 exit code，所以 `gate | grep x && git push` 在 gate 失敗時照樣
push（heyu-ai/yibi-story-engine PR #230、heyu-ai/yibi-firmware PR #323）。

## 範圍

只檢查平面寫法：簡單指令以 `&&`、`||`、`;`、換行、`&`、管線串起來。假設某支 gate 失敗、
其他指令成功，走得到 `git push`／`git commit` 就擋：

- `preflight-pr-push.sh`：任何讓 exit status 失效的寫法都擋。
- `make ci`、`pre-commit run`：只擋「接了管線、又用 `&&` 串 push／commit」。

`[ ... ]`／`test` 讀 gate 的 status 並接 `&&`／`||` 時，同一條串接裡的 push 視為作者自己把關；
串接結束後的 push 照樣擋。串接裡有 `exit`／`return` 時要解讀測試式才知道結果，只提醒。status 指
仍帶著 gate 失敗的 `$?`、存下它的變數，或緊接著的 `pipestatus`。`PIPESTATUS` 在 zsh 是空的，不算。

條件式的 `exit`／`return` 不算一定執行。`set -e` 沒有作用：Claude Code 以
`eval '...' && ...` 執行指令，zsh 與 bash 5 在這裡忽略 errexit。

子 shell、`{ }`、迴圈、`if`／`case`、function、`bash -c`、`eval`、餵給 shell 的 stdin、反引號、
裡面有 gate 或 push 的 `$( )`、解析不了的寫法**一律不擋**。
指令裡有 gate 名稱與 push／commit 時，用 additionalContext 告訴模型這條沒有檢查。
這是刻意的取捨：要看懂這些構造得寫一個 shell 直譯器，而事故只有平面寫法。

停用：環境變數 `YIBI_PIPED_PUSH_GATE=off`（寫在 settings.json 的 `env`；指令前綴無效，
因為 hook 不繼承指令裡的賦值）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import NamedTuple

GATE_SCRIPT = "preflight-pr-push.sh"
PREFLIGHT, GENERIC = "preflight", "generic"
UNCHECKED = "unchecked"

_WORD_BREAK = re.compile(r"[\s;&|()<>`]+")
_MAX_GATES = 20  # 每支 gate 模擬一次，太多就不檢查，免得拖慢每次呼叫
_OPERATOR = re.compile(r"&>>|<<<|<<-|&&|\|\||\|&|;;|;&|&>|<<|>>|>\||>&|<&|<>|[|&;()<>\n]")
_PLAIN = re.compile(r"[^ \t\r\n;&|<>()'\"\\$`]+")
_QUOTED = re.compile(r"'([^']*)'|\$'((?:\\.|[^'\\])*)'", re.DOTALL)
_ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)(\[[^\]]*\])?\+?=")
_KEYWORDS = {
    "{", "}", "[[", "if", "then", "elif", "else", "fi", "for", "select", "while", "until",
    "do", "done", "case", "esac", "function", "coproc", "eval",
}  # fmt: skip
_SHELLS = {"bash", "sh", "zsh"}
# 只認 zsh 的小寫寫法：Bash 工具用 zsh 時 `$PIPESTATUS` 是空的，拿它判斷照樣會 push
_PIPE_STATUS = re.compile(r"\$\{?[#!]?pipestatus")
_DQ_ESCAPES = ("$", "`", '"', "\\", "\n")  # 雙引號內會去掉反斜線的字元


class Unchecked(Exception):
    """這支 hook 看不懂的寫法。"""


class Command(NamedTuple):
    argv: list[str]
    exit_ref: bool  # 讀了 $?
    pipe_ref: bool  # 讀了 pipestatus
    gate: str | None
    assigns: list[str]  # 這個指令賦值的變數名稱


class Lexer:
    """把指令切成 `(negated, [Command])` 管線與它後面的運算子。"""

    def __init__(self, source: str, pos: int = 0, nested: bool = False) -> None:
        self.src = source
        self.pos = pos
        self.nested = nested  # 在 `$( )` 裡，遇到落單的 `)` 就結束
        self.items: list[tuple[bool, list[Command], str]] = []
        self.pipeline: list[Command] = []
        self.words: list[str] = []
        self.word: str | None = None
        self.exit_ref = self.pipe_ref = False
        self.redirect = ""  # 等著目標的 redirection
        self.heredocs: list[tuple[str, bool]] = []

    def lex(self) -> list[tuple[bool, list[Command], str]]:
        src = self.src
        while self.pos < len(src):
            if src.startswith("\\\n", self.pos):
                self.pos += 2
            elif src[self.pos] in " \t\r":
                self._end_word()
                self.pos += 1
            elif src[self.pos] == "#" and self.word is None:
                end = src.find("\n", self.pos)
                self.pos = len(src) if end < 0 else end
            elif self.nested and src[self.pos] == ")":
                self.pos += 1
                self._operator(";")
                return self.items
            elif match := _OPERATOR.match(src, self.pos):
                self.pos = match.end()
                self._operator(match[0])
            else:
                self.word = (self.word or "") + self._piece()
        if self.nested:
            raise Unchecked  # `$(` 沒有結尾
        self._operator(";")
        return self.items

    def _piece(self) -> str:
        src = self.src
        if match := _PLAIN.match(src, self.pos):
            self.pos = match.end()
            return match[0]
        if match := _QUOTED.match(src, self.pos):
            self.pos = match.end()
            return match[1] if match[1] is not None else match[2]
        char = src[self.pos]
        if char == "\\":
            self.pos += 2
            return src[self.pos - 1 : self.pos]
        if char == "$":
            return self._dollar()
        if char == '"':
            return self._double_quoted()
        raise Unchecked  # 反引號，或沒有結尾的單引號

    def _double_quoted(self) -> str:
        self.pos += 1
        text = ""
        while self.pos < len(self.src):
            char = self.src[self.pos]
            if char == '"':
                self.pos += 1
                return text
            if char == "`":
                raise Unchecked
            if char == "$":
                text += self._dollar()
            elif char == "\\" and self.src.startswith(_DQ_ESCAPES, self.pos + 1):
                text += self.src[self.pos + 1].strip("\n")
                self.pos += 2
            else:
                text += char
                self.pos += 1
        raise Unchecked

    def _dollar(self) -> str:
        src, start = self.src, self.pos
        if src.startswith("$((", start):
            end = src.find("))", start)
            if end < 0 or "$(" in src[start + 3 : end] or "`" in src[start:end]:
                raise Unchecked
            self.pos = end + 2
        elif src.startswith("$(", start):
            # 引數裡的 `$( )` 當成看不透的字；裡面有 gate 或 push 才放棄整條
            inner = Lexer(src, start + 2, nested=True)
            for _, commands, _ in inner.lex():
                if any(c.gate or _is_push_or_commit(c.argv) for c in commands):
                    raise Unchecked
            self.pos = inner.pos
        elif src.startswith("${", start):
            end = src.find("}", start)
            if end < 0 or "$(" in src[start:end] or "`" in src[start:end]:
                raise Unchecked
            self.pos = end + 1
        else:
            self.pos += 2 if src.startswith("$?", start) else 1
        self.exit_ref |= src.startswith(("$?", "${?"), start)
        # `$name` 這一支只吃掉 `$`，`${...}` 裡則可能在預設值才寫到，兩種都要看
        found = _PIPE_STATUS.match(src, start) or _PIPE_STATUS.search(src[start : self.pos])
        self.pipe_ref |= found is not None
        return src[start : self.pos]

    def _end_word(self) -> None:
        if self.word is None:
            return
        if self.redirect:
            if self.redirect in ("<<", "<<-"):
                self.heredocs.append((self.word, self.redirect == "<<-"))
            elif self.redirect == "<<<":
                self.words.append("<stdin>")
            self.redirect = ""
        else:
            self.words.append(self.word)
        self.word = None

    def _operator(self, op: str) -> None:
        if op[0] in "<>" or op.startswith("&>"):
            # `2>&1` 的 `2` 是 fd 編號，不是引數
            if self.word and self.word.isdigit():
                self.word = None
            self._end_word()
            self.redirect = op
            if op in ("<<", "<<-"):
                self.words.append("<stdin>")
            return
        if op in ("(", ")", ";;", ";&"):
            raise Unchecked
        self._end_word()
        # 管線符號後的換行是接續，不是指令結束
        continues = op == "\n" and not self.words
        if self.words:
            self.pipeline.append(self._command())
        if op not in ("|", "|&") and not continues and self.pipeline:
            negated = self.pipeline[0].argv[:1] == ["!"]
            if negated:
                del self.pipeline[0].argv[0]
            self.items.append((negated, self.pipeline, op))
            self.pipeline = []
        if op == "\n":
            self._skip_heredoc_bodies()

    def _skip_heredoc_bodies(self) -> None:
        for tag, strip_tabs in self.heredocs:
            while self.pos < len(self.src):
                end = self.src.find("\n", self.pos)
                end = len(self.src) if end < 0 else end
                line = self.src[self.pos : end]
                self.pos = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == tag:
                    break
        self.heredocs = []

    def _command(self) -> Command:
        stdin = "<stdin>" in self.words
        words = [w for w in self.words if w != "<stdin>"]
        while words[:1] == ["time"]:
            del words[0]
        if words[:1] and words[0] in _KEYWORDS:
            raise Unchecked
        argv = _unwrap(words[1:] if words[:1] == ["!"] else words)
        gate = _gate_kind(argv, stdin)
        if words[:1] == ["!"]:
            argv = ["!", *argv]
        assigns = []
        if not argv or argv[0] in ("export", "local", "declare", "typeset", "readonly"):
            assigns = [m[1] for w in words if (m := _ASSIGNMENT.match(w))]
        command = Command(argv, self.exit_ref, self.pipe_ref, gate, assigns)
        self.words, self.exit_ref, self.pipe_ref = [], False, False
        return command


def _unwrap(argv: list[str]) -> list[str]:
    """拿掉前置賦值與 `env`、`timeout`、`uv run` 這類包裝指令。"""
    i = 0
    while i < len(argv):
        name = os.path.basename(argv[i])
        if _ASSIGNMENT.match(argv[i]):
            i += 1
        elif name in ("env", "command", "exec", "nohup", "nice", "uvx", "timeout", "gtimeout"):
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                if name == "command" and argv[i] in ("-v", "-V"):
                    return []
                i += 2 if argv[i] in ("-n", "-k", "-s", "-u") else 1
            if name.endswith("timeout"):
                i += 1
        elif name in ("uv", "poetry") and argv[i + 1 : i + 2] == ["run"]:
            i += 2
            while i < len(argv) and argv[i].startswith("-"):
                takes_value = ("--with", "--directory", "--project", "--extra", "--group", "-p")
                i += 2 if argv[i] in takes_value else 1
        else:
            break
    return argv[i:]


def _gate_kind(argv: list[str], stdin: bool) -> str | None:
    if not argv:
        return None
    name, args = os.path.basename(argv[0]), argv[1:]
    if name == "eval":
        raise Unchecked
    if name in ("source", ".") and args:
        name = os.path.basename(args[0])
    if name in _SHELLS:
        while args and args[0][:1] in ("-", "+"):
            option = args[0]
            args = args[2:] if option.endswith("o") else args[1:]
            if not option.startswith("--") and "c" in option:
                raise Unchecked
            if not option.startswith("--") and "n" in option:
                return None  # 只檢查語法
        if not args:  # 從 stdin 讀指令
            raise Unchecked
        name = os.path.basename(args[0])
    elif stdin and name == "xargs":
        raise Unchecked
    if name == GATE_SCRIPT:
        return PREFLIGHT
    if name == "make" and _is_make_ci(args):
        return GENERIC
    if name == "pre-commit" and next((a for a in args if a[:1] != "-"), "") == "run":
        return GENERIC
    return None


def _is_make_ci(args: list[str]) -> bool:
    targets, i = [], 0
    while i < len(args):
        if args[i] in ("-n", "--dry-run", "--just-print", "-q", "--question"):
            return False
        if args[i] in ("-C", "-f", "-I", "-o", "-W"):
            i += 2
            continue
        if not args[i].startswith("-") and "=" not in args[i]:
            targets.append(args[i])
        i += 1
    return "ci" in targets


def _is_push_or_commit(argv: list[str]) -> bool:
    if not argv or os.path.basename(argv[0]) != "git":
        return False
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        takes_value = ("-C", "-c", "--git-dir", "--work-tree", "--namespace")
        i += 2 if argv[i] in takes_value else 1
    if i >= len(argv) or argv[i] not in ("push", "commit"):
        return False
    rest = argv[i + 1 :]
    return "--dry-run" not in rest and not (argv[i] == "push" and "-n" in rest)


def _pipefail_after(argv: list[str], current: bool) -> bool:
    name, args = argv[0], argv[1:]
    if name != "set":
        named = any(a.lower().replace("_", "") == "pipefail" for a in args)
        return name == "setopt" if named else current
    for i, arg in enumerate(args):
        if arg[:1] in ("-", "+") and arg.endswith("o") and args[i + 1 : i + 2] == ["pipefail"]:
            current = arg[0] == "-"
    return current


def _mentions(argv: list[str], var: str) -> bool:
    pattern = re.compile(rf"\$\{{?{re.escape(var)}(?!\w)")
    return any(pattern.search(word) for word in argv)


def _names_gate(flat: str) -> bool:
    """指令文字裡可能有 gate。必須比 `_gate_kind` 寬，而且維持線性（不用單一 regex）。"""
    if GATE_SCRIPT in flat or ("pre-commit" in flat and "run" in flat):
        return True
    words = _WORD_BREAK.split(flat)
    return "ci" in words and any(word.endswith("make") for word in words)


def _chain_exits(items: list, start: int) -> bool:
    """`items[start]` 後面同一條 `&&`／`||` 串接裡有沒有 exit／return。"""
    while start + 1 < len(items) and items[start][2] in ("&&", "||"):
        start += 1
        commands = items[start][1]
        if len(commands) == 1 and commands[0].argv[:1] in (["exit"], ["return"]):
            return True
    return False


def _reaches_push(items: list, failing: Command) -> str | None:
    """假設 `failing` 失敗、其他指令成功；走得到 push／commit 時回傳 gate 種類。"""
    failed: set[str] = set()
    ok, pipefail, pipe_failed, previous = True, False, False, ";"
    from_gate = False  # 上一個執行的管線就是失敗的 gate，而且結果取決於它
    saved: set[str] = set()  # 存了 gate exit status 的變數
    guarded = False  # 在「讀 gate status 的測試」那條串接裡
    for position, (negated, commands, op) in enumerate(items):
        chained = previous in ("&&", "||")
        run = not chained or (previous == "&&") == ok
        # 其他指令「成功」只是假設，所以條件式的 exit 不算一定執行
        certain = not chained or from_gate
        if not chained:
            failed.discard(GENERIC)
            guarded = False
        previous = op
        if not run:
            continue
        broken = []
        for index, command in enumerate(commands):
            name = command.argv[0] if command.argv else ""
            reads = (command.exit_ref and not ok) or (command.pipe_ref and pipe_failed)
            if failed and reads:
                saved.update(command.assigns)
            # 拿 status 做 `[ ... ] &&`／`||` 只決定同一條串接，之後的指令照樣執行
            decides = failed and name in ("[", "test") and op in ("&&", "||")
            if decides and (reads or any(_mentions(command.argv, var) for var in saved)):
                if _chain_exits(items, position):
                    return UNCHECKED  # 要解讀測試式才知道 exit 會不會發生
                guarded = True
            if command is failing or name == "false":
                broken.append(index)
                continue
            if failed and not guarded and _is_push_or_commit(command.argv):
                return sorted(failed)[-1]
            if name in ("exit", "return") and len(commands) == 1 and certain:
                return None
            if name in ("set", "setopt", "unsetopt"):
                pipefail = _pipefail_after(command.argv, pipefail)
        ok = not (broken if pipefail else len(commands) - 1 in broken)
        gate_failed = any(c is failing for c in commands)
        if gate_failed and (failing.gate == PREFLIGHT or (ok and len(commands) > 1)):
            failed.add(failing.gate)
        from_gate = gate_failed and (bool(broken) and (negated or not ok)) and op != "&"
        ok = (ok != negated) or op == "&"
        pipe_failed = bool(broken)
    return None


def check(command: str) -> str | None:
    """回傳 gate 種類（擋）、UNCHECKED（只提醒）或 None（放行）。"""
    # 快速過濾。先拿掉引號、反斜線與續行，免得被切開的名稱在這裡就放行
    flat = re.sub(r"""\\\n|\$(?=['"])|[\\'"]""", "", command)
    if not ("git" in flat and ("push" in flat or "commit" in flat) and _names_gate(flat)):
        return None
    try:
        return _judge(Lexer(command).lex())
    except Exception:  # 任何沒料到的例外都不能變成別的 exit code
        return UNCHECKED


def _judge(items: list) -> str | None:
    gates = [c for _, commands, _ in items for c in commands if c.gate]
    if len(gates) > _MAX_GATES:
        return UNCHECKED
    verdict = None
    for gate in gates:
        kind = _reaches_push(items, gate)
        if kind in (PREFLIGHT, GENERIC):
            return kind
        verdict = verdict or kind
    return verdict


MESSAGES = {
    PREFLIGHT: (
        f"[BLOCKED] {GATE_SCRIPT} 失敗時，後面的 git push／commit 仍會執行。\n"
        "常見原因：gate 接了管線（`&&` 讀的是管線最後一段的 exit code），或用 `;`、換行、"
        "`||` 丟掉了 gate 的 exit status（PR #230：gate 回報已 MERGED，push 仍重建分支）。\n"
        f"改成直接串接：bash .../{GATE_SCRIPT} <pr> <expected_head> && git push origin "
        "<branch>:<branch>\n"
        "要過濾輸出時，先單獨跑 gate、確認 exit code，再另一個呼叫 push。"
    ),
    GENERIC: (
        "[BLOCKED] make ci／pre-commit 接了管線，`&&` 讀的是管線最後一段的 exit code，"
        "檢查失敗時 git push／commit 仍會執行。\n"
        "改成：`set -o pipefail; make ci 2>&1 | tail -20 && git push ...`，"
        "或把檢查與 push 分成兩個呼叫。"
    ),
    UNCHECKED: (
        "piped-push gate did not check this command: it only reads flat commands joined by "
        "&&, ||, ;, newlines and pipes, and this one uses something else (subshell, loop, "
        "if/case, function, bash -c, eval, backquotes, a substitution that runs the gate or "
        "git, or text it cannot parse). "
        "Confirm yourself that git push/commit cannot run when the gate fails. The safe form "
        "is `gate && git push`, with nothing piped or nested around the gate."
    ),
}


def main() -> int:
    if os.environ.get("YIBI_PIPED_PUSH_GATE", "").lower() in ("off", "0"):
        return 0
    try:
        # 讀 bytes：文字模式依 locale 解碼，非 UTF-8 環境遇到中文指令會失敗而放行
        payload = json.load(sys.stdin.buffer)
        if payload["tool_name"] != "Bash":
            return 0
        command = payload["tool_input"]["command"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return 0
    if not isinstance(command, str):
        return 0
    kind = check(command)
    if kind is None:
        return 0
    if kind == UNCHECKED:
        output = {"hookEventName": "PreToolUse", "additionalContext": MESSAGES[kind]}
        print(json.dumps({"hookSpecificOutput": output}))
        return 0
    print(MESSAGES[kind], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
