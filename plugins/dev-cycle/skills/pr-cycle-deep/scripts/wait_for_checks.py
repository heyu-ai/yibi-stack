#!/usr/bin/env python3
"""wait_for_checks.py：等 PR 的 CI checks 跑完並回報結論（取代裸的 `gh pr checks --watch`）。

為什麼不直接 `gh pr checks <pr> --watch`：PR 剛推送時 checks 尚未註冊，gh（2.105.0 實測）
對「沒有任何 check」回 exit 1、stderr `no checks reported on the '<branch>' branch`，
與「有 check 失敗」同為 exit 1，呼叫端分不出來，只能誤判成 CI 失敗或放棄。

行為：
  1. 註冊階段：每 --interval 秒查一次 `gh pr checks --json name,bucket`，遇到
     「no checks reported」就繼續等，最久 --register-timeout 秒。
  2. 完成階段：已註冊的 checks 全部離開 pending，且連續兩次輪詢的 check 名單相同
     （避免只註冊了第一個 check 就被當成全部），才下結論；最久共 --timeout 秒。

退出碼：
  0 = 全部 check 為 pass／skipping
  1 = 有 check 為 fail／cancel
  2 = 無法下結論：逾時（含 checks 始終未註冊）、gh 其他錯誤、參數錯誤。
      絕不把「沒有任何 check」當成通過。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404
import sys
import time

_NO_CHECKS_MARKER = "no checks reported"
_OK_BUCKETS = {"pass", "skipping"}
_BAD_BUCKETS = {"fail", "cancel"}


def _query(pr: str, repo: str | None) -> tuple[str, list[dict] | None, str]:
    """回傳 (狀態, checks, 訊息)；狀態為 ok／none／error。"""
    cmd = ["gh", "pr", "checks", pr, "--json", "name,bucket"]
    if repo:
        cmd += ["--repo", repo]
    try:
        proc = subprocess.run(  # nosec B603 B607
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
            # gh 的錯誤訊息會在地化，比對 marker 前固定英文
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError) as e:
        return "error", None, f"gh 無法執行：{e}"
    # gh 以 exit 1（有 check 失敗）或 8（仍在跑）結束時 stdout 仍是合法 JSON，先看 stdout
    try:
        data = json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError:
        data = None
    if isinstance(data, list):
        return ("ok", data, "") if data else ("none", None, "")
    if _NO_CHECKS_MARKER in proc.stderr:
        return "none", None, ""
    return "error", None, proc.stderr.strip() or f"gh exit {proc.returncode}、無輸出"


def wait_for_checks(
    pr: str,
    repo: str | None,
    register_timeout: float,
    timeout: float,
    interval: float,
) -> tuple[int, str]:
    start = time.monotonic()
    prev_names: tuple[str, ...] | None = None
    ever_registered = False
    while True:
        elapsed = time.monotonic() - start
        status, checks, msg = _query(pr, repo)
        if status == "error":
            return 2, f"[FAIL] gh pr checks 失敗，不重試：{msg}"
        if status == "ok" and checks is not None:
            ever_registered = True
            buckets = [str(c.get("bucket", "unknown")) for c in checks]
            names = tuple(sorted(str(c.get("name", "?")) for c in checks))
            bad = [str(c.get("name", "?")) for c in checks if str(c.get("bucket")) in _BAD_BUCKETS]
            if bad and "pending" not in buckets:
                return 1, f"[FAIL] CI 失敗：{', '.join(bad)}"
            settled = all(b in _OK_BUCKETS | _BAD_BUCKETS for b in buckets)
            if settled and names == prev_names:
                return 0, f"[OK] {len(checks)} 個 check 全部通過"
            prev_names = names if settled else None
        else:
            prev_names = None
        if not ever_registered and elapsed >= register_timeout:
            return 2, (
                f"[FAIL] 等了 {register_timeout:g} 秒仍沒有任何 CI check 註冊；"
                "不能視為通過（可能是 workflow 沒觸發或 PR 沒有 CI），請人工確認"
            )
        if elapsed >= timeout:
            return 2, f"[FAIL] 等了 {timeout:g} 秒 CI 仍未完成，無法下結論（不視為通過）"
        time.sleep(interval)


def main() -> int:
    p = argparse.ArgumentParser(description="等 PR 的 CI checks 註冊並跑完")
    p.add_argument("--pr", required=True, help="PR 號碼、URL 或 branch")
    p.add_argument("--repo", default=None, help="OWNER/REPO（不帶則用 cwd 的 repo）")
    p.add_argument("--interval", type=float, default=10, help="輪詢間隔秒數")
    p.add_argument("--register-timeout", type=float, default=180, help="等 checks 註冊的上限秒數")
    p.add_argument("--timeout", type=float, default=1200, help="整體上限秒數")
    args = p.parse_args()
    if min(args.interval, args.register_timeout, args.timeout) < 0:
        print("[FAIL] 時間參數不可為負數", file=sys.stderr)
        return 2
    code, msg = wait_for_checks(
        args.pr, args.repo, args.register_timeout, args.timeout, args.interval
    )
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
