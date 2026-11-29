"""人類核准：綁 kind、head SHA 與 payload，head 變動即失效。

只有 CLI（人類下指令）會呼叫 ``grant``；runner 與所有 port 都只能讀 ``is_granted``。
這不是密碼學上的保證（agent 也能呼叫 CLI），防線是：approve 指令不可 allow-list、
必須附人類原話、且只核准「runner 當下請求的 payload」（見 cli.py）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from .state import State

KINDS: tuple[str, ...] = (
    "review_contract",
    "human_review",
    "merge",
    "terraform_apply",
    "db_migration",
    "destructive_cleanup",
)

# review_contract 綁 PR body 的雜湊（修復 push 不會改 contract）；其餘都綁 head SHA。
HEAD_BOUND: frozenset[str] = frozenset(KINDS) - {"review_contract"}


def digest(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def grant(
    state: State,
    kind: str,
    *,
    statement: str,
    payload: Any = None,
    extras: dict[str, str] | None = None,
    now: float,
) -> State:
    """回傳記錄了核准的新 State（不修改輸入）。``statement`` 是人類原話，必須非空。"""
    if kind not in KINDS:
        raise ValueError(f"未知的核准 kind：{kind!r}；允許：{', '.join(KINDS)}")
    if not statement.strip():
        raise ValueError("核准必須附人類原話（statement 不可為空）")
    if kind in HEAD_BOUND and not state.head_sha:
        raise ValueError(f"head SHA 未知，無法核准 {kind}")
    new = state.clone()
    new.approvals[kind] = {
        "granted_at": now,
        "statement": statement,
        "head_sha": state.head_sha,
        "payload": payload,
        "payload_digest": digest(payload if payload is not None else {}),
        "extras": dict(extras) if extras else {},
    }
    return new


def is_granted(
    state: State,
    kind: str,
    *,
    payload: Any = None,
    require_extras: Sequence[str] = (),
) -> bool:
    rec = state.approvals.get(kind)
    if rec is None:
        return False
    if kind in HEAD_BOUND and rec.get("head_sha") != state.head_sha:
        return False
    if payload is not None and rec.get("payload_digest") != digest(payload):
        return False
    extras = rec.get("extras") or {}
    return all(str(extras.get(key, "")).strip() for key in require_extras)
