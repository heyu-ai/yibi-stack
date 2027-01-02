#!/usr/bin/env python3
"""PR 認領：避免兩個 session 無聲地對同一個 PR 跑 pr-cycle-deep。

認領寫在 PR 留言裡，其他 session、worktree、機器都看得到。用留言而不用 label：label 帶不了
session／head／時間；放 PR body 會和 Review Contract 的編輯互相覆蓋。

防「先查再寫」競爭：先貼自己的認領，再重讀一次；有效認領中留言 id 最小者勝（id 由 GitHub
依寫入順序配發），輸家把自己的那則標為 released。取代別人的認領（過期或 take-over）一律在
新認領的 ``supersedes`` 記下被取代的 id，不改寫別人的留言，舊持有者之後刷新時間也搶不回。

同一 session（``PR_CLAIM_SESSION``，否則是 ``CLAUDE_CODE_SESSION_ID`` 與 ``CODEX_THREAD_ID`` 的
組合）或同一個 checkout（該 worktree git dir 內的隨機 token）視為本人。本人的認領被取代或釋出、
而之後出現別人的認領時，要重新 acquire 才能繼續。

用法：pr_claim.py {acquire,verify,take-over,release,status} --pr N [--repo o/r] [--same-head]
Exit 0：可繼續。2：查詢／寫入失敗。3：--same-head 不成立。4：別的 session 持有認領。
停用：PR_CLAIM_DISABLE=1。過期時間：PR_CLAIM_TTL_HOURS（預設 6）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess  # nosec B404
import sys
import uuid

# timezone.utc 而不是 datetime.UTC：macOS 的 /usr/bin/python3 是 3.9。
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

MARKER = re.compile(r"<!-- pr-claim:(\{.*\}) -->")
# author_association 只是便宜的前置過濾（不代表有寫入權）；是否採信以 permission API 為準。
# CONTRIBUTOR 要收：成員身分不公開時，有寫入權的人也可能顯示成 CONTRIBUTOR。
COMMENTS_JQ = (
    '.[] | select((.author_association | IN("OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR")) '
    'and ((.body // "") | contains("<!-- pr-claim:"))) '
    "| {id, body, updated_at, login: .user.login}"
)
WRITERS = ("admin", "maintain", "write")
# 留言欄位會印進 agent 看得到的訊息：只收固定字元集與長度，其他整則丟棄。
UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")
FIELDS = {
    "session": re.compile(r"[A-Za-z0-9._:-]{1,128}"),
    "checkout": re.compile(r"[A-Za-z0-9._:-]{1,64}"),
    "worktree": re.compile(r"[A-Za-z0-9._:-]{1,64}"),
    "head": re.compile(r"[0-9a-f]{40}"),
}
REFRESH_AFTER = timedelta(minutes=10)


class ClaimError(RuntimeError):
    code = 2


class HeadMoved(ClaimError):
    code = 3


class ClaimBlocked(ClaimError):
    code = 4


def _command(root: Path, *args: str, payload: dict[str, Any] | None = None) -> str:
    result = subprocess.run(  # nosec B603
        list(args),
        cwd=root,
        input=None if payload is None else json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise ClaimError(
            f"{' '.join(args[:2])} 失敗：{result.stderr.strip()}"
            "（認領狀態不明；確定要略過時設 PR_CLAIM_DISABLE=1）"
        )
    return result.stdout.strip()


def _checkout_token(root: Path) -> str:
    """每個 worktree 一個隨機 token；不把主機名稱或本機路徑貼到 PR 上。"""
    path = Path(_command(root, "git", "rev-parse", "--absolute-git-dir")) / "pr-claim-checkout"
    try:
        token = path.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        token = ""
    if not FIELDS["checkout"].fullmatch(token):  # 不存在、空檔或損毀都重寫
        token = uuid.uuid4().hex
        path.write_text(token, encoding="ascii")
    return token


def _session() -> str | None:
    # Claude 裡啟動的 Codex 會繼承 CLAUDE_CODE_SESSION_ID，所以兩個 id 要一起比。
    inherited = (os.environ.get(name) for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"))
    value = os.environ.get("PR_CLAIM_SESSION") or ":".join(filter(None, inherited)) or None
    return None if value is None else _token(value, 128)


def _token(value: str, limit: int) -> str:
    """寫入前正規化成 FIELDS 收得下的形式，自己的認領才不會被自己丟掉。"""
    return UNSAFE.sub("_", value)[:limit]


def _valid(data: Any) -> dict[str, Any] | None:
    """只留下格式正確的已知欄位；任何一欄不合就整則不採信。"""
    if not isinstance(data, dict) or "checkout" not in data or "head" not in data:
        return None
    claim: dict[str, Any] = {}
    for key, pattern in FIELDS.items():
        value = data.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return None
        claim[key] = value
    supersedes = data.get("supersedes", [])
    released = data.get("released", False)
    rejected = data.get("rejected", False)
    reason = data.get("reason", "")
    if (
        not isinstance(supersedes, list)
        or not all(type(number) is int for number in supersedes)
        or type(released) is not bool
        or type(rejected) is not bool
        or not isinstance(reason, str)
    ):
        return None
    flags = {"released": released, "rejected": rejected}
    return {**claim, **flags, "supersedes": supersedes, "reason": reason[:500]}


def _ttl() -> timedelta:
    return timedelta(hours=float(os.environ.get("PR_CLAIM_TTL_HOURS") or 6))


def _age(claim: dict[str, Any]) -> timedelta:
    updated = datetime.fromisoformat(claim["updated_at"].replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - updated  # noqa: UP017


def _safe(value: object) -> str:
    return "".join(char if char.isprintable() else "?" for char in str(value))[:128]


def _describe(claim: dict[str, Any]) -> str:
    return (
        f"session={_safe(claim.get('session') or '無')} "
        f"worktree={_safe(claim.get('worktree') or '?')} head={_safe(claim.get('head'))[:10]} "
        f"最後活動={_safe(claim['updated_at'])}（留言 {int(claim['id'])}）"
    )


class Claims:
    def __init__(self, root: Path, url: str, head: str) -> None:
        parsed = urlsplit(url)
        owner, repo, _, number = parsed.path.strip("/").split("/")
        self.root, self.head, self.pr = root, head, number
        self.api = ("gh", "api", "--hostname", parsed.netloc)
        self.repo = f"repos/{owner}/{repo}"
        self.host_repo = f"{parsed.netloc}/{owner}/{repo}"
        self.writers: dict[str, bool | ClaimError] = {}
        self.issue = f"repos/{owner}/{repo}/issues/{number}/comments"
        self.comment = f"repos/{owner}/{repo}/issues/comments"
        self.session = _session()
        self.checkout = _checkout_token(root)

    def command(self, action: str) -> str:
        """印給 agent 照貼的指令：腳本與 checkout 都用絕對路徑，在哪個目錄跑都一樣。"""
        argv = ["python3", str(Path(__file__).resolve()), action, "--pr", self.pr]
        argv += ["--repo-root", str(self.root), "--repo", self.host_repo]
        text = " ".join(shlex.quote(part) for part in argv)
        return f"{text} --reason '<原因>'" if action == "take-over" else text

    def can_write(self, login: str) -> bool:
        """查詢失敗拋 ClaimError：查不到權限時不可當成信任，也不可當成沒有認領。"""
        if login not in self.writers:
            path = f"{self.repo}/collaborators/{quote(login, safe='')}/permission"
            try:
                data = json.loads(_command(self.root, *self.api, path))
                granted = (data.get("permission"), data.get("role_name"))
                self.writers[login] = any(value in WRITERS for value in granted)
            except ClaimError as exc:
                self.writers[login] = exc
        answer = self.writers[login]
        if isinstance(answer, ClaimError):
            raise answer
        return answer

    def read(self, *, strict: bool = True) -> list[dict[str, Any]]:
        """讀出可採信的認領。權限查不到的認領標 verified=False：strict 時若仍有效就報錯；
        take-over／release／status 用 strict=False，補救路徑不會跟著失效。"""
        out = _command(self.root, *self.api, "--paginate", self.issue, "--jq", COMMENTS_JQ)
        claims, failure = [], None
        # 只能用 "\n" 切：JSON 字串裡的 U+0085／U+2028 不跳脫，splitlines() 會把一筆拆壞。
        for line in out.split("\n"):
            if not line:
                continue
            item = json.loads(line)
            found = MARKER.search(item.get("body") or "")
            if not found:
                continue
            try:
                data = _valid(json.loads(found.group(1)))
            except (ValueError, RecursionError):
                continue
            if data is None:
                print(
                    f"[WARN] pr-claim：留言 {int(item['id'])} 的認領欄位格式不符，不採信",
                    file=sys.stderr,
                )
                continue
            login = item.get("login")
            if not login:
                continue
            verified = True
            try:
                if not self.can_write(login):
                    continue
            except ClaimError as exc:
                verified, failure = False, exc
                print(f"[WARN] pr-claim：留言 {int(item['id'])} 的作者權限查不到", file=sys.stderr)
            claim = {**data, "id": item["id"], "updated_at": item["updated_at"]}
            claims.append({**claim, "verified": verified})
        claims.sort(key=lambda claim: claim["id"])
        if strict and any(not c["verified"] for c in self.live(claims)):
            raise ClaimError(f"{failure}。確認後要略過那則認領，執行 {self.command('take-over')}")
        return claims

    def mine(self, claim: dict[str, Any]) -> bool:
        return (self.session is not None and claim.get("session") == self.session) or claim.get(
            "checkout"
        ) == self.checkout

    def live(self, claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """未 released、未被取代的認領（含已過期的）。"""
        gone = {n for c in claims if c["verified"] for n in c.get("supersedes", [])}
        return [c for c in claims if not c.get("released") and c["id"] not in gone]

    def holder(self, claims: list[dict[str, Any]]) -> dict[str, Any] | None:
        """目前有效的持有者：自己的認領不受 TTL 限制，別人的要未過期。"""
        active = [c for c in self.live(claims) if self.mine(c) or _age(c) < _ttl()]
        return active[0] if active else None

    def lost(self, claims: list[dict[str, Any]]) -> bool:
        """本人現在沒有有效的認領，而最新一次認領被別人取代，或之後有別人認領過。
        競爭輸掉而釋出的認領（rejected）從未持有過，兩邊都不算。"""
        if any(self.mine(c) for c in self.live(claims)):
            return False
        held = [c["id"] for c in claims if self.mine(c) and not c["rejected"]]
        if not held:
            return False
        latest = max(held)
        return any(
            (c["verified"] and latest in c["supersedes"])
            or (c["id"] > latest and not c["rejected"])
            for c in claims
            if not self.mine(c)
        )

    def body(self, data: dict[str, Any]) -> str:
        state = "已釋出" if data.get("released") else "審查進行中"
        return (
            f"**pr-cycle-deep 認領（{state}）**：session `{data.get('session') or '無'}`，"
            f"worktree `{data.get('worktree')}`，head `{data.get('head', '')[:10]}`。\n"
            "其他 session 要接手時，照 pr-cycle-deep 的「PR 認領」執行 take-over。\n"
            f"<!-- pr-claim:{json.dumps(data, sort_keys=True)} -->"
        )

    def write(self, data: dict[str, Any], comment: int | None = None) -> int:
        data = {k: v for k, v in data.items() if k not in ("id", "updated_at", "verified")}
        # 每次寫入內容都不同，refresh 才一定會更新 GitHub 的 updated_at。
        data["last_seen"] = datetime.now(timezone.utc).isoformat()  # noqa: UP017
        method, path = (
            ("POST", self.issue) if comment is None else ("PATCH", f"{self.comment}/{comment}")
        )
        out = _command(
            self.root,
            *self.api,
            "--method",
            method,
            path,
            "--input",
            "-",
            payload={"body": self.body(data)},
        )
        return int(json.loads(out)["id"])

    def refuse(self, holder: dict[str, Any]) -> ClaimBlocked:
        return ClaimBlocked(
            f"PR #{self.pr} 由另一個 session 認領中：{_describe(holder)}。"
            "停止，先向使用者確認；使用者指定由本 session 接手時執行 "
            f"{self.command('take-over')}（任何目錄皆可）"
        )

    def post(self, supersedes: list[int], reason: str | None = None) -> None:
        """貼出認領再重讀；沒有成為持有者就把自己那則釋出，不留下孤兒認領。"""
        # 沒有寫入權時，貼出去的認領不會被採信，權限查詢也會 403：貼之前就停。
        if _command(self.root, *self.api, self.repo, "--jq", ".permissions.push") != "true":
            raise ClaimError(
                "本帳號對此 repo 沒有寫入權，無法認領（未貼留言）；"
                "確定要略過時設 PR_CLAIM_DISABLE=1"
            )
        data: dict[str, Any] = {
            "session": self.session,
            "checkout": self.checkout,
            "worktree": _token(self.root.name, 64) or "_",
            "head": self.head,
            "supersedes": supersedes,
        }
        if reason:
            data["reason"] = reason[:500]
        posted = self.write(data)
        claims = self.read(strict=False)
        if all(claim["id"] != posted for claim in claims):
            self.write({**data, "released": True}, posted)
            raise ClaimError(
                "本次認領讀不回來（留言者沒有寫入關係？），其他 session 看不到，已釋出；"
                "確定要略過時設 PR_CLAIM_DISABLE=1"
            )
        holder = self.holder(claims)
        if holder and not self.mine(holder):
            self.write({**data, "released": True, "rejected": True}, posted)
            raise self.refuse(holder)

    def acquire(self) -> None:
        claims = self.read()
        holder = self.holder(claims)
        if holder:
            if not self.mine(holder):
                raise self.refuse(holder)
            if holder.get("session") != self.session:
                print(
                    f"[WARN] pr-claim：沿用本 checkout 先前的認領（{_describe(holder)}）；"
                    "若那個 session 仍在執行，兩者正在共用同一個 checkout",
                    file=sys.stderr,
                )
            self.write({**holder, **self.keep_session(holder), "head": self.head}, holder["id"])
            return
        stale = self.live(claims)
        for claim in stale:
            print(f"[WARN] pr-claim：取代已過期的認領：{_describe(claim)}", file=sys.stderr)
        self.post([claim["id"] for claim in stale])

    def keep_session(self, holder: dict[str, Any]) -> dict[str, Any]:
        """持有者記下的 session 不改：同 checkout 的子行程（例如 Codex）不可把父 session 擠掉。"""
        return {"session": holder.get("session") or self.session}

    def verify(self, *, same_head: bool = False, touch: bool = True) -> None:
        claims = self.read()
        holder = self.holder(claims)
        if holder and not self.mine(holder):
            raise self.refuse(holder)
        if self.lost(claims):
            raise ClaimBlocked(
                f"PR #{self.pr} 本 session 的認領已被取代或釋出，期間有別的 session 認領過。"
                "停止，把 PR 的新 commit 與認領留言告訴使用者；使用者指示本 session 繼續後才執行 "
                f"{self.command('acquire')}（任何目錄皆可）"
            )
        if same_head:
            if holder is None:
                raise HeadMoved(f"沒有本 session 的認領；先執行 {self.command('acquire')}")
            if holder.get("head") != self.head:
                raise HeadMoved(
                    f"PR head 已從認領時的 {holder.get('head')} 變成 {self.head}；"
                    f"重讀新 commit、重新向使用者確認，再執行 {self.command('acquire')}"
                )
        if holder and touch and (_age(holder) > REFRESH_AFTER):
            self.write({**holder, **self.keep_session(holder)}, holder["id"])

    def take_over(self, reason: str) -> None:
        live = self.live(self.read(strict=False))
        if all(c["verified"] and self.mine(c) for c in live):
            self.acquire()
            return
        self.post([c["id"] for c in live], reason)

    def release(self) -> None:
        for claim in self.live(self.read(strict=False)):
            if self.mine(claim):
                self.write({**claim, "released": True}, claim["id"])


def disabled() -> bool:
    return os.environ.get("PR_CLAIM_DISABLE") == "1"


def guard(root: Path, url: str, head: str, action: str) -> None:
    """review_checkpoint 的單一呼叫點：start 認領，其他動作查核。"""
    if disabled():
        return
    claims = Claims(root, url, head)
    if action == "start":
        claims.acquire()
    else:
        claims.verify(touch=action != "resume")


def main() -> int:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
        sys.stderr.reconfigure(errors="replace")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("acquire", "verify", "take-over", "release", "status"))
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--repo")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--same-head", action="store_true")
    parser.add_argument("--reason")
    args = parser.parse_args()
    if disabled():
        print("[WARN] pr-claim：PR_CLAIM_DISABLE=1，未檢查認領", file=sys.stderr)
        return 0
    try:
        if args.action == "take-over" and not (args.reason or "").strip():
            raise ClaimError("take-over 需要非空 --reason")
        root = Path(_command(args.repo_root, "git", "rev-parse", "--show-toplevel"))
        selector = ("--repo", args.repo) if args.repo else ()
        live = json.loads(
            _command(root, "gh", "pr", "view", str(args.pr), *selector, "--json", "url,headRefOid")
        )
        claims = Claims(root, live["url"], live["headRefOid"])
        if args.action == "acquire":
            claims.acquire()
        elif args.action == "verify":
            claims.verify(same_head=args.same_head)
        elif args.action == "take-over":
            claims.take_over(args.reason)
        elif args.action == "release":
            claims.release()
        else:
            for claim in claims.live(claims.read(strict=False)):
                print(_describe(claim))
        print(f"[OK] pr-claim {args.action}：PR #{args.pr}")
        return 0
    except ClaimError as exc:
        print(f"[FAIL] pr-claim：{exc}", file=sys.stderr)
        return exc.code
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"[FAIL] pr-claim：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
