#!/usr/bin/env python3
"""檢查 Claude Code hook 擋下指令（exit 2）時，理由有沒有印到 stderr。

## 為什麼需要這支 lint

hook 以 exit 2 擋下指令時，Claude Code 只把 stderr 交給 agent。理由印在 stdout 的話，agent
只看到「No stderr output」，不知道被誰擋、為什麼擋（探針：Claude Code 2.1.296）。hook 確實有擋，
自己的測試也會過，所以沒有人發現。這類 bug 修了三次：PR #539、#722、#736。

## 判準

- Python：檔案裡有 exit 2（`sys.exit(2)`、`raise SystemExit(2)`、`return 2`）時，印到 stdout 的
  `print` / `sys.stdout.write` 都報。兩種例外：同一區塊有相同內容印到 stderr；印的是
  `json.dumps(...)`（stdout 上的 hook JSON 輸出是正規做法）。
- shell：從 `exit 2` 往上看同一縮排區塊，沒有把 stdout 導走的 `echo` / `printf` / `cat` 都報。

掃描範圍是 `.claude/hooks/`、`plugins/*/hooks/`（不含 tests）與 `_EXTRA_HOOKS`。不能改成「所有含
exit 2 的檔案」：一般 CLI 腳本把 2 當成自己的結束碼，stdout 對它們沒有這個限制。

## 限制

- 只看直接印出理由的敘述。shell 裡以指令替換或子程序輸出的內容不追，例如 `pre-commit.sh` 的
  markdownlint 明細仍走 stdout（issue #716）。
- shell 靠縮排判斷區塊，不是完整的 parser；exit 2 寫成變數（`exit "$RC"`）時認不得。
- 只認字面的 exit 2。settings.json 以 `|| exit 2` 包裝時 exit 1 也會擋下，但目前沒有 hook
  走這條路徑。

## 用法

    python3 scripts/lint_hook_block_stderr.py            # 掃全部 hook，只警告
    python3 scripts/lint_hook_block_stderr.py --fail     # 有發現時 exit 1
    python3 scripts/lint_hook_block_stderr.py <檔案>...   # 只看指定檔案

Exit code：0 = 沒有發現，或只警告；1 = `--fail` 且有發現；2 = 無法檢查（檔案讀不到、語法錯誤、
掃描範圍是空的）。
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[1]

# 不在 hooks/ 目錄、也不在本 repo 註冊，但會被 install-hook.sh 裝到其他專案當 hook 的檔案。
# 同目錄的 parse_git_dir.py 刻意不列：它的 exit 2 與 stdout 都是給 protect-push.sh 讀的。
_EXTRA_HOOKS = ("plugins/harness/skills/protect-push/protect-push.sh",)

_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
_SEGMENT = re.compile(r";|&&|\|\|")
# 指令前面可以出現的東西：函式定義、保留字、左大括號
_LEADING = re.compile(r"^\s*(?:(?:\w+\s*\(\)\s*)?\{(?=\s)|(?:do|then|else|if|elif|while|!)\b|\s)*")
# 把 stdout 導走。`2>`、`2>&1` 不算：stdout 還是 stdout。
_GROUP_END = re.compile(r"(?:\}|done|fi|esac)(?:\s|$)")
_STDOUT_REDIRECT = re.compile(r"(?<![\d&])1?>(?!&1)|&>")


class Finding(NamedTuple):
    path: Path
    line: int


class _Segment(NamedTuple):
    line: int
    indent: int
    index: int  # 在該邏輯行中的次序
    text: str


class CannotCheck(RuntimeError):
    """檔案無法檢查；不可當成通過。"""


# ── Python ───────────────────────────────────────────────────────────


def _is_attr(node: ast.AST | None, module: str, name: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == name
        and isinstance(node.value, ast.Name)
        and node.value.id == module
    )


def _is_two(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == 2


def _is_exit_2(node: ast.AST) -> bool:
    if isinstance(node, ast.Return):
        return _is_two(node.value)
    if not isinstance(node, ast.Call) or not node.args or not _is_two(node.args[0]):
        return False
    func = node.func
    return _is_attr(func, "sys", "exit") or (
        isinstance(func, ast.Name) and func.id in {"exit", "SystemExit"}
    )


def _printed(stmt: ast.stmt) -> tuple[str, str] | None:
    """敘述若是輸出，回傳（"stdout" 或 "stderr"，內容）；其他敘述回傳 None。"""
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return None
    call = stmt.value
    content = ast.dump(ast.Tuple(elts=call.args))
    if isinstance(call.func, ast.Name) and call.func.id == "print":
        target = next((k.value for k in call.keywords if k.arg == "file"), None)
        if target is None or _is_attr(target, "sys", "stdout"):
            return "stdout", content
        return ("stderr", content) if _is_attr(target, "sys", "stderr") else None
    if isinstance(call.func, ast.Attribute) and call.func.attr == "write":
        for stream in ("stdout", "stderr"):
            if _is_attr(call.func.value, "sys", stream):
                return stream, content
    return None


def _is_json_output(stmt: ast.stmt) -> bool:
    args = (
        stmt.value.args if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) else []
    )
    return (
        len(args) == 1 and isinstance(args[0], ast.Call) and _is_attr(args[0].func, "json", "dumps")
    )


def _blocks(tree: ast.AST) -> Iterator[list[ast.stmt]]:
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            value = getattr(node, field, None)
            if isinstance(value, list):
                yield value


def _check_python(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for block in _blocks(tree):
        outputs = [(stmt, out) for stmt in block if (out := _printed(stmt))]
        on_stderr = {content for _, (stream, content) in outputs if stream == "stderr"}
        lines += [
            stmt.lineno
            for stmt, (stream, content) in outputs
            if stream == "stdout" and content not in on_stderr and not _is_json_output(stmt)
        ]
    return sorted(lines)


# ── shell ────────────────────────────────────────────────────────────


def _logical_lines(text: str) -> Iterator[tuple[int, str]]:
    """逐一產生（起始行號，內容）：跨行的引號與 `\\` 續行合併成一行，註解與 heredoc 內文去掉，
    引號內的字元換成 `_`，讓後續比對不會看到字串裡的 `>`、`;`、`exit 2`。"""
    buf: list[str] = []
    quote = ""
    heredocs: list[str] = []
    line = start = 1
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'" and i + 1 < len(text):
            line += text[i + 1] == "\n"
            buf.append("_" if quote else " ")
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ""
            else:
                buf.append("_")
            line += c == "\n"
        elif c in "'\"":
            quote = c
        elif c == "#" and (not buf or buf[-1].isspace() or buf[-1] == ";"):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif c == "\n":
            yield start, "".join(buf)
            buf = []
            line += 1
            i += 1
            while heredocs:
                end = text.find("\n", i)
                body = text[i:] if end < 0 else text[i:end]
                i = len(text) if end < 0 else end + 1
                line += 1
                if body.strip() == heredocs[0] or i >= len(text):
                    heredocs.pop(0)
            start = line
            continue
        else:
            if (m := _HEREDOC.match(text, i)) and text[i - 1] != "<":
                heredocs.append(m.group(2))
                buf.append("_")
                i = m.end()
                continue
            buf.append(c)
        i += 1
    if buf:
        yield start, "".join(buf)


def _segments(text: str) -> list[_Segment]:
    result = []
    for line, content in _logical_lines(text):
        indent = len(content) - len(content.lstrip())
        parts = [_LEADING.sub("", part).strip() for part in _SEGMENT.split(content)]
        # 只有保留字的行（例如 `else`）留一個空片段：往上走訪時要靠它的縮排認出區塊邊界
        kept = [p for p in parts if p] or ([""] if content.strip() else [])
        result += [_Segment(line, indent, i, p) for i, p in enumerate(kept)]
    return result


def _is_shell_exit_2(segment: _Segment) -> bool:
    return re.fullmatch(r"exit\s+2", segment.text) is not None


def _prints_to_stdout(segment: _Segment) -> bool:
    return (
        re.match(r"(?:echo|printf|cat)(?:\s|$)", segment.text) is not None
        and "|" not in segment.text
        and not _STDOUT_REDIRECT.search(segment.text)
    )


def _redirects_group(segment: _Segment) -> bool:
    return bool(_GROUP_END.match(segment.text) and _STDOUT_REDIRECT.search(segment.text))


def _check_shell(text: str) -> list[int]:
    segments = _segments(text)
    lines: set[int] = set()
    for pos, blocker in enumerate(segments):
        if not _is_shell_exit_2(blocker):
            continue
        group: _Segment | None = None  # 整組導走 stdout 的 `} >&2`、`done >&2`
        for seg in reversed(segments[:pos]):
            same_line = seg.line == blocker.line
            # `x || { echo ...; exit 2; }`：exit 與理由同一行時，上面的行不屬於這個區塊
            if not same_line and (blocker.index > 0 or seg.indent < blocker.indent):
                break
            if group and (seg.line == group.line or seg.indent > group.indent):
                continue
            group = seg if _redirects_group(seg) else None
            if _prints_to_stdout(seg):
                lines.add(seg.line)
    return sorted(lines)


# ── 入口 ─────────────────────────────────────────────────────────────


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise CannotCheck(f"{path}：無法讀取（{e}）") from e


def _parse(path: Path, text: str) -> ast.AST:
    try:
        return ast.parse(text)
    except SyntaxError as e:
        raise CannotCheck(f"{path}：Python 語法錯誤（第 {e.lineno} 行）") from e


def _is_python(path: Path, text: str) -> bool:
    return path.suffix == ".py" or "python" in text.partition("\n")[0]


def can_block(path: Path) -> bool:
    """檔案裡有沒有 exit 2。"""
    text = _read(path)
    if _is_python(path, text):
        return any(_is_exit_2(node) for node in ast.walk(_parse(path, text)))
    return any(_is_shell_exit_2(segment) for segment in _segments(text))


def check_file(path: Path) -> list[Finding]:
    if not can_block(path):
        return []
    text = _read(path)
    lines = _check_python(_parse(path, text)) if _is_python(path, text) else _check_shell(text)
    return [Finding(path, line) for line in lines]


def default_targets(root: Path) -> list[Path]:
    """本 repo 的 hook script：`.py`、`.sh`，以及有 shebang 的無副檔名檔案。"""
    found = {root / extra for extra in _EXTRA_HOOKS}
    for directory in [root / ".claude/hooks", *root.glob("plugins/*/hooks")]:
        for path in directory.rglob("*"):
            relative = path.relative_to(directory).parts
            if not path.is_file() or {"tests", "__pycache__"} & set(relative):
                continue
            if path.suffix in {".py", ".sh"} or (
                not path.suffix and path.read_bytes().startswith(b"#!")
            ):
                found.add(path)
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser(description="檢查 hook 擋下指令時，理由有沒有印到 stderr")
    parser.add_argument("paths", nargs="*", type=Path, help="要檢查的檔案；省略時掃全部 hook")
    parser.add_argument("--fail", action="store_true", help="有發現時 exit 1（預設只警告）")
    args = parser.parse_args()

    targets = args.paths or default_targets(REPO_ROOT)
    try:
        findings = [f for path in targets for f in check_file(path)]
        if not args.paths and not any(can_block(path) for path in targets):
            raise CannotCheck("掃描範圍內沒有任何會擋指令的 hook，範圍可能設錯了")
    except CannotCheck as e:
        print(f"[FAIL] lint-hook-block-stderr：{e}", file=sys.stderr)
        return 2

    level = "[FAIL]" if args.fail else "[WARN]"
    for path, line in findings:
        shown = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
        print(f"{level} {shown}:{line}：擋下指令的理由印到 stdout，agent 看不到", file=sys.stderr)
    if findings:
        print(
            "hook 以 exit 2 擋下指令時，Claude Code 只把 stderr 交給 agent。"
            "shell 請加 `>&2`，Python 請加 `file=sys.stderr`。",
            file=sys.stderr,
        )
    return 1 if findings and args.fail else 0


if __name__ == "__main__":
    sys.exit(main())
