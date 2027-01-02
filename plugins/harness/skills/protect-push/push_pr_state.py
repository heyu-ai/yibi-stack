#!/usr/bin/env python3
"""protect-push 的 PR 狀態檢查：擋下推到「PR 已 merged／closed」分支的 `git push`。

事故：heyu-ai/yibi-mvp#2330。PR squash merge 後遠端分支被刪，`git push origin local:remote`
不報錯，把分支重建回來，推上去的 commit 不會進 main。

由 `protect-push.sh` 呼叫，stdin 是 PreToolUse 的完整 JSON。判定原則：

- 查的是**被推送的遠端分支名**，不是本機分支名（`local:remote` 查 `remote`）。
- 查的是**執行 push 的那個 repo**：以 payload 的 `cwd` 起算，依序套用指令裡的 `cd`、
  subshell 與 `git -C`。算不出目錄就不查，**絕不退回 session 目錄**去查別的 repo。
- 有已結束的 PR 且沒有任何 open PR 才擋。
- 另擋一種情形：`push.default=upstream` 讓非 main 分支的 push 落在 main／master
  （heyu-ai/yibi-firmware#289 的形狀）。

檢查做不了時放行（fail-open），並以 `additionalContext` 告訴模型這次沒檢查。

停用 PR 狀態檢查：指令前置 `PROTECT_PUSH_SKIP_PR_STATE=1`，或在 Claude Code 的環境設同名變數。
（直推主分支的攔截不受它影響。）

已知限制（靜態解析，不防刻意繞過）：`bash -c`、`$(git push)`、alias／script 包裝的 push 不解析；
`--all`／`--mirror`、`remote.<name>.push` 設定與 `push.default=matching` 不推算目標。

exit code 只有 0（放行）與 2（攔截，原因在 stderr）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
from dataclasses import dataclass, field

_GH_TIMEOUT_SECS = 8
_SKIP_VAR = "PROTECT_PUSH_SKIP_PR_STATE"
# 長期分支常有「已合併、目前沒有 open PR」的 release PR，查 PR 狀態會誤擋
_LONG_LIVED = frozenset(("main", "master", "dev", "develop"))
_MAIN = frozenset(("main", "master"))

_KEYWORDS = frozenset(
    ("{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until")
)
# wrapper 名稱 -> 會吃下一個字詞當值的選項
_WRAPPERS: dict[str, frozenset[str]] = {
    "env": frozenset(("-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-P")),
    "nice": frozenset(("-n", "--adjustment")),
    "timeout": frozenset(("-s", "--signal", "-k", "--kill-after")),
    "sudo": frozenset(
        ("-u", "-g", "-h", "-p", "-C", "-r", "-t", "-U", "-D")
        + ("--user", "--group", "--host", "--prompt", "--chdir")
    ),
    "stdbuf": frozenset(("-i", "-o", "-e", "--input", "--output", "--error")),
    "exec": frozenset(("-a",)),
    "time": frozenset(("-o", "-f")),
    "command": frozenset(),
    "builtin": frozenset(),
    "nohup": frozenset(),
    "noglob": frozenset(),
    "nocorrect": frozenset(),
}
_CHDIR_OPTS = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}
# 參數裡的 `git push` 只是文字
_TEXT_COMMANDS = frozenset(("echo", "printf", "grep", "rg", "gh", "man", "which", "type"))
# 參數字串會被當成指令執行
_STRING_RUNNERS = frozenset(("bash", "sh", "zsh", "dash", "eval", "xargs", "env"))
_PUSH_IN_STRING = re.compile(r"\bgit\b.*\bpush\b", re.S)
# 這些 `-c` 區段會改變推到哪裡；查 config 時帶上。只轉送這幾區：其他 key 可能讓 git 執行指令。
_ROUTING_SECTIONS = frozenset(("push", "branch", "remote", "url"))
# 目前要判定的那個 push 帶的 `-c`
_overrides: list[str] = []
# 目前分支無法靜態得知（`?` 不能出現在分支名裡）
_UNKNOWN = "?"
# 不會換分支的 git 子指令；不在這裡的可能是 alias
_SAME_BRANCH = frozenset(
    "add am apply archive blame cherry-pick clean clone commit config describe diff fetch "  # noqa: SIM905
    "format-patch gc grep init log ls-files ls-remote merge mv notes pull push reflog remote "
    "reset restore rev-list rev-parse revert rm shortlog show stash status submodule tag "
    "update-ref worktree".split()
)
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
_VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# 出現這些之後，裡面的 `cd` 有沒有執行無法靜態得知
_CONTROL = frozenset(("if", "while", "until", "for", "case", "select", "function", "{", "!"))
_GIT_VALUE_OPTS = frozenset(("-c", "--namespace", "--exec-path", "--super-prefix", "--config-env"))
_PUSH_VALUE_OPTS = frozenset(
    ("--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules")
)
# 不更新分支內容
_NO_UPDATE_OPTS = frozenset(("--dry-run", "--delete", "--all", "--mirror", "--branches"))
_PUSH_LONG_OPTS = (
    _PUSH_VALUE_OPTS
    | _NO_UPDATE_OPTS
    | frozenset(
        f"--{prefix}{name}"
        for prefix in ("", "no-")
        for name in (
            "atomic",
            "follow-tags",
            "force-if-includes",
            "force-with-lease",
            "progress",
            "recurse-submodules",
            "signed",
            "thin",
            "verify",
        )
    )
    | frozenset(("--force", "--ipv4", "--ipv6", "--porcelain", "--prune", "--quiet"))
    | frozenset(("--set-upstream", "--tags", "--verbose"))
)
_SCHEME_URL = re.compile(
    r"^(ssh|https?|git)://(?:[^@/]*@)?([^/:]+)(?::\d+)?/([^/]+)/([^/]+?)(?:\.git)?/?$"
)
_SCP_URL = re.compile(r"^(?:[^@/:]+@)?([^/:]{2,}):/?([^/]+)/([^/]+?)(?:\.git)?/?$")
_GITHUB_HOSTS = frozenset(("github.com", "ssh.github.com"))


# ── 指令解析 ─────────────────────────────────────────────────────────


@dataclass
class Word:
    """一個 shell 字詞。`parts` 是 (是否變數, 內容)；`opaque` 表示含指令替換或 glob。"""

    parts: list[tuple[bool, str]] = field(default_factory=list)
    opaque: bool = False

    def add(self, text: str, is_var: bool = False) -> None:
        self.parts.append((is_var, text))

    @property
    def raw(self) -> str:
        return "".join(f"${text}" if is_var else text for is_var, text in self.parts)

    def value(self, variables: dict[str, str]) -> str | None:
        """展開後的字串；無法靜態得知時回 None。"""
        if self.opaque:
            return None
        out = []
        for is_var, text in self.parts:
            if not is_var:
                out.append(text)
            elif text in variables:
                out.append(variables[text])
            else:
                return None
        return "".join(out)


def _skip_balanced(text: str, start: int) -> int:
    """`text[start]` 是 `(`；回傳對應 `)` 之後的位置。"""
    depth = 0
    i = start
    quote = ""
    delimiters: list[str] = []
    while i < len(text):
        char = text[i]
        if not quote and text.startswith("<<", i) and not text.startswith("<<<", i):
            match = re.compile(r"<<-?[ \t]*\\?['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?").match(text, i)
            if match:
                delimiters.append(match.group(1))
                i = match.end()
                continue
        if not quote and char == "\n" and delimiters:
            for delimiter in delimiters:  # 跳過 heredoc 內文與結束行
                while i < len(text):
                    end = text.find("\n", i + 1)
                    end = len(text) if end < 0 else end
                    line = text[i + 1 : end]
                    i = end
                    if line.lstrip("\t") == delimiter:
                        break
            delimiters = []
            i += 1
            continue
        if quote:
            if char == quote:
                quote = ""
            elif char == "\\" and quote == '"':
                i += 1
        elif char in "'\"":
            quote = char
        elif char == "\\":
            i += 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ValueError("括號不成對")


def _read_expansion(text: str, i: int, word: Word) -> int:
    """處理 `$` 或 backtick，回傳下一個位置。"""
    if text[i] == "`":
        end = text.find("`", i + 1)
        if end < 0:
            raise ValueError("backtick 不成對")
        word.opaque = True
        return end + 1
    if text.startswith("$(", i):
        word.opaque = True
        return _skip_balanced(text, i + 1)
    match = _VAR.match(text, i)
    if match:
        word.add(match.group(1) or match.group(2), is_var=True)
        return match.end()
    if i + 1 < len(text) and text[i + 1] in "{?#@*!$-0123456789":
        word.opaque = True
    word.add("$")
    return i + 1


def tokenize(text: str) -> list[Word | str]:
    """切成字詞與運算子（str）。引號內容、註解、heredoc 內文與 redirect 都不會變成指令。"""
    tokens: list[Word | str] = []
    word: Word | None = None
    heredocs: list[tuple[str, bool]] = []
    drop_next = ""  # redirect 或 heredoc 之後的那個字詞
    i = 0

    def finish() -> None:
        nonlocal word, drop_next
        if word is None:
            return
        if drop_next == "heredoc":
            heredocs.append((word.raw, False))
        elif drop_next == "heredoc-dash":
            heredocs.append((word.raw, True))
        elif not drop_next:
            tokens.append(word)
        word, drop_next = None, ""

    while i < len(text):
        char = text[i]
        if char in " \t\r":
            finish()
            i += 1
            continue
        if char == "\n":
            finish()
            tokens.append("\n")
            i += 1
            for delimiter, strip_tabs in heredocs:
                while i < len(text):
                    end = text.find("\n", i)
                    end = len(text) if end < 0 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
            heredocs = []
            continue
        if char in "<>" or text.startswith("&>", i):
            if word is not None and word.raw.isdigit():
                word = None  # `2>&1` 的 fd 數字
            finish()
            match = re.compile(r"<<<|<<-|<<|&>>?|[<>]+[&|]?").match(text, i)
            assert match is not None
            op = match.group(0)
            drop_next = {"<<": "heredoc", "<<-": "heredoc-dash"}.get(op, "redirect")
            i = match.end()
            continue
        if char in ";&|()":
            finish()
            match = re.compile(r"&&|\|\||;;|\|&|[;&|()]").match(text, i)
            assert match is not None
            tokens.append(match.group(0))
            i = match.end()
            continue
        if char == "#" and word is None:
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        if text.startswith("\\\n", i):
            i += 2
            continue
        if word is None:
            word = Word()
        if char == "\\":
            word.add(text[i + 1 : i + 2])
            i += 2
        elif char == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise ValueError("單引號不成對")
            word.add(text[i + 1 : end])
            i = end + 1
        elif char == '"':
            i += 1
            word.add("")
            while i < len(text) and text[i] != '"':
                if text[i] == "\\" and text[i + 1 : i + 2] in ('"', "\\", "$", "`", "\n"):
                    word.add(text[i + 1 : i + 2].strip("\n"))
                    i += 2
                elif text[i] in "$`":
                    i = _read_expansion(text, i, word)
                else:
                    word.add(text[i])
                    i += 1
            if i >= len(text):
                raise ValueError("雙引號不成對")
            i += 1
        elif char in "$`":
            i = _read_expansion(text, i, word)
        else:
            if char in "*?[]{}":
                word.opaque = True
            if char == "~" and not word.parts and text[i + 1 : i + 2] in ("", "/", " ", "\n"):
                word.add("HOME", is_var=True)
            else:
                word.add(char)
            i += 1
    finish()
    return tokens


@dataclass
class Push:
    args: list[Word]
    cwd: str | None
    variables: dict[str, str]
    skip: bool
    head: str | None  # 同一指令內換過分支時的名稱或 _UNKNOWN；None 表示照 repo 現況
    overrides: list[str]  # 會影響推送目標的 `-c key=value`
    unmodelled: str  # 有無法模擬的設定覆寫時的說明


def _join(base: str | None, path: str | None) -> str | None:
    if path is None:
        return None
    if os.path.isabs(path):
        return os.path.normpath(path)
    return None if base is None else os.path.normpath(os.path.join(base, path))


def _repo_key(directory: str | None) -> str:
    """每個 worktree 一個 key；算不出來時回空字串。"""
    if directory is None or not os.path.isdir(directory):
        return ""
    return _git(directory, "rev-parse", "--absolute-git-dir")


def _switched_branch(
    sub: str, args: list[Word], directory: str, current: str, variables: dict[str, str]
) -> str | None:
    """`git <sub>` 執行後的分支：None 表示不變，_UNKNOWN 表示無法確定。"""
    raws = [w.raw for w in args]
    if sub in ("checkout", "switch"):
        create = ("-b", "-B", "--orphan") if sub == "checkout" else ("-c", "-C", "--orphan")
        create += ("--create", "--force-create") if sub == "switch" else ()
        for index, raw in enumerate(raws):
            if raw in create:
                value = args[index + 1].value(variables) if index + 1 < len(args) else None
                return value or _UNKNOWN
        if any(a in ("--detach", "-d", "--track", "-t") for a in raws):
            return _UNKNOWN
        if "--" in raws:
            if raws[raws.index("--") + 1 :]:
                return None  # 還原檔案
            args = args[: raws.index("--")]
        names = [w for w in args if w.raw == "-" or not w.raw.startswith("-")]
        if not names or (sub == "checkout" and len(names) > 1):
            return None
        target = names[0].value(variables)
        if target is None or target == "-":
            return _UNKNOWN
        refs = _git(directory, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
        for ref in refs.split():
            if ref == f"refs/heads/{target}" or (
                ref.startswith("refs/remotes/") and ref.split("/", 3)[-1] == target
            ):
                return target
        if sub == "checkout" and os.path.exists(os.path.join(directory, target)):
            return None
        return _UNKNOWN
    if sub == "branch":
        if not any(a in ("-m", "-M", "--move") for a in raws):
            return None
        names = [w.value(variables) or _UNKNOWN for w in args if not w.raw.startswith("-")]
        if len(names) == 1:
            return names[0]
        return names[1] if len(names) == 2 and names[0] == current else None
    if sub == "rebase":
        return _UNKNOWN if sum(not a.startswith("-") for a in raws) > 1 else None
    if sub == "stash":
        return _UNKNOWN if raws[:1] == ["branch"] else None
    return None if sub in _SAME_BRANCH else _UNKNOWN


def find_pushes(command: str, start_cwd: str, notes: list[str]) -> list[Push]:
    """列出指令裡的 `git push`，連同各自實際執行的目錄（算不出來時為 None）。"""
    pushes: list[Push] = []
    cwd: str | None = start_cwd
    variables = {"HOME": os.environ.get("HOME", ""), "PWD": start_cwd}
    stack: list[tuple[str | None, dict[str, str], bool]] = []
    segment: list[Word] = []
    previous = ""
    control = False
    provisional = False  # 目前的目錄來自 `&&` 後面的 cd，只在 `&&` 不中斷時可信
    heads: dict[str, str] = {}  # 指令裡換過分支的 repo；只在 `&&` 不中斷時可信
    lost = False  # 有換分支但不知道是哪個 repo

    def run_segment(following: str) -> None:
        nonlocal cwd, control, provisional, lost
        words = list(segment)
        segment.clear()
        control = control or bool(words) and words[0].raw in _CONTROL
        while words and words[0].raw in _KEYWORDS:
            words.pop(0)
        prefix: dict[str, str | None] = {}
        wrapper = ""
        chdir: Word | None = None
        original = [w.raw for w in words]
        while words:
            head = words[0].raw
            assign = _ASSIGN.match(head)
            if assign:
                value = words.pop(0).value(variables)
                prefix[assign.group(1)] = None if value is None else value[len(assign.group(0)) :]
            elif head == "export" or os.path.basename(head) in _WRAPPERS:
                wrapper = os.path.basename(words.pop(0).raw)
            elif wrapper and head.startswith("-"):
                words.pop(0)
                if wrapper == "command" and head in ("-v", "-V"):
                    return  # 只查詢，不執行
                option, joined, rest = head.partition("=")
                takes = _WRAPPERS.get(wrapper, frozenset())
                if option in takes:
                    operand = Word([(False, rest)]) if joined else None
                    if operand is None and words:
                        operand = words.pop(0)
                    if option in _CHDIR_OPTS.get(wrapper, ()):
                        chdir = operand
            elif wrapper == "timeout" and re.match(r"^\d+(\.\d+)?[smhd]?$", head):
                words.pop(0)
            else:
                break
        name = os.path.basename(words[0].raw) if words else wrapper
        if name != "git" and name not in _TEXT_COMMANDS:
            names = [os.path.basename(raw) for raw in original]
            direct = "git" in names and "push" in names[names.index("git") :]
            string = name in _STRING_RUNNERS and _PUSH_IN_STRING.search(" ".join(original))
            if direct or string:
                notes.append(f"認不出 `{name}` 包裝的 git push")
        if not words:
            for name, value in prefix.items():
                if value is None:
                    variables.pop(name, None)
                else:
                    variables[name] = value
            return
        if name == "gh" and "checkout" in original:
            lost = True
        if name == "eval":
            cwd = None
        if name in ("cd", "pushd", "popd"):
            if following in ("|", "|&", "&") or previous in ("|", "|&"):
                return  # pipeline／背景裡的 cd 不影響後面的指令
            if control or "||" in (previous, following):
                cwd = None
                return
            provisional = provisional or previous == "&&"
            args = [w for w in words[1:] if w.raw not in ("-L", "-P", "--")]
            if name == "popd" or (args and args[0].raw == "-"):
                cwd = None
                return
            target = args[0].value(variables) if args else variables["HOME"]
            path = _join(cwd, target)
            cwd = path if path and os.path.isdir(path) else None
            return
        if name != "git":
            return
        push_cwd = cwd if chdir is None else _join(cwd, chdir.value(variables))
        i = 1
        overrides: list[str] = []
        unmodelled = ""
        for name_ in (*prefix, *variables):
            if name_.startswith("GIT_CONFIG") or name_ in ("GIT_DIR", "GIT_WORK_TREE"):
                unmodelled = f"指令設了 {name_}"
        while i < len(words) and words[i].raw.startswith("-"):
            option = words[i].raw
            if option in ("-c", "--config-env") or option.startswith("--config-env="):
                joined = option.partition("=")[2]
                operand = Word([(False, joined)]) if joined else None
                if operand is None and i + 1 < len(words):
                    operand = words[i + 1]
                value = operand.value(variables) if operand else None
                section = (value or "").partition(".")[0].lower()
                if value is None:
                    unmodelled = f"`{option}` 的值無法靜態解析"
                elif section in _ROUTING_SECTIONS:
                    if option == "-c":
                        overrides += ["-c", value]
                    else:
                        unmodelled = f"`--config-env` 覆寫了 {value.partition('=')[0]}"
                i += 1 if joined else 2
                continue
            if option == "-C" and i + 1 < len(words):
                push_cwd = _join(push_cwd, words[i + 1].value(variables))
                i += 2
            elif option.startswith(("--git-dir", "--work-tree")):
                push_cwd = None
                i += 1 if "=" in option else 2
            else:
                i += 2 if option in _GIT_VALUE_OPTS else 1
        if i >= len(words):
            return
        subcommand, rest = words[i].raw, words[i + 1 :]
        key = _repo_key(push_cwd)
        head = _UNKNOWN if lost else heads.get(key)
        if subcommand == "push":
            skip = prefix.get(_SKIP_VAR) == "1" or variables.get(_SKIP_VAR) == "1"
            pushes.append(Push(rest, push_cwd, dict(variables), skip, head, overrides, unmodelled))
            return
        current = head or (_git(push_cwd, "branch", "--show-current") if key else "")
        branch = _switched_branch(subcommand, rest, push_cwd or start_cwd, current, variables)
        if branch is None:
            return
        if not key:
            lost = True
        elif control or "||" in (previous, following):
            heads[key] = _UNKNOWN
        else:
            heads[key] = branch

    for item in tokenize(command):
        if isinstance(item, Word):
            segment.append(item)
            continue
        run_segment(item)
        previous = item
        if item not in ("&&", "(", ")"):
            if provisional:
                cwd, provisional = None, False
            heads.update(dict.fromkeys(heads, _UNKNOWN))
        if item == "(":
            stack.append((cwd, dict(variables), provisional))
        elif item == ")" and stack:
            cwd, variables, provisional = stack.pop()
    run_segment("")
    return pushes


# ── 推送目標 ─────────────────────────────────────────────────────────


def _git(cwd: str, *args: str) -> str:
    """回傳 git 的 stdout；失敗時回空字串。"""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", cwd, *_overrides, *args],
            capture_output=True,
            text=True,
            timeout=_GH_TIMEOUT_SECS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


@dataclass
class Target:
    source: str
    branch: str
    remote: str
    cwd: str
    mapped: bool  # 目的地是由 upstream 設定推算的，指令上沒有寫


def _short(ref: str) -> str:
    """去掉 `refs/heads/` 或 `heads/`：git 把兩者都解成同一個分支。"""
    return (
        ref.removeprefix("refs/").removeprefix("heads/")
        if ref.startswith(("refs/heads/", "heads/"))
        else ref
    )


@dataclass
class Args:
    remote: Word | None
    refspecs: list[Word]
    tags_only: bool


def split_args(args: list[Word]) -> Args | None:
    """切出 remote 與 refspec；不會更新分支內容的 push（dry-run、刪除等）回 None。"""
    remote: Word | None = None
    tags_only = False
    positional: list[Word] = []
    i = 0
    while i < len(args):
        option = args[i].raw
        i += 1
        if option == "--":
            positional.extend(args[i:])
            break
        if option.startswith("--"):
            name = option.split("=", 1)[0]
            if name not in _PUSH_LONG_OPTS:  # 含唯一前綴縮寫：猜錯參數位置就會查錯分支
                raise ValueError(f"不認得的 git push 選項：{name}")
            if name in _NO_UPDATE_OPTS:
                return None
            tags_only = tags_only or name == "--tags"
            if name == "--repo":
                if "=" in option:
                    remote = Word([(False, option.split("=", 1)[1])])
                elif i < len(args):
                    remote = args[i]
            if name in _PUSH_VALUE_OPTS and "=" not in option:
                i += 1
        elif option.startswith("-") and len(option) > 1:
            flags = option[1:].split("o", 1)[0]  # `-o<值>` 之後都是值
            if "n" in flags or "d" in flags:
                return None
            if option.endswith("o"):
                i += 1
        else:
            positional.append(args[i - 1])
    if positional:
        return Args(positional[0], positional[1:], tags_only)
    return Args(remote, [], tags_only)


def push_targets(push: Push) -> tuple[list[Target], str]:
    """回傳 (這次 push 會更新的遠端分支, 無法判定的原因)。"""
    _overrides[:] = push.overrides
    try:
        args = split_args(push.args)
    except ValueError as exc:
        return [], str(exc)
    if args is None:
        return [], ""
    if push.unmodelled:
        return [], f"{push.unmodelled}，無法判定推送目標"
    remote_word, refspec_words, tags_only = args.remote, args.refspecs, args.tags_only

    cwd = push.cwd
    if cwd is None or not os.path.isdir(cwd) or not _git(cwd, "rev-parse", "--git-dir"):
        return [], "無法判定這個 push 在哪個 repo 執行（請改用 `git -C <絕對路徑> push`）"
    switched = "分支在同一指令內切換，無法確定目前分支（請分兩次執行）"
    if push.head is None:
        current = _git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD")
    else:
        current = "" if push.head == _UNKNOWN else push.head
    if remote_word is not None:
        remote = remote_word.value(push.variables)
        if remote is None:
            return [], f"remote 名稱無法靜態解析：{remote_word.raw}"
    else:
        remote = (
            _git(cwd, "config", f"branch.{current}.pushRemote")
            or _git(cwd, "config", "remote.pushDefault")
            or _git(cwd, "config", f"branch.{current}.remote")
            or "origin"
        )
    push_default = _git(cwd, "config", "push.default") or "simple"

    def mapped(source: str, explicit: bool) -> str:
        """`push.default=upstream` 時，沒寫 `:<dst>` 的分支會推到它的 upstream。"""
        if push_default not in ("upstream", "tracking"):
            return source
        # 指令寫了 refspec 時，git 不看推的是哪個 remote；裸 push 只有推向 upstream remote 才成立
        upstream_remote = _git(cwd, "config", f"branch.{source}.remote")
        if not upstream_remote or (not explicit and upstream_remote != remote):
            return source
        return _short(_git(cwd, "config", f"branch.{source}.merge")) or source

    targets: list[Target] = []

    def add(source: str, branch: str, is_mapped: bool = False) -> None:
        branch = _short(branch)
        if branch and not branch.startswith("refs/"):
            targets.append(Target(_short(source), branch, remote, cwd, is_mapped))

    if not refspec_words:
        if push.head == _UNKNOWN and not tags_only:
            return [], switched
        if tags_only or not current or push_default == "nothing":
            return [], ""
        if push_default == "matching" or _git(cwd, "config", f"remote.{remote}.push"):
            return [], "push.default=matching 或 remote.<name>.push 的目標不推算"
        branch = mapped(current, explicit=False)
        add(current, branch, branch != current)
        return targets, ""

    unresolved = ""
    skip_tag = False
    for word in refspec_words:
        spec = word.value(push.variables)
        if skip_tag:
            skip_tag = False
            continue
        if spec is None:
            unresolved = f"refspec 無法靜態解析：{word.raw}"
            continue
        if spec == "tag":
            skip_tag = True
            continue
        spec = spec.lstrip("+")
        if push.head == _UNKNOWN and (spec in ("HEAD", "@") or spec.endswith(":HEAD")):
            unresolved = switched
            continue
        if ":" in spec:
            source, dest = spec.rsplit(":", 1)
            if source:  # `:branch` 是刪除
                add(source, current if dest == "HEAD" else dest)
        elif spec in ("HEAD", "@"):
            add(current, current)
        else:
            source = _short(spec)
            if source.startswith("refs/"):
                continue
            is_branch = _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{source}")
            if not is_branch and _git(
                cwd, "rev-parse", "--verify", "--quiet", f"refs/tags/{source}"
            ):
                continue
            branch = mapped(source, explicit=True)
            add(source, branch, branch != source)
    return targets, unresolved


# ── PR 狀態 ──────────────────────────────────────────────────────────


def has_remote(target: Target) -> bool:
    """remote 不存在時 push 本來就會失敗，沒有東西可查。URL 或路徑形式照查。"""
    if "/" in target.remote or ":" in target.remote:
        return True
    return push_urls(target.cwd, target.remote) != [target.remote]


def long_lived(cwd: str, remote: str) -> set[str]:
    names = set(_LONG_LIVED)
    names.update(re.split(r"[,\s]+", os.environ.get("PROTECT_PUSH_LONG_LIVED_BRANCHES", "")))
    head = _git(cwd, "symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD")
    if head.startswith(f"{remote}/"):
        names.add(head[len(remote) + 1 :])
    return names


def github_slug(url: str) -> str | None:
    """GitHub URL（含 SSH host alias）-> `owner/repo`；其他回 None。"""
    match = _SCHEME_URL.match(url)
    if match:
        scheme, host, owner, name = match.groups()
    else:
        match = _SCP_URL.match(url)
        if not match:
            return None
        scheme, (host, owner, name) = "ssh", match.groups()
    host = host.lower()
    if host not in _GITHUB_HOSTS and scheme == "ssh" and not host.startswith("-"):
        try:
            proc = subprocess.run(  # nosec B603 B607
                ["ssh", "-G", host],
                capture_output=True,
                text=True,
                timeout=_GH_TIMEOUT_SECS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        found = re.search(r"^hostname (\S+)$", proc.stdout, re.M)
        host = found.group(1).lower() if found else host
    return f"{owner}/{name}" if host in _GITHUB_HOSTS else None


def push_urls(cwd: str, remote: str) -> list[str]:
    """git 會推到 remote 的每一個 push url；remote 本身是 URL 時就是它。"""
    # `remote get-url` 看不到只用 `-c` 定義的 remote，所以再讀 config
    found = (
        _git(cwd, "remote", "get-url", "--push", "--all", remote)
        or _git(cwd, "config", "--get-all", f"remote.{remote}.pushurl")
        or _git(cwd, "config", "--get-all", f"remote.{remote}.url")
    )
    return found.splitlines() or [remote]


def _remote_slug(cwd: str, remote: str) -> str | None:
    return github_slug(push_urls(cwd, remote)[0])


def _base_slugs(cwd: str) -> list[str]:
    """fork 流程的 PR 開在別的 repo：`upstream` remote 與 `gh repo set-default` 指定的。"""
    slugs = [_remote_slug(cwd, "upstream")] if _git(cwd, "remote", "get-url", "upstream") else []
    for line in _git(cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$").splitlines():
        key, _, value = line.partition(" ")
        name = key.removeprefix("remote.").removesuffix(".gh-resolved")
        slugs.append(value if "/" in value else _remote_slug(cwd, name))
    return [slug for slug in slugs if slug]


def query_prs(target: Target, url: str) -> tuple[list[dict] | None, str]:
    """回傳 (head 是目標分支的 PR, 失敗原因)。"""
    if shutil.which("gh") is None:
        return None, "PATH 上找不到 gh"
    destination = github_slug(url)
    if destination is None:
        shown = re.sub(r"//[^@/]*@", "//", target.remote)
        return None, f"推送目的地 '{shown}' 不是 gh 查得到的 GitHub repo"
    owner = destination.split("/")[0].lower()
    # GH_REPO 會讓 gh 改查別的 repo
    env = {k: v for k, v in os.environ.items() if k != "GH_REPO"}
    found: list[dict] = []
    for slug in dict.fromkeys([destination, *_base_slugs(target.cwd)]):
        try:
            proc = subprocess.run(  # nosec B603 B607
                ["gh", "pr", "list", "--repo", slug, "--head", target.branch, "--state", "all",
                 "--limit", "20", "--json", "number,state,headRepositoryOwner"],
                capture_output=True, text=True, timeout=_GH_TIMEOUT_SECS, check=False,
                cwd=target.cwd, env=env,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return None, f"gh 逾時（{_GH_TIMEOUT_SECS} 秒）"
        except OSError as exc:
            return None, f"gh 無法執行：{exc}"
        if proc.returncode != 0:
            return None, f"gh 非零退出（{proc.returncode}）：{proc.stderr.strip()[:120]}"
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            return None, "gh 輸出不是合法 JSON"
        if not isinstance(data, list) or not all(isinstance(pr, dict) for pr in data):
            return None, "gh 輸出不是 PR 陣列"
        # 同名分支可能來自別人的 fork，只看推送目標那個 owner 的 PR
        found += [
            pr
            for pr in data
            if "headRepositoryOwner" not in pr
            or str((pr["headRepositoryOwner"] or {}).get("login", "")).lower() == owner
        ]
    return found, ""


def finished_prs(prs: list[dict]) -> list[dict]:
    """有已結束的 PR 且沒有任何 open PR 時，回傳那些已結束的 PR。"""
    if any(str(pr.get("state", "")).upper() == "OPEN" for pr in prs):
        return []
    return [pr for pr in prs if str(pr.get("state", "")).upper() in ("MERGED", "CLOSED")]


# ── 入口 ─────────────────────────────────────────────────────────────


def _block(lines: list[str]) -> int:
    print("\n".join(lines), file=sys.stderr)
    return 2


def _notice(reasons: list[str]) -> None:
    """放行但讓模型知道檢查沒做：exit 0 的 stderr 模型看不到。"""
    message = "[WARN] protect-push：這次 push 的 PR 狀態檢查沒有完成，已放行。" + "；".join(
        dict.fromkeys(reasons)
    )
    context = {"hookEventName": "PreToolUse", "additionalContext": message}
    print(json.dumps({"systemMessage": message, "hookSpecificOutput": context}, ensure_ascii=False))


def main() -> int:
    skip_all = os.environ.get(_SKIP_VAR) == "1"
    # 讀 bytes：文字模式依 locale 解碼，非 UTF-8 環境遇到中文指令會失敗而放行
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
        command = data["tool_input"]["command"]
        start = data.get("cwd") or os.getcwd()
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0
    if not isinstance(command, str) or "push" not in command:
        return 0
    skipped: list[str] = []
    try:
        pushes = find_pushes(command, str(start), skipped)
    except ValueError as exc:
        _notice([f"指令無法解析（{exc}）"])
        return 0
    checked: set[tuple[str, str, str]] = set()
    for push in pushes:
        targets, reason = push_targets(push)
        if reason:
            skipped.append(reason)
        for target in targets:
            if target.mapped and target.branch in _MAIN and target.source not in _MAIN:
                return _block(
                    [
                        f"BLOCKED: 這個 push 會把分支 '{target.source}' 推到 '{target.branch}'！",
                        "push.default=upstream 下會繞過 PR 流程："
                        f"該分支追蹤 {target.remote}/{target.branch}。",
                        "請分兩次執行：先解除 tracking，再推送。",
                        f"  git branch --unset-upstream {target.source}",
                        f"  git push -u {target.remote} {target.source}:{target.source}",
                    ]
                )
            if skip_all or push.skip or not has_remote(target):
                continue
            if target.branch in long_lived(target.cwd, target.remote):
                continue
            for url in push_urls(target.cwd, target.remote):
                key = (target.cwd, url, target.branch)
                if key in checked:
                    continue
                checked.add(key)
                prs, why = query_prs(target, url)
                if prs is None:
                    skipped.append(f"分支 '{target.branch}'：{why}")
                    continue
                finished = finished_prs(prs)
                if not finished:
                    continue
                numbers = ", ".join(f"#{pr.get('number')} ({pr.get('state')})" for pr in finished)
                return _block(
                    [
                        f"BLOCKED: 分支 '{target.branch}' 的 PR 已結束：{numbers}",
                        f"（repo：{target.cwd}）",
                        "",
                        "推上去的 commit 不會進入那個 PR，也不會到 main。",
                        "遠端分支若已刪除，這次 push 會把它重建回來，",
                        "而且不會有任何錯誤訊息。",
                        "請先確認真實狀態，再從最新的主分支開新分支重新套用修正：",
                        "  gh pr view <n> --json state,mergedAt",
                        "  git fetch origin",
                        "  git worktree add <path> -b <new-branch> origin/main",
                        "",
                        f"確定要推時，在指令前置 {_SKIP_VAR}=1 再執行。",
                    ]
                )
    if skipped:
        _notice(skipped)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - 非預期錯誤放行，但不可靜默
        _notice([f"非預期錯誤：{exc!r}"])
        sys.exit(0)
