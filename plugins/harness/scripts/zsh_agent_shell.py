#!/usr/bin/env python3
"""預覽、安裝、檢查或移除 Claude Code 專用的 zsh 設定。"""

import argparse
import difflib
import os
import secrets
import stat
import subprocess  # nosec B404
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SNIPPET = Path(__file__).resolve().parents[1] / "shell" / "claude-code-agent.zsh"
BEGIN = b"# >>> yibi-stack claude-code-agent >>>"
END = b"# <<< yibi-stack claude-code-agent <<<"
ADDED_LF = b"# yibi-stack: added preceding newline\n"


def split_block(data: bytes) -> tuple[bytes, bytes]:
    """只接受一對完整、順序正確的標記。"""
    if BEGIN not in data and END not in data:
        return data, b""
    before, _, rest = data.partition(BEGIN)
    body, _, after = rest.partition(END)
    if (
        data.count(BEGIN) != 1
        or data.count(END) != 1
        or END in before
        or (before and not before.endswith(b"\n"))
        or not body.startswith(b"\n")
        or not body.endswith(b"\n")
        or (after and not after.startswith(b"\n"))
    ):
        raise ValueError("設定區塊標記不完整、重複或順序錯誤")
    if body.startswith(b"\n" + ADDED_LF) and not after.removeprefix(b"\n"):
        before = before.removesuffix(b"\n")
    return before + after.removeprefix(b"\n"), body


def block_body(data: bytes) -> bytes:
    extra = ADDED_LF if data and not data.endswith(b"\n") else b""
    return b"\n" + extra + SNIPPET.read_bytes()


# 在載入設定後先讀取選項，避免 emulate 重設待測值。
PROBE = r"""
(( ${+aliases} && ${+options} )) || exit 2
() {
    emulate -L zsh
    setopt extendedglob
    local name flag result=$1 interactive
    for name in cp mv; do
        interactive=off
        for flag in ${(Q)${(z)aliases[$name]}}; do
            if [[ $flag == -- ]]; then break; fi
            if [[ $flag == --interactive || $flag == -[[:alpha:]]#i[[:alpha:]]# ]]; then
                interactive=on
                break
            fi
        done
        result+=" $interactive"
    done
    builtin printf '\n%s %s\n' "$2" "$result"
} "$options[nomatch]" "$1"
"""


def effective(home: str) -> bool:
    """照快照的做法：login shell 載入 ~/.zshrc 後讀取選項與別名。"""
    sentinel = secrets.token_hex(16)
    result = subprocess.run(  # nosec B603 B607
        ["zsh", "-lc", 'source "$HOME/.zshrc" </dev/null\n' + PROBE, "zsh", sentinel],
        env={**os.environ, "CLAUDECODE": "1", "HOME": home},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
        check=True,
    )
    prefix = sentinel.encode() + b" "
    rows = [
        line[len(prefix) :].split()
        for line in result.stdout.splitlines()
        if line.startswith(prefix)
    ]
    if len(rows) != 1 or len(rows[0]) != 3 or set(rows[0]) - {b"on", b"off"}:
        raise ValueError("無法確認 zsh 選項與別名")
    return rows[0] == [b"off"] * 3


def replace(path: Path, original: bytes, updated: bytes, mode: int) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f"{path.name}.{stamp}.", suffix=".bak", delete=False
    ) as backup:
        backup.write(original)
    print(f"備份：{backup.name}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(updated)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check")
    for name in ("install", "remove"):
        commands.add_parser(name).add_argument("--apply", action="store_true", help="備份後寫入")
    args = parser.parse_args()
    # Claude Code 2.1.358 建快照時讀 ~/.zshrc，不看 $ZDOTDIR（實測）
    home = os.environ.get("HOME")
    if not home:
        raise ValueError("未設定 HOME")
    path = (Path(home) / ".zshrc").resolve(strict=True)
    mode = path.stat().st_mode
    if not stat.S_ISREG(mode) or not mode & 0o444:
        raise ValueError(f"不是可讀的一般檔案：{path}")
    original = path.read_bytes()
    base, body = split_block(original)
    if args.action == "check":
        active = effective(home)
        if body and body == block_body(base) and active:
            print("已安裝最新版設定且已生效")
            return 0
        print("尚未安裝、設定過期或未生效")
        return 1

    updated = base
    if args.action == "install":
        separator = b"\n" if base and not base.endswith(b"\n") else b""
        updated += separator + BEGIN + block_body(base) + END + b"\n"
    if updated == original:
        print("無須變更，未寫入檔案")
    elif args.apply:
        replace(path, original, updated, stat.S_IMODE(mode))
    else:
        label = os.fsencode(path)
        for line in difflib.diff_bytes(
            difflib.unified_diff, original.splitlines(True), updated.splitlines(True), label, label
        ):
            sys.stdout.buffer.write(line)
            if not line.endswith(b"\n"):
                sys.stdout.buffer.write(b"\n\\ No newline at end of file\n")
        print("僅預覽，未寫入檔案。加上 --apply 才會寫入。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"無法完成操作：{exc}", file=sys.stderr)
        sys.exit(2)
