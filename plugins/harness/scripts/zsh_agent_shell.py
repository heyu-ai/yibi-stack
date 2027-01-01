#!/usr/bin/env python3
"""預覽、安裝、檢查或移除 Claude Code 專用的 zsh 設定。"""

import argparse
import contextlib
import difflib
import hashlib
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


def digest(body: bytes) -> bytes:
    return hashlib.sha256(body).hexdigest()[:16].encode()


def split_block(data: bytes) -> tuple[bytes, bytes, bool]:
    """回傳區塊以外的內容、區塊本文，以及本文是否被改過（與標記上的雜湊不符）。"""
    if BEGIN not in data and END not in data:
        return data, b"", False
    before, _, rest = data.partition(BEGIN)
    body, _, after = rest.partition(END)
    stamp, newline, body = body.partition(b"\n")
    body = newline + body
    if (
        data.count(BEGIN) != 1
        or data.count(END) != 1
        or END in before
        or (before and not before.endswith(b"\n"))
        or not newline
        or not body.endswith(b"\n")
        or (after and not after.startswith(b"\n"))
    ):
        raise ValueError("設定區塊標記不完整、重複或順序錯誤")
    edited = stamp != b" sha256=" + digest(body)
    if body.startswith(b"\n" + ADDED_LF) and not after.removeprefix(b"\n"):
        before = before.removesuffix(b"\n")
    return before + after.removeprefix(b"\n"), body, edited


def block_body(data: bytes) -> bytes:
    extra = ADDED_LF if data and not data.endswith(b"\n") else b""
    return b"\n" + extra + SNIPPET.read_bytes()


# 看實際行為而不是別名字串：函式、別名鏈、/bin/cp -i 都要抓得到。
# stdin 是 /dev/null，和 Bash tool 一樣沒有人回答覆寫詢問。
PROBE = r"""
(( ${+options} )) || exit 2
cd -q -- "$2" || exit 2
eval 'cp cp-src cp-dst' </dev/null >/dev/null 2>&1 || :
eval 'mv mv-src mv-dst' </dev/null >/dev/null 2>&1 || :
builtin printf '\n%s %s\n' "$1" "$options[nomatch]"
"""


def effective(home: str) -> bool:
    """照快照的做法：非互動的 login shell 載入 ~/.zshrc，再實際覆寫暫存檔。"""
    sentinel = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in ("cp", "mv"):
            (work / f"{name}-src").write_bytes(b"new content")
            (work / f"{name}-dst").write_bytes(b"old")
        result = subprocess.run(  # nosec B603 B607
            ["zsh", "-lc", 'source "$HOME/.zshrc" </dev/null\n' + PROBE, "zsh", sentinel, tmp],
            env={**os.environ, "CLAUDECODE": "1", "HOME": home},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=True,
        )
        copied = (work / "cp-dst").read_bytes() == b"new content"
        moved = (work / "mv-dst").read_bytes() == b"new content" and not (work / "mv-src").exists()
    prefix = sentinel.encode() + b" "
    rows = [line[len(prefix) :] for line in result.stdout.splitlines() if line.startswith(prefix)]
    if len(rows) != 1 or rows[0] not in (b"on", b"off"):
        raise ValueError("無法確認 zsh 的實際行為")
    if not (copied and moved):
        print("cp 或 mv 覆寫既有檔仍會失敗（函式、別名鏈或後面的設定仍帶 -i？）")
    if rows[0] == b"on":
        print("nomatch 仍開著")
    return copied and moved and rows[0] == b"off"


def replace(path: Path, original: bytes, updated: bytes, mode: int) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f"{path.name}.{stamp}.", suffix=".bak", delete=False
    ) as backup:
        try:
            backup.write(original)
            backup.flush()
        except OSError:
            os.unlink(backup.name)
            # 關檔時會再 flush 一次緩衝區；忽略，原始錯誤照常丟出
            with contextlib.suppress(OSError):
                backup.close()
            raise
    print(f"備份：{backup.name}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(updated)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            if path.read_bytes() != original:
                raise ValueError(f"{path} 在處理期間被改過，未寫入；請重跑")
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
    base, body, edited = split_block(original)
    if args.action == "check":
        active = effective(home)
        if edited:
            print("區塊內容與安裝時不同（被改過）")
        if body and not edited and body == block_body(base) and active:
            print("已安裝最新版設定且已生效")
            return 0
        print("尚未安裝、設定過期或未生效")
        return 1

    if edited:
        raise ValueError(
            "區塊內容與安裝時寫入的不同，改寫會刪掉你的修改。"
            "請把自己加的行移到區塊外，再手動刪除整個區塊（含兩行標記）後重跑"
        )
    updated = base
    if args.action == "install":
        separator = b"\n" if base and not base.endswith(b"\n") else b""
        new = block_body(base)
        updated += separator + BEGIN + b" sha256=" + digest(new) + new + END + b"\n"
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
