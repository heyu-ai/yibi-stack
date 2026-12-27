#!/usr/bin/env python3
"""檢查 Claude Code hook 有沒有用文字模式讀 stdin。

## 為什麼需要這支 lint

Claude Code 送給 hook 的 payload 是未跳脫的 UTF-8。`json.load(sys.stdin)` 依 locale 解碼，在
Big5、US-ASCII 等環境遇到中文會丟 UnicodeDecodeError；它是 ValueError 的子類別，會被處理錯誤
輸入的 except 吞掉。hook 於是放行，沒有任何訊息，防護等於不存在。一般測試也測不到，因為
`json.dumps` 預設把中文跳脫成 `\\uXXXX`。PR #734 先在一支 hook 發現，之後查出另外 13 支。

## 判準

- Python：`sys.stdin` 後面接的不是 `.buffer`、`.isatty`、`.fileno` 就報。
- shell：內嵌 Python 的 `sys.stdin` 同上；前面有 `export PYTHONUTF8=1` 就不報。只設
  PYTHONIOENCODING 不夠：Linux 連 `python3 -c` 的程式碼都依 locale 解讀，有中文註解就載入失敗。

掃描範圍是 `.claude/hooks/`、`plugins/*/hooks/`（不含 tests）與 `_EXTRA_HOOKS`。一般 CLI 腳本
不在範圍內：那裡解碼失敗會直接報錯，不會變成放行。

## 限制

不追 `from sys import stdin`、`input()`、`open(0)`，也不追 hook 呼叫的其他目錄的程式，
例如 `python -m tasks.mycelium` 的 hook 指令。

## 用法

    python3 scripts/lint_hook_stdin_text.py            # 掃全部 hook，只警告
    python3 scripts/lint_hook_stdin_text.py --fail     # 有發現時 exit 1
    python3 scripts/lint_hook_stdin_text.py <檔案>...   # 只看指定檔案

Exit code：0 = 沒有發現，或只警告；1 = `--fail` 且有發現；2 = 無法檢查（檔案讀不到、語法錯誤、
掃描範圍是空的）。
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 不在 hooks/ 目錄，但會被 install-hook.sh 裝到其他專案當 hook
_EXTRA_HOOKS = ("plugins/harness/skills/protect-push/protect-push.sh",)
_NOT_TEXT = {"buffer", "isatty", "fileno"}
_SHELL_READ = re.compile(rf"\bsys\.stdin\b(?!\.(?:{'|'.join(sorted(_NOT_TEXT))})\b)")
_SHELL_UTF8 = re.compile(r"^\s*export\s(?:.*\s)?PYTHONUTF8=1\b")


class CannotCheck(RuntimeError):
    """檔案無法檢查；不可當成通過。"""


def _check_python(source: str) -> list[int]:
    attributes = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Attribute)]
    allowed = {id(n.value) for n in attributes if n.attr in _NOT_TEXT}
    return sorted(
        n.lineno
        for n in attributes
        if n.attr == "stdin"
        and isinstance(n.value, ast.Name)
        and n.value.id == "sys"
        and id(n) not in allowed
    )


def _check_shell(source: str) -> list[int]:
    found = []
    for number, line in enumerate(source.splitlines(), 1):
        if _SHELL_UTF8.match(line):
            break
        if not line.lstrip().startswith("#") and _SHELL_READ.search(line):
            found.append(number)
    return found


def check_file(path: Path) -> list[int]:
    """回傳用文字模式讀 stdin 的行號。"""
    try:
        source = path.read_text(encoding="utf-8")
        if path.suffix == ".py" or re.match(r"#!.*python", source):
            return _check_python(source)
    except (OSError, UnicodeDecodeError) as e:
        raise CannotCheck(f"{path}：無法讀取（{e}）") from e
    except SyntaxError as e:
        raise CannotCheck(f"{path}：Python 語法錯誤（第 {e.lineno} 行）") from e
    return _check_shell(source)


def default_targets(root: Path) -> list[Path]:
    """本 repo 的 hook script：`.py`、`.sh`，以及有 shebang 的無副檔名檔案。"""
    found = set()
    for directory in [root / ".claude/hooks", *root.glob("plugins/*/hooks")]:
        for path in directory.rglob("*"):
            relative = path.relative_to(directory).parts
            if not path.is_file() or {"tests", "__pycache__"} & set(relative):
                continue
            if path.suffix in {".py", ".sh"} or (
                not path.suffix and path.read_bytes().startswith(b"#!")
            ):
                found.add(path)
    if not found:
        raise CannotCheck(f"{root}：找不到任何 hook，掃描範圍可能設錯了")
    return sorted(found | {root / extra for extra in _EXTRA_HOOKS})


def main() -> int:
    parser = argparse.ArgumentParser(description="檢查 hook 有沒有用文字模式讀 stdin")
    parser.add_argument("paths", nargs="*", type=Path, help="要檢查的檔案；省略時掃全部 hook")
    parser.add_argument("--fail", action="store_true", help="有發現時 exit 1（預設只警告）")
    args = parser.parse_args()

    level = "[FAIL]" if args.fail else "[WARN]"
    findings = 0
    try:
        for path in args.paths or default_targets(REPO_ROOT):
            shown = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
            for line in check_file(path):
                findings += 1
                print(f"{level} {shown}:{line}：用文字模式讀 stdin", file=sys.stderr)
    except CannotCheck as e:
        print(f"[FAIL] lint-hook-stdin-text：{e}", file=sys.stderr)
        return 2
    if findings:
        print(
            "非 UTF-8 環境遇到中文指令時會解碼失敗，hook 通常就放行。Python 請改用 "
            "`json.load(sys.stdin.buffer)`；shell 請在讀取之前加 `export PYTHONUTF8=1`。",
            file=sys.stderr,
        )
    return 1 if findings and args.fail else 0


if __name__ == "__main__":
    sys.exit(main())
