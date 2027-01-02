#!/usr/bin/env python3
"""PreToolUse(Bash) hook：gate 失敗時 push／commit 仍會執行的指令，擋下來。

opt-in：本檔**沒有**註冊在 `hooks.json`（plugin 的政策是只提醒、不擋）。安裝方式見
`plugins/harness/README.md`「piped-push gate（opt-in）」。

`&&` 讀的是管線最後一段的 exit code，所以 `gate | grep x && git push` 在 gate 失敗時照樣
push（heyu-ai/yibi-story-engine PR #230、heyu-ai/yibi-firmware PR #323）。

## 判準

把指令解析成 shell 結構，假設某一支 gate 失敗、其他指令都成功，走一遍控制流程；
走得到 `git push`／`git commit` 就擋。兩類 gate 的範圍不同：

- `preflight-pr-push.sh`：管線、`;`、換行、`||`、`&` 任何讓 exit status 失效的寫法都擋。
- `make ci`、`pre-commit run`：只擋「接了管線、又用 `&&`／`if` 串 push／commit」。
  `pre-commit run; git add; git commit` 是自動修正後重新提交的正常寫法，不擋。

讀 `$?` 的當下它仍帶著 gate 的失敗，或緊接在含失敗 gate 的指令後讀 `PIPESTATUS`／`pipestatus`
（`echo`、`printf` 不算），視為作者自己處理 exit status，放行。

## 限制

- 不追變數裡的指令（`bash "$GATE"`）、function 呼叫、heredoc 餵給 shell 的內文、`eval`。
- `case` 區塊整段略過。
- 迴圈 body 只模擬一次：gate 在前一輪失敗、下一輪開頭才 push 的寫法抓不到。
- 解析失敗一律放行（exit 0），不讓這支 hook 拖垮所有 Bash 呼叫。

停用：環境變數 `YIBI_PIPED_PUSH_GATE=off`（寫在 settings.json 的 `env`；指令前綴無效，
因為 hook 不繼承指令裡的賦值）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field, replace

GATE_SCRIPT = "preflight-pr-push.sh"
PREFLIGHT, GENERIC = "preflight", "generic"

_EXIT_REF = re.compile(r"\$\?|\$\{\?")
_PIPE_REF = re.compile(r"PIPESTATUS|pipestatus")
_ANSI_ESCAPE = re.compile(
    r"\\(x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}|.)", re.DOTALL
)
_ANSI_CHARS = dict(zip("abeEfnrtv\\'\"?", "\a\b\x1b\x1b\f\n\r\t\v\\'\"?", strict=True))
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*(\[[^\]]*\])?\+?=")
_OPERATORS = (
    "&>>", "<<<", "<<-", "&&", "||", "|&", ";;", ";&", "&>", "<<", ">>", ">|", ">&", "<&", "<>",
    "<(", ">(", "|", "&", ";", "(", ")", "<", ">", "\n",
)  # fmt: skip
_REDIRECTS = {"&>>", "<<<", "<<-", "&>", "<<", ">>", ">|", ">&", "<&", "<>", "<", ">"}
_SHELLS = {"bash", "sh", "zsh"}


class ParseError(Exception):
    pass


class Blocked(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class StatusInspected(Exception):
    pass


def _ansi_unescape(match: re.Match) -> str:
    """`$'...'` 裡的一個跳脫序列；看不懂的保留原樣。"""
    body = match[1]
    if body in _ANSI_CHARS:
        return _ANSI_CHARS[body]
    if body[0] in "xuU" and len(body) > 1:
        code = int(body[1:], 16)
    elif body[0] in "01234567":
        code = int(body, 8)
    else:
        return match[0]
    return chr(code) if code <= sys.maxunicode else match[0]


@dataclass
class Token:
    kind: str  # "word" | "op" | "eof"
    text: str = ""
    quoted: bool = False
    exit_ref: bool = False  # 讀了 $?
    pipe_ref: bool = False  # 讀了 PIPESTATUS／pipestatus
    subs: list = field(default_factory=list)

    def is_word(self, *names: str) -> bool:
        return self.kind == "word" and not self.quoted and self.text in names

    def is_op(self, *ops: str) -> bool:
        return self.kind == "op" and self.text in ops


@dataclass
class Simple:
    argv: list[str]
    subs: list
    exit_ref: bool = False
    pipe_ref: bool = False
    gate: str | None = None
    script: object = None  # `bash -c` 的內容
    pipefail_option: bool = False


@dataclass
class Compound:
    kind: str  # "subshell" | "group" | "if" | "loop" | "until" | "opaque"
    body: object = None
    cond: object = None
    branches: list = field(default_factory=list)
    else_body: object = None
    exit_ref: bool = False
    pipe_ref: bool = False


def _note_refs(token: Token, text: str) -> None:
    token.exit_ref |= _EXIT_REF.search(text) is not None
    token.pipe_ref |= _PIPE_REF.search(text) is not None


def _copy_refs(node: Simple | Compound, words: list[Token]) -> None:
    node.exit_ref |= any(w.exit_ref for w in words)
    node.pipe_ref |= any(w.pipe_ref for w in words)


class Parser:
    def __init__(self, source: str, pos: int = 0, depth: int = 0) -> None:
        if depth > 20:
            raise ParseError("nesting too deep")
        self.src = source
        self.pos = pos
        self.depth = depth
        self.heredocs: list[tuple[str, bool]] = []
        self.lookahead: Token | None = None

    # ── lexer ────────────────────────────────────────────────

    def peek(self) -> Token:
        if self.lookahead is None:
            self.lookahead = self._lex()
        return self.lookahead

    def take(self) -> Token:
        token = self.peek()
        self.lookahead = None
        return token

    def _lex(self) -> Token:
        src = self.src
        while self.pos < len(src):
            if src[self.pos] in " \t\r":
                self.pos += 1
            elif src.startswith("\\\n", self.pos):
                self.pos += 2
            elif src[self.pos] == "#":
                end = src.find("\n", self.pos)
                self.pos = len(src) if end < 0 else end
            else:
                break
        if self.pos >= len(src):
            return Token("eof")
        for op in _OPERATORS:
            if src.startswith(op, self.pos):
                self.pos += len(op)
                if op == "\n":
                    self._skip_heredoc_bodies()
                return Token("op", op)
        return self._lex_word()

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

    def _lex_word(self) -> Token:
        src = self.src
        token = Token("word")
        parts: list[str] = []
        while self.pos < len(src):
            char = src[self.pos]
            if char == "(" and parts and parts[-1][-1:] in ("=", "*", "?", "+", "@", "!"):
                if src.startswith("()", self.pos):
                    break
                parts.append(self._balanced("(", ")", token))
            elif char in " \t\r\n;&|<>()":
                break
            elif char == "\\":
                if src[self.pos + 1 : self.pos + 2] != "\n":
                    parts.append(src[self.pos + 1 : self.pos + 2])
                    token.quoted = True
                self.pos += 2
            elif char == "'":
                end = src.find("'", self.pos + 1)
                if end < 0:
                    raise ParseError("unterminated single quote")
                parts.append(src[self.pos + 1 : end])
                token.quoted = True
                self.pos = end + 1
            elif char == '"':
                parts.append(self._double_quoted(token))
                token.quoted = True
            elif src.startswith("$'", self.pos):
                match = re.compile(r"\$'((?:\\.|[^'\\])*)'", re.DOTALL).match(src, self.pos)
                if not match:
                    raise ParseError("unterminated $'")
                parts.append(_ANSI_ESCAPE.sub(_ansi_unescape, match[1]))
                token.quoted = True
                self.pos = match.end()
            elif char in "$`":
                parts.append(self._expansion(token))
            else:
                parts.append(char)
                self.pos += 1
        token.text = "".join(parts)
        # `2>&1` 的 `2` 是 fd 編號，不是引數
        if token.text.isdigit() and src[self.pos : self.pos + 1] in ("<", ">"):
            return self._lex()
        return token

    def _double_quoted(self, token: Token) -> str:
        self.pos += 1
        parts: list[str] = []
        while self.pos < len(self.src):
            char = self.src[self.pos]
            if char == '"':
                self.pos += 1
                return "".join(parts)
            if char == "\\":
                # 雙引號內只有這幾個字元的反斜線會被 shell 去掉
                escaped = self.src[self.pos + 1 : self.pos + 2]
                if escaped != "\n":
                    parts.append(escaped if escaped in ("$", "`", '"', "\\") else "\\" + escaped)
                self.pos += 2
            elif char in "$`":
                parts.append(self._expansion(token))
            else:
                parts.append(char)
                self.pos += 1
        raise ParseError("unterminated double quote")

    def _expansion(self, token: Token) -> str:
        """處理 `$...` 與反引號，回傳原文；內層指令收進 token.subs。"""
        src, start = self.src, self.pos
        if src.startswith("$((", start):
            self.pos += 1
            self._balanced("(", ")", token)
        elif src.startswith("$(", start):
            token.subs.append(self._nested(start + 2))
        elif src.startswith("${", start):
            self.pos += 1
            self._balanced("{", "}", token)
        elif src[start] == "`":
            match = re.compile(r"`((?:\\.|[^`\\])*)`", re.DOTALL).match(src, start)
            if not match:
                raise ParseError("unterminated backquote")
            inner = re.sub(r"\\([$`\\])", r"\1", match[1])
            token.subs.append(Parser(inner, depth=self.depth + 1).parse_all())
            self.pos = match.end()
        else:
            self.pos += 2 if src.startswith("$?", start) else 1
        text = src[start : self.pos]
        if text == "$?" or text.startswith("${"):
            _note_refs(token, text)
        if text == "$" and _PIPE_REF.match(src, self.pos):
            token.pipe_ref = True
        return text

    def _balanced(self, opening: str, closing: str, token: Token) -> str:
        start, level = self.pos, 0
        while self.pos < len(self.src):
            char = self.src[self.pos]
            self.pos += 1
            if char == opening:
                level += 1
            elif char == closing:
                level -= 1
                if level == 0:
                    text = self.src[start : self.pos]
                    _note_refs(token, text)
                    return text
        raise ParseError(f"unbalanced {opening}")

    def _nested(self, pos: int) -> list:
        inner = Parser(self.src, pos, self.depth + 1)
        body = inner.parse_list()
        if not inner.take().is_op(")"):
            raise ParseError("unterminated substitution")
        self.pos = inner.pos
        return body

    # ── parser ───────────────────────────────────────────────

    def parse_all(self) -> list:
        body = self.parse_list()
        if self.peek().kind != "eof":
            raise ParseError(f"unexpected {self.peek().text!r}")
        return body

    def parse_list(self, *stop: str) -> list:
        """回傳 [(and_or, separator)]。"""
        items: list = []
        while True:
            while self.peek().is_op("\n", ";"):
                self.take()
            token = self.peek()
            if token.kind == "eof" or token.is_op(")") or token.is_word(*stop):
                return items
            chain = [self._pipeline()]
            while self.peek().is_op("&&", "||"):
                op = self.take().text
                self._skip_newlines()
                chain += [op, self._pipeline()]
            separator = self.take().text if self.peek().is_op(";", "&", "\n") else ""
            items.append((chain, separator))

    def _skip_newlines(self) -> None:
        while self.peek().is_op("\n"):
            self.take()

    def _pipeline(self) -> tuple[bool, list]:
        negated = False
        while self.peek().is_word("!", "time"):
            negated ^= self.take().text == "!"
        commands = [self._command()]
        while self.peek().is_op("|", "|&"):
            self.take()
            self._skip_newlines()
            commands.append(self._command())
        return negated, commands

    def _expect(self, word: str) -> None:
        token = self.take()
        if not token.is_word(word):
            raise ParseError(f"expected {word}")

    def _command(self) -> Simple | Compound:
        token = self.peek()
        if token.is_op("("):
            node = self._parenthesised()
        elif token.is_word("{"):
            self.take()
            node = Compound("group", body=self.parse_list("}"))
            self._expect("}")
        elif token.is_word("if"):
            node = self._if()
        elif token.is_word("while", "until"):
            kind = "until" if self.take().text == "until" else "loop"
            cond = self.parse_list("do")
            node = Compound(kind, cond=cond, body=self._do_block())
        elif token.is_word("for", "select"):
            self.take()
            while not self.peek().is_word("do"):
                if self.take().kind == "eof":
                    raise ParseError("for without do")
            node = Compound("loop", body=self._do_block())
        elif token.is_word("case"):
            node = Compound("opaque")
            while not (token := self.take()).is_word("esac"):
                _copy_refs(node, [token])
                if token.kind == "eof":
                    raise ParseError("case without esac")
        elif token.is_word("[["):
            words = []
            while not (token := self.take()).is_word("]]"):
                if token.kind == "eof":
                    raise ParseError("[[ without ]]")
                words.append(token)
            node = Simple(["[["], [s for w in words for s in w.subs])
            _copy_refs(node, words)
        else:
            return self._simple()
        self._redirects()
        return node

    def _parenthesised(self) -> Compound:
        self.take()
        if self.src[self.pos : self.pos + 1] == "(":  # (( 算術 ))
            self.pos -= 1
            token = Token("word")
            self._balanced("(", ")", token)
            return Compound("opaque", exit_ref=token.exit_ref, pipe_ref=token.pipe_ref)
        body = self.parse_list()
        if not self.take().is_op(")"):
            raise ParseError("unterminated subshell")
        return Compound("subshell", body=body)

    def _do_block(self) -> list:
        self._expect("do")
        body = self.parse_list("done")
        self._expect("done")
        return body

    def _if(self) -> Compound:
        node = Compound("if")
        while self.take().is_word("if", "elif"):
            cond = self.parse_list("then")
            self._expect("then")
            node.branches.append((cond, self.parse_list("elif", "else", "fi")))
            if self.peek().is_word("else"):
                self.take()
                node.else_body = self.parse_list("fi")
            if self.peek().is_word("fi"):
                self.take()
                return node
        raise ParseError("if without fi")

    def _redirects(self, subs: list | None = None) -> bool:
        """吃掉接下來的 redirection；回傳有沒有吃到。"""
        found = False
        while self.peek().kind == "op" and self.peek().text in _REDIRECTS | {"<(", ">("}:
            op = self.take().text
            found = True
            if op in ("<(", ">("):
                body = self.parse_list()
                if not self.take().is_op(")"):
                    raise ParseError("unterminated process substitution")
                if subs is not None:
                    subs.append(body)
                continue
            # heredoc 標記要在讀到換行之前登記，所以這裡不能先 peek 下一個 token
            target = self.take()
            if target.is_op("<(", ">("):
                self.parse_list()
                self.take()
            elif target.kind != "word":
                raise ParseError("redirect without target")
            elif op in ("<<", "<<-"):
                self.heredocs.append((target.text, op == "<<-"))
            if subs is not None:
                subs.extend(target.subs)
        return found

    def _simple(self) -> Simple | Compound:
        words: list[Token] = []
        subs: list = []
        redirected = False
        while True:
            if self._redirects(subs):
                redirected = True
            elif self.peek().kind == "word":
                words.append(self.take())
            else:
                break
        if self.peek().is_op("(") and len(words) in (1, 2):  # function 定義，不追內容
            self.take()
            name = words[-1].text
            if not self.take().is_op(")"):
                raise ParseError("unexpected (")
            self._skip_newlines()
            self._command()
            return Compound("func", body=name)
        if not words and not redirected:
            raise ParseError(f"unexpected {self.peek().text!r}")
        node = Simple([w.text for w in words], subs + [s for w in words for s in w.subs])
        _copy_refs(node, words)
        self._classify(node)
        return node

    def _classify(self, node: Simple) -> None:
        argv = _unwrap(node.argv)
        if not argv:
            return
        name, args = os.path.basename(argv[0]), argv[1:]
        if name in ("source", ".") and args:
            name = os.path.basename(args[0])
        if name == GATE_SCRIPT:
            node.gate = PREFLIGHT
        elif name in _SHELLS:
            self._classify_shell(node, args)
        elif (name == "make" and _is_make_ci(args)) or (
            name == "pre-commit" and next((a for a in args if a[:1] != "-"), "") == "run"
        ):
            node.gate = GENERIC

    def _classify_shell(self, node: Simple, args: list[str]) -> None:
        command_string = syntax_only = False
        i = 0
        while i < len(args) and args[i][:1] in ("-", "+") and len(args[i]) > 1:
            option = args[i]
            if not option.startswith("--"):
                command_string |= "c" in option
                syntax_only |= "n" in option
                if option.endswith("o"):
                    i += 1
                    node.pipefail_option |= args[i : i + 1] == ["pipefail"]
            i += 1
        if syntax_only or i >= len(args):
            return
        if command_string:
            node.script = Parser(args[i], depth=self.depth + 1).parse_all()
        elif os.path.basename(args[i]) == GATE_SCRIPT:
            node.gate = PREFLIGHT


def _unwrap(argv: list[str]) -> list[str]:
    """拿掉前置賦值與 `env`、`timeout`、`uv run` 這類包裝指令。"""
    i = 0
    while i < len(argv):
        word = argv[i]
        name = os.path.basename(word)
        if _ASSIGNMENT.match(word):
            i += 1
        elif name in ("env", "command", "exec", "nohup", "nice", "uvx", "timeout", "gtimeout"):
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                if name == "command" and argv[i] in ("-v", "-V"):
                    return []
                i += 2 if argv[i] in ("-n", "-k", "-s", "-u") else 1
            if name.endswith("timeout"):
                i += 1
        elif name == "uv" and argv[i + 1 : i + 2] == ["run"]:
            i += 2
            while i < len(argv) and argv[i].startswith("-"):
                takes_value = ("--with", "--directory", "--project", "--extra", "--group", "-p")
                i += 2 if argv[i] in takes_value else 1
        else:
            break
    return argv[i:]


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


# ── 模擬執行 ──────────────────────────────────────────────────


@dataclass
class State:
    failed: set = field(default_factory=set)  # 已失敗、而且流程沒有因此停下的 gate
    pipefail: bool = False
    errexit: bool = False
    exit_failed: bool = False  # 現在的 $? 是失敗
    pipe_failed: bool = False  # 現在的 PIPESTATUS 裡有失敗

    def fork(self) -> State:
        return replace(self, failed=set(self.failed))


@dataclass
class Result:
    status: str = "U"  # "U" 不確定（當成成功）、"T" 一定成功、"F" 一定失敗
    exited: bool = False
    generic: bool = False  # 失敗來自 make ci／pre-commit
    jump: str = ""  # exited 的原因是 "break"／"continue"；空字串是 exit／return


@dataclass
class Loop:
    broke: bool = False  # 有走得到的 break
    failed: set = field(default_factory=set)  # break 當下的 failed


class Simulator:
    def __init__(self, failing_gate: Simple) -> None:
        self.failing_gate = failing_gate
        self.functions: set[str] = set()
        self.loops: list[Loop] = []

    def run_list(self, items: list, state: State, honor_errexit: bool = False) -> Result:
        result = Result()
        for index, (chain, separator) in enumerate(items):
            if index:
                state.failed.discard(GENERIC)
            if separator == "&":
                child = state.fork()
                self.run_chain(chain, child, honor_errexit)
                state.failed |= child.failed
                state.exit_failed = state.pipe_failed = False
                result = Result()
                continue
            result = self.run_chain(chain, state, honor_errexit)
            if result.exited:
                break
        return result

    def run_chain(self, chain: list, state: State, honor_errexit: bool) -> Result:
        result = self.run_pipeline(chain[0], state, honor_errexit)
        last_ran = 0
        for i in range(1, len(chain), 2):
            if result.exited:
                return result
            wants_failure = chain[i] == "||"
            if (result.status == "F") != wants_failure:
                continue
            uncertain = result.status == "U"
            result = self.run_pipeline(chain[i + 1], state, honor_errexit)
            last_ran = i + 1
            if uncertain and result.exited:  # `[ x ] && exit` 不一定會離開
                result = Result()
        failed_at_end = result.status == "F" and last_ran == len(chain) - 1
        if honor_errexit and state.errexit and failed_at_end:
            result.exited = True
        return result

    def run_pipeline(self, pipeline: tuple, state: State, honor_errexit: bool) -> Result:
        negated, commands = pipeline
        if len(commands) == 1:
            result = self.run_command(commands[0], state, honor_errexit and not negated)
            broken = [result] if result.status == "F" else []
        else:
            results = []
            for command in commands:
                child = state.fork()
                results.append(self.run_command(command, child, honor_errexit))
                state.failed |= child.failed
            result = Result(results[-1].status, generic=results[-1].generic)
            broken = [r for r in results if r.status == "F"]
            if state.pipefail and broken:
                result = Result("F", generic=broken[0].generic)
            elif result.status != "F" and any(r.generic for r in broken):
                state.failed.add(GENERIC)
        if negated:
            result = replace(result, status={"F": "T", "T": "F", "U": "U"}[result.status])
        state.exit_failed = result.status == "F"
        state.pipe_failed = bool(broken)
        return result

    def run_command(self, node: Simple | Compound, state: State, honor_errexit: bool) -> Result:
        prints = isinstance(node, Simple) and node.argv[:1] in (["echo"], ["printf"])
        checks = (node.exit_ref and state.exit_failed) or (node.pipe_ref and state.pipe_failed)
        if checks and state.failed and not prints:
            raise StatusInspected
        if isinstance(node, Simple):
            return self.run_simple(node, state)
        if node.kind == "subshell":
            child = state.fork()
            result = self.run_list(node.body, child, honor_errexit)
            state.failed = child.failed
            return replace(result, exited=False)
        if node.kind == "func":
            self.functions.add(node.body)
            return Result()
        if node.kind == "group":
            return self.run_list(node.body, state, honor_errexit)
        if node.kind == "if":
            return self.run_if(node, state, honor_errexit)
        if node.kind in ("loop", "until"):
            return self.run_loop(node, state, honor_errexit)
        return Result()

    def run_loop(self, node: Compound, state: State, honor_errexit: bool) -> Result:
        """body 只模擬一次。假設其他指令都成功，所以 for 與條件不確定的 while 會進入 body。"""
        enter, stop = ("F", "T") if node.kind == "until" else ("T", "F")
        endless = False
        if node.cond is not None:
            verdict = self.run_list(node.cond, state)
            if verdict.exited:
                return verdict
            if verdict.status == stop:
                return Result()  # body 不會執行
            endless = verdict.status == enter  # gate 一直失敗，條件不會改變
        frame = Loop()
        self.loops.append(frame)
        body = self.run_list(node.body, state, honor_errexit)
        self.loops.pop()
        if frame.broke:
            state.failed |= frame.failed
            return Result()
        if body.exited and body.jump != "continue" and (node.kind != "until" or endless):
            return body  # exit／return
        return Result(exited=True) if endless else Result()

    def run_if(self, node: Compound, state: State, honor_errexit: bool) -> Result:
        outcomes: list[tuple[State, Result]] = []
        for cond, body in node.branches:
            verdict = self.run_list(cond, state)
            if verdict.exited:
                return verdict
            if verdict.status == "F":
                continue
            child = state.fork()
            outcomes.append((child, self.run_list(body, child, honor_errexit)))
            if verdict.status == "T":
                break
        else:
            child = state.fork()
            outcomes.append((child, self.run_list(node.else_body or [], child, honor_errexit)))
        alive = [(s, r) for s, r in outcomes if not r.exited]
        if not alive:
            return outcomes[0][1]
        state.failed = set().union(*(s.failed for s, _ in alive))
        return alive[0][1] if len(outcomes) == 1 else Result()

    def run_simple(self, node: Simple, state: State) -> Result:
        sub_result = Result()
        for sub in node.subs:
            child = state.fork()
            sub_result = self.run_list(sub, child)
            state.failed |= child.failed
        argv = _unwrap(node.argv)
        if not argv:  # 只有賦值：exit status 來自最後一個 $(...)
            return replace(sub_result, exited=False)
        if node is self.failing_gate:
            if node.gate == PREFLIGHT:
                state.failed.add(PREFLIGHT)
            return Result("F", generic=node.gate == GENERIC)
        if state.failed and _is_push_or_commit(argv):
            raise Blocked(sorted(state.failed)[-1])
        name, args = argv[0], argv[1:]
        # 例如 `gate || die`：function 內容不追，不知道會不會離開，放行
        if state.failed and name in self.functions:
            raise StatusInspected
        if node.script is not None:
            child = State(failed=set(state.failed), pipefail=node.pipefail_option)
            result = self.run_list(node.script, child, honor_errexit=True)
            state.failed = child.failed
            return replace(result, exited=False)
        if name in ("exit", "return"):
            return Result("T" if args[:1] in ([], ["0"]) else "F", exited=True)
        if name in ("break", "continue"):
            levels = int(args[0]) if args and args[0].isdigit() else 1
            if name == "break":
                for frame in self.loops[-levels:]:
                    frame.broke = True
                    frame.failed |= state.failed
            return Result("T", exited=True, jump=name)
        if name in ("true", ":"):
            return Result("T")
        if name == "false":
            return Result("F")
        if name in ("set", "setopt", "unsetopt"):
            _apply_options(name, args, state)
        return Result()


def _apply_options(name: str, args: list[str], state: State) -> None:
    if name != "set":
        if any(a.lower().replace("_", "") == "pipefail" for a in args):
            state.pipefail = name == "setopt"
        return
    for i, arg in enumerate(args):
        if arg[:1] not in ("-", "+"):
            continue
        enabled = arg[0] == "-"
        if "e" in arg:
            state.errexit = enabled
        if arg.endswith("o") and args[i + 1 : i + 2] == ["pipefail"]:
            state.pipefail = enabled
        if arg.endswith("o") and args[i + 1 : i + 2] == ["errexit"]:
            state.errexit = enabled


def _gates(node: object) -> list[Simple]:
    if isinstance(node, Simple):
        found = [node] if node.gate else []
        return found + _gates(node.subs) + _gates(node.script)
    if isinstance(node, Compound):
        return _gates([node.cond, node.body, node.branches, node.else_body])
    if isinstance(node, list | tuple):
        return [gate for child in node for gate in _gates(child)]
    return []


def blocking_gate(command: str) -> str | None:
    """回傳讓指令被擋的 gate 種類；放行回傳 None。"""
    # 快速過濾。先拿掉引號、反斜線與續行，免得被切開的檔名在這裡就放行
    flat = re.sub(r"""\\\n|[\\'"]""", "", command)
    if "git" not in flat:
        return None
    if not any(word in flat for word in (GATE_SCRIPT, "make", "pre-commit")):
        return None
    try:
        tree = Parser(command).parse_all()
        for gate in _gates(tree):
            try:
                Simulator(gate).run_list(tree, State())
            except Blocked as blocked:
                return blocked.kind
            except StatusInspected:
                continue
    except (ParseError, RecursionError):
        return None
    return None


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
    except (ValueError, KeyError, TypeError):
        return 0
    if not isinstance(command, str):
        return 0
    kind = blocking_gate(command)
    if kind is None:
        return 0
    print(MESSAGES[kind], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
