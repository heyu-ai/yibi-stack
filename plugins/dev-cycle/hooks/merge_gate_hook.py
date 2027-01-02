#!/usr/bin/env python3
"""辨識 Bash 工具要執行的合併指令，絕不執行輸入的 shell 程式。

這是防手滑，不是防蓄意繞過。只解析簡單、確定的寫法；有合併跡象卻看不懂的一律詢問，
不再為個別寫法補解析器。
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote, urlsplit

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/pr-cycle-deep/scripts"
sys.path.insert(0, str(SCRIPTS))

SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# 使用者的指令不可能含 NUL（main 會先擋掉），所以不會和輸入撞名。
TOPLEVEL = "\0toplevel"
# GH_REPO 可能被改過但無法確定時的值；含 $ 所以會被當成未知而詢問。
UNKNOWN_REPO = "$GH_REPO"
MERGE_HINT = re.compile(
    r"\bgh\b.*(\bmerge\b|mergePullRequest|enqueue|AutoMerge|graphql)", re.I | re.S
)
PREFIXES = {"if", "then", "do", "else", "elif", "while", "until", "!", "{", "}"}
OPENERS, CLOSERS = {"if", "while", "until", "for", "case"}, {"fi", "done", "esac"}
# 把參數當指令執行的工具。不解析它們的格式，裡面提到合併就詢問。
RUNNERS = {
    "mise",
    "direnv",
    "op",
    "find",
    "asdf",
    "rtk",
    "devbox",
    "nix",
    "watch",
    "flock",
    "unbuffer",
    "ssh",
    "parallel",
    "script",
    "uv",
}
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=")
SUBSTITUTION = re.compile(r"(?<!\\)(?:\$\(|`)")
# 只列會吃掉下一個參數的選項。
WRAPPERS = {
    "env": "-u --unset -C --chdir -S --split-string",
    "command": "",
    "nohup": "",
    "time": "-f --format -o --output",
    "timeout": "-k --kill-after -s --signal",
    "nice": "-n --adjustment",
    "sudo": "-u --user -g --group -h --host -p --prompt -C -D --chdir -T -r -t -U",
    "stdbuf": "-i -o -e --input --output --error",
    "caffeinate": "-t -w",
    "gtimeout": "-k --kill-after -s --signal",
    "exec": "-a",
    "builtin": "",
    "noglob": "",
    "nocorrect": "",
    "-": "",
    "setsid": "",
    "coproc": "",
    "arch": "-arch -e -d",
    "xargs": "-I -J -L -n -P -s -E -d -a --replace --max-args --max-procs",
}
VALUES = {
    "R": "repo",
    "b": "body",
    "F": "body-file",
    "t": "subject",
    "A": "author-email",
    "X": "method",
    "H": "header",
    "f": "raw-field",
    "q": "jq",
    "T": "template",
    "p": "preview",
}
LONG_VALUES = {*VALUES.values(), "match-head-commit", "field", "hostname", "input", "cache"}
REDIRECTS = ("<<<", "<<-", "<<", ">>", ">&", "<&", ">|", "<>", "&>>", "&>", "<", ">")


@dataclass
class Scope:
    cwd: Path | None
    repo: str | None = None
    # 同一個指令裡先前的字面值指派；一律整個換新，子 shell 才不會改到外層。
    vars: dict = field(default_factory=dict)
    # 合併前可能改變 PR head 的動作。刻意讓子 shell 共用同一個 list。
    changed: list = field(default_factory=list)


def expand(scope, word):
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: scope.vars.get(m[1] or m[2], m[0]), word)


def assign(scope, word):
    name, _, value = word.partition("=")
    value = expand(scope, value)
    scope.vars = {k: v for k, v in scope.vars.items() if k != name}
    if not dynamic(value):
        scope.vars[name] = value


def forget(scope, names):
    if "GH_REPO" in names:
        scope.repo = UNKNOWN_REPO
    scope.vars = {k: v for k, v in scope.vars.items() if k not in names}


def dynamic(value):
    return any(c in value for c in "$`*?[\0")


def directory(cwd, target):
    if target == TOPLEVEL:
        roots = [cwd, *cwd.parents] if cwd else []
        return next((root for root in roots if (root / ".git").exists()), None)
    if target in ("~", "$HOME", "${HOME}"):
        return Path.home()
    for prefix in ("~/", "$HOME/", "${HOME}/"):
        if target.startswith(prefix):
            target = str(Path.home() / target[len(prefix) :])
            break
    if not target or target == "-" or dynamic(target):
        return None
    path = Path(target)
    if not path.is_absolute():
        if cwd is None:
            return None
        path = cwd / path
    return path.resolve() if path.is_dir() else None


def options(args):
    """分開位置參數、旗標與選項值，保留短旗標群組中的附加值。"""
    words, flags = [], {}
    it = iter(args)
    for arg in it:
        if arg == "--":
            words.extend(it)
            break
        if arg.startswith("--"):
            key, equal, value = arg[2:].partition("=")
            flags[key] = value if equal or key not in LONG_VALUES else next(it, "")
        elif arg.startswith("-") and arg != "-":
            for i, key in enumerate(arg[1:], 2):
                if key in VALUES:
                    flags[VALUES[key]] = arg[i:].removeprefix("=") or next(it, "")
                    break
                flags[key] = ""
        else:
            words.append(arg)
    return words, flags


def readable_query(query):
    """查詢本文完整寫在指令裡才算讀得到；沒宣告的 $名稱視為沒展開的 shell 變數。"""
    declared = set(re.findall(r"\$(\w+)\s*:", query))
    used = set(re.findall(r"\$\{?(\w+)", query))
    return not (query.startswith(("@", "$")) or "$()" in query or "\0" in query or used - declared)


def graphql(flags, args, scope):
    text = " ".join(args)
    if re.search(
        "mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest|mergeBranch", text
    ):
        raise ValueError("無法確認 GraphQL 合併目標")
    if re.search("updatePullRequestBranch|createCommitOnBranch", text):
        scope.changed.append("GraphQL 分支寫入")
    queries = [m[1] for m in (re.search(r"(?:^|-[fF])query=(.*)", a, re.S) for a in args) if m]
    if "input" in flags or not all(map(readable_query, queries)):
        raise ValueError("讀不到完整的 GraphQL 查詢，無法確認是否為合併")


def api_target(words, flags, args, scope):
    """回傳 (repo, PR 編號)；不是合併回 None，無法判斷丟 ValueError。"""
    raw = words[1]
    url = urlsplit(raw) if "://" in raw else None
    path = url.path if url else re.split(r"[?#]", raw)[0]
    path = re.sub("/+", "/", unquote(path)).strip("/")
    path = path[len("api/v3/") :] if path.startswith("api/v3/") else path
    if re.fullmatch(r"(api/)?graphql", path, re.I):
        graphql(flags, args, scope)
        return None
    fields = {"raw-field", "field", "body-file", "input"} & flags.keys()
    method = flags.get("method", "").upper() or ("POST" if fields else "GET")
    if method != "GET" and re.search(r"/(update-branch|contents/|git/refs)", path):
        scope.changed.append("gh api 分支寫入")
    if method != "GET" and re.fullmatch(r"repos/[^/]+/[^/]+/merges", path):
        raise ValueError("無法確認分支合併 API 的內容")
    unclear = path.startswith("$") or (dynamic(method) and "merge" in path)
    if method != "PUT" and not (method != "GET" and unclear):
        return None
    if dynamic(path) or dynamic(method):
        raise ValueError("無法展開 API 路徑或方法")
    match = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/(\d+)/merge(?:-async)?", path, re.I)
    if not match:
        if "pulls/" in path.lower() and "merge" in path.lower():
            raise ValueError("無法辨識的合併 API 路徑")
        return None
    repo, number = match.groups()
    host = url.netloc if url and url.netloc != "api.github.com" else flags.get("hostname")
    if repo == "{owner}/{repo}":
        return None, number
    return (f"{host}/{repo}" if host else repo), number


def gh_target(args, scope, xargs):
    from merge_gate import PR_URL

    words, flags = options(args)
    if {"h", "help"} & flags.keys():
        return None
    repo = flags.get("repo", scope.repo)
    api = False
    if words[:2] == ["pr", "update-branch"]:
        scope.changed.append("gh pr update-branch")
        return None
    if words[:2] == ["pr", "merge"]:
        if "disable-auto" in flags:
            return None
        if "auto" in flags:
            raise ValueError("--auto 只能在啟用當下檢查，之後推送的 commit 仍會被自動合併")
        selector = words[2] if len(words) > 2 else None
        if len(words) > 3 or selector == "" or ("repo" in flags and not repo):
            raise ValueError("無法辨識 PR 參數")
    elif words[:1] == ["api"] and len(words) >= 2:
        target = api_target(words, flags, args, scope)
        if not target:
            return None
        api = True
        repo, selector = target
    else:
        return None
    if xargs or dynamic(selector or "") or dynamic(repo or ""):
        raise ValueError("無法確定合併的 PR 或儲存庫")
    if scope.cwd is None and not (
        "repo" in flags or (api and repo) or PR_URL.fullmatch(selector or "")
    ):
        raise ValueError("無法確定合併指令的工作目錄")
    return scope.cwd, selector, repo


def wrapper_options(name, args, local, results):
    values = WRAPPERS[name].split()
    while args and args[0].startswith("-"):
        opt = args.pop(0)
        if opt == "--":
            break
        if opt.startswith("--") or opt in values:
            key, _, value = opt.partition("=")
        else:
            # sudo -nu joe、env -Cdir、stdbuf -oL
            for i, letter in enumerate(opt[1:], 2):
                key = "-" + letter
                if key in values:
                    value = opt[i:]
                    break
            else:
                continue
        if key in values:
            value = value or (args.pop(0) if args else "")
            if name == "env" and key in ("-S", "--split-string"):
                results.append("無法確認 env -S 裡的指令")
            if key in ("--chdir", "-D") or (name == "env" and key == "-C"):
                local.cwd = directory(local.cwd, value)
    if name in ("timeout", "gtimeout") and args:
        args.pop(0)


def shell_invocation(args):
    """回傳 (-c 的指令, script 檔)；兩者都是 None 代表從 stdin 讀指令。"""
    it = iter(args)
    from_string = from_stdin = False
    for arg in it:
        if arg in ("--", "-"):
            arg = next(it, None)
            if arg is None:
                break
        elif arg in ("--version", "--help"):
            return None, arg
        elif arg.startswith("--"):
            if arg in ("--rcfile", "--init-file"):
                next(it, None)
            continue
        elif len(arg) > 1 and arg[0] in "-+":
            from_string |= arg[0] == "-" and "c" in arg
            from_stdin |= arg[0] == "-" and "s" in arg
            for letter in arg[1:]:
                if letter in "oO":
                    next(it, None)
            continue
        if from_string:
            return arg, None
        return None, None if from_stdin else arg
    return None, None


def unreadable_script(operand):
    """stdin、替換式或整個是變數：看不到要執行什麼。一般檔案路徑不在檢查範圍。"""
    return (
        operand is None
        or operand == "-"
        or operand.startswith("/dev/")
        or re.fullmatch(r"\$(\(\)|\{?\w+\}?)|\0.*", operand) is not None
    )


def git_action(args):
    it = iter(args)
    for arg in it:
        if arg in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            next(it, None)
        elif not arg.startswith("-"):
            if arg in ("commit", "push") or (arg == "subtree" and "push" in args):
                return f"git {arg}"
            return None
    return None


def command(words, scope, results):
    """處理一個 simple command。"""
    args = list(words)
    local = replace(scope)
    xargs = False
    while args:
        word = expand(local, args.pop(0))
        if word in PREFIXES:
            continue
        if word == "export":
            for arg in (expand(scope, a) for a in args):
                if "=" in arg:
                    assign(scope, arg)
                if arg.startswith("GH_REPO="):
                    scope.repo = arg[8:] or None
            return
        if ASSIGNMENT.match(word):
            if word.startswith("GH_REPO="):
                local.repo = word[8:] or None
            if not args:
                scope.repo = local.repo
                assign(scope, word)
            continue
        name = word.rsplit("/", 1)[-1]
        if name not in WRAPPERS:
            break
        xargs |= name == "xargs"
        wrapper_options(name, args, local, results)
    else:
        return

    args = [expand(local, a) for a in args]
    if name != "gh" and re.search(r"[$`\s\0]", word):
        looks_like_merge = ("pr" in args and "merge" in args) or (
            args[:1] == ["api"] and any("merge" in a for a in args)
        )
        if looks_like_merge or MERGE_HINT.search(word):
            results.append("指令名稱要執行時才知道，無法確認合併目標")
    if name in ("for", "read", "unset", "declare", "typeset", "local", "readonly"):
        forget(scope, {a.partition("=")[0] for a in args})
    elif name == "printf" and args[:1] == ["-v"]:
        forget(scope, set(args[1:2]))

    if name in ("cd", "pushd", "popd"):
        target = args[-1] if args else "~" if name == "cd" else "-"
        scope.cwd = None if name == "popd" else directory(scope.cwd, target)
    elif name in ("source", "."):
        if unreadable_script(args[0] if args else None):
            results.append("source 的內容看不到，無法確認是否合併")
        scope.vars, scope.repo = {}, UNKNOWN_REPO
    elif name == "eval":
        text = " ".join(args)
        if any(c in text for c in "$`\0"):
            results.append("eval 的內容要執行時才知道，無法確認是否合併")
        else:
            scan(text, scope, results)
        scope.vars = {}
        if "GH_REPO" in text:
            scope.repo = UNKNOWN_REPO
    elif name in SHELLS:
        source, script = shell_invocation(args)
        if source is not None:
            scan(source, local, results)
        elif unreadable_script(script):
            results.append("shell 從 stdin 或替換式讀指令，無法確認是否合併")
    elif name == "git":
        action = git_action(args)
        if action:
            scope.changed.append(action)
    elif name in RUNNERS:
        if MERGE_HINT.search(" ".join(args)):
            results.append(f"無法確認 {name} 裡面執行的指令")
    elif name == "gh":
        try:
            target = gh_target(args, local, xargs)
        except ValueError as exc:
            results.append(str(exc))
        else:
            if target:
                results.append(target)
                if local.changed:
                    results.append(
                        f"同一指令在合併前執行了 {local.changed[0]}，"
                        "檢查當下看到的版本可能不是要合併的版本。請分開執行"
                    )


def arithmetic_end(source, i):
    """source[i:] 以 (( 開頭；是算術式就回傳結束位置。含 gh 的一律照一般指令掃。"""
    depth = 0
    for j in range(i, len(source)):
        depth += {"(": 1, ")": -1}.get(source[j], 0)
        if depth == 0:
            body = source[i + 2 : j - 1]
            if source[j - 1] == ")" and "gh" not in body and "$(" not in body:
                return j + 1
            return None
    return None


def substitutions(body, scope, results):
    """沒加引號的 heredoc 內文，裡面的替換式會執行。"""
    i = 0
    while match := SUBSTITUTION.search(body, i):
        i = scan(body, replace(scope), results, match.end(), ")" if match[0] == "$(" else "`")


def scan(source, scope, results, i=0, stop=""):
    """遞迴讀取一層 shell。替換式保留動態值標記，子層目錄不外洩。"""
    words, docs, pending = [], [], []
    quote = redirect = previous = ""
    word = None
    quoted = False
    depth = 0
    tentative = set()

    def finish_word():
        nonlocal word, redirect, quoted
        if word is None:
            return
        if redirect in ("<<", "<<-"):
            docs.append((word, redirect == "<<-", quoted))
        elif not redirect:
            words.append(word)
        word, redirect, quoted = None, "", False

    while i <= len(source):
        c = source[i : i + 1]
        end = not c or (not quote and c == stop)
        if not quote and (end or c in " \t\r\n;&|()<>"):
            if not words and word is None and source.startswith("((", i):
                after = arithmetic_end(source, i)
                if after:
                    i = after
                    continue
            if source.startswith(("<(", ">("), i):
                finish_word()
                i = scan(source, replace(scope), results, i + 2, ")")
                redirect, word = "", "$()"
                continue
            op = next((op for op in REDIRECTS if source.startswith(op, i)), None)
            if op and word and word.isdigit():
                word = None
            finish_word()
            if op:
                redirect = op
                i += len(op)
                continue
            separator = next((s for s in ("&&", "||", "|&") if source.startswith(s, i)), c)
            i += len(separator) or 1
            if not end and c in " \t\r":
                continue
            if redirect:
                raise ValueError("重新導向缺少目標")
            separator = "|" if separator == "|&" else separator
            first = next(iter(words), "")
            depth += first in OPENERS
            command(words, scope, results)
            # 不一定會執行、或在子 shell 裡的指派，之後一律當成未知。
            persists = "export" in words or all(w in PREFIXES or ASSIGNMENT.match(w) for w in words)
            names = {m[1] for m in map(ASSIGNMENT.match, words) if m and persists}
            if depth > 0 or previous in ("||", "|", "&") or separator in ("|", "&"):
                forget(scope, names)
            elif previous == "&&":
                tentative |= names
            depth -= first in CLOSERS
            if words or separator != "\n":
                previous = separator
                if separator != "&&":
                    forget(scope, tentative)
                    tentative = set()
            pending.extend(docs)
            words, docs = [], []
            if c == "\n":
                for delimiter, strip, literal in pending:
                    body = []
                    while i < len(source):
                        line, _, rest = source[i:].partition("\n")
                        i = len(source) - len(rest)
                        if strip:
                            line = line.lstrip("\t")
                        if line == delimiter:
                            break
                        body.append(line)
                    else:
                        raise ValueError("heredoc 未結束")
                    if not literal:
                        substitutions("\n".join(body), scope, results)
                pending.clear()
            if end:
                if pending or c != stop:
                    raise ValueError("子指令或 heredoc 未結束")
                return i
            if c == "(":
                i = scan(source, replace(scope), results, i, ")")
            # 落單的右括號多半是 case 的樣式結尾，當成指令分隔即可。
            continue
        if not c:
            raise ValueError("引號未結束")
        if not quote and word is None and c == "#":
            i = source.find("\n", i)
            if i < 0:
                i = len(source)
            continue
        if c == "\\" and quote != "'":
            escaped = source[i + 1 : i + 2]
            if not escaped:
                raise ValueError("跳脫字元未結束")
            if escaped != "\n":
                if quote and escaped not in '"\\$`':
                    escaped = "\\" + escaped
                word = (word or "") + escaped
                quoted = True
            i += 2
            continue
        word = word or ""
        if not quote and source.startswith("$'", i):
            match = re.compile(r"((?:\\.|[^'\\])*)'", re.S).match(source, i + 2)
            if not match:
                raise ValueError("引號未結束")
            word += match[1]
            quoted = True
            i = match.end()
            continue
        if c in "'\"" and (not quote or c == quote):
            quote = "" if quote else c
            quoted = True
        elif quote != "'" and source.startswith("$((", i) and arithmetic_end(source, i + 1):
            word += "$()"
            i = arithmetic_end(source, i + 1)
            continue
        elif quote != "'" and (source.startswith("$(", i) or c == "`"):
            backtick = c == "`"
            start = i + (1 if backtick else 2)
            i = scan(source, replace(scope), results, start, "`" if backtick else ")")
            inner = source[start : i - 1].strip()
            word += TOPLEVEL if inner == "git rev-parse --show-toplevel" else "$()"
            continue
        else:
            word += c
        i += 1


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read())
        source = payload["tool_input"]["command"]
        if not isinstance(source, str) or "\0" in source:
            raise ValueError("Bash 指令格式錯誤")
        lowered = unquote(source).lower()
        if "gh" not in lowered or not any(k in lowered for k in ("merge", "enqueue", "graphql")):
            return
        import merge_gate

        merge_gate.start_budget()
        targets = []
        cwd = Path(payload["cwd"])
        scan(source, Scope(cwd), targets)
        decisions = [
            merge_gate.ask(item)
            if isinstance(item, str)
            else merge_gate.check(item[0] or cwd, *item[1:])
            for item in targets
        ]
        ask = any(decision for decision, _ in decisions)
        message = "\n".join(msg for _, msg in decisions if msg)
    except Exception as exc:
        ask = True
        message = (
            f"無法完成合併檢查（{type(exc).__name__}）：{str(exc)[:120]}。"
            "請確認後使用 --match-head-commit <head sha>。"
        )
    if message:
        output = {"hookEventName": "PreToolUse"}
        if ask:
            output.update(permissionDecision="ask", permissionDecisionReason=message)
        else:
            output["additionalContext"] = message
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
