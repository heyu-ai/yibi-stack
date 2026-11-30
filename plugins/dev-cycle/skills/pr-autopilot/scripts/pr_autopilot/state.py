"""per-PR 狀態：資料模型、原子寫入、行程間互斥鎖。

契約（見 references/state-machine.md §3）：

- 同目錄寫暫存檔 → ``fsync`` → ``os.replace`` → ``fsync`` 目錄；永遠不就地改寫。
- 檔案損毀、schema 不符、phase 不認得：一律拒絕載入（``StateCorruptError``），不會悄悄重置。
- 狀態檔放在 git common dir，不放工作樹：清理 worktree 時不會跟著消失。
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from typing import Any

from .phases import Phase

SCHEMA_VERSION = 1


class Status(StrEnum):
    """phase 回答「做到哪」，status 回答「現在為什麼停」。"""

    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    WAITING_AGENT = "waiting_agent"
    WAITING_EXTERNAL = "waiting_external"
    PAUSED_USAGE_LIMIT = "paused_usage_limit"
    BLOCKED = "blocked"
    ABANDONED = "abandoned"
    DONE = "done"


class StateCorruptError(RuntimeError):
    """狀態檔無法安全解讀；不得覆寫，由人類處理。"""


class LockedError(RuntimeError):
    """另一個 autopilot 行程正持有同一個 PR 的鎖。"""


@dataclass
class State:
    schema_version: int
    repo: str
    branch: str
    base: str
    pr: int | None = None
    head_sha: str | None = None
    phase: Phase = Phase.PREFLIGHT
    status: Status = Status.RUNNING
    round: int = 0
    reviewed_head: str | None = None
    pending_round_bump: bool = False
    skip_review: bool = False
    fix_seq: int = 0
    ci_fix_count: int = 0
    fix: dict[str, Any] | None = None
    reviewers: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    findings: dict[str, dict[str, Any]] = field(default_factory=dict)
    carryover: list[str] = field(default_factory=list)
    ci: dict[str, dict[str, Any]] = field(default_factory=dict)
    approvals: dict[str, dict[str, Any]] = field(default_factory=dict)
    rulings: dict[str, dict[str, Any]] = field(default_factory=dict)
    effects: dict[str, dict[str, Any]] = field(default_factory=dict)
    evidence: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    pause: dict[str, Any] | None = None
    parent: dict[str, Any] | None = None
    followup: dict[str, Any] | None = None
    merged_mid_review: bool = False
    merge_commit: str | None = None
    merged_at: str | None = None
    pr_body: str | None = None
    # 第一次 run 的設定（reviewer 指令、PR body、voices、merge mode…）；之後的 run 沿用，
    # 這樣 handover 印出的 `run --branch --repo` 就足以接續
    run_config: dict[str, Any] | None = None

    @classmethod
    def new(cls, *, repo: str, branch: str, base: str, **over: Any) -> State:
        return cls(schema_version=SCHEMA_VERSION, repo=repo, branch=branch, base=base, **over)

    def to_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["phase"] = self.phase.value
        data["status"] = self.status.value
        return copy.deepcopy(data)

    @classmethod
    def from_dict(cls, data: Any) -> State:
        if not isinstance(data, dict):
            raise StateCorruptError("狀態檔必須是 JSON object")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise StateCorruptError(
                f"不支援的 schema_version：{data.get('schema_version')!r}（預期 {SCHEMA_VERSION}）"
            )
        known = {f.name for f in fields(cls)}
        kwargs = {k: copy.deepcopy(v) for k, v in data.items() if k in known}
        try:
            kwargs["phase"] = Phase(kwargs["phase"])
            kwargs["status"] = Status(kwargs["status"])
            return cls(**kwargs)
        except (KeyError, ValueError, TypeError) as exc:
            raise StateCorruptError(f"狀態檔欄位無效：{exc}") from exc

    def clone(self) -> State:
        return State.from_dict(self.to_dict())

    def record(self, event: str, *, detail: str = "", now: float) -> None:
        """追加歷史（append-only）。"""
        self.history.append(
            {"at": now, "event": event, "phase": self.phase.value, "detail": detail}
        )


class StateStore:
    """單一狀態檔的讀寫與鎖。``durable=False`` 只供測試：略過 fsync，原子性仍靠 os.replace。"""

    def __init__(self, path: Path, *, durable: bool = True) -> None:
        self.path = Path(path)
        self.durable = durable

    # -- 讀
    def load(self) -> State | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StateCorruptError(f"狀態檔不是合法 JSON：{self.path}（{exc}）") from exc
        return State.from_dict(data)

    # -- 寫
    def save(self, state: State) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        payload = json.dumps(state.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                if self.durable:
                    os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            if self.durable:
                self._fsync_dir()
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def _fsync_dir(self) -> None:
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # -- 鎖
    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LockedError(f"另一個 autopilot 行程持有鎖：{lock_path}") from exc
            yield
        finally:
            os.close(fd)  # 關閉 fd 即釋放 flock

    def sibling(self, pr: int) -> StateStore:
        """同目錄下另一個 PR 的狀態檔（follow-up 用）。"""
        return StateStore(self.path.parent / f"pr-{pr}.json", durable=self.durable)


# ------------------------------------------------------------ 路徑與定位


def default_state_dir(*, git_common_dir: Path, repo: str) -> Path:
    return Path(git_common_dir) / "pr-autopilot" / repo.replace("/", "__")


def branch_slug(branch: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-") or "branch"


def state_file_name(*, pr: int | None, branch: str) -> str:
    return f"pr-{pr}.json" if pr is not None else f"branch-{branch_slug(branch)}.json"


def locate_state_file(directory: Path, *, pr: int | None, branch: str | None) -> Path | None:
    """依 PR 號或分支名找到狀態檔；PR 號優先。

    找不到、但有**可能就是它**的損毀檔時丟 ``StateCorruptError``：回 None 會讓呼叫端另建全新狀態，
    原本的 effects 與核准等於遺失。可能是它＝檔名為這個 PR 或分支；沒給 PR 號時，任何損毀的
    ``pr-<N>.json`` 都無法排除。其他損毀檔略過。
    """
    by_branch: Path | None = None
    suspects: list[Path] = []
    if not Path(directory).is_dir():
        return None
    for path in sorted(Path(directory).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or "branch" not in data:
            if _may_be(path.name, pr=pr, branch=branch):
                suspects.append(path)
            continue
        if pr is not None and data.get("pr") == pr:
            return path
        if branch is not None and data.get("branch") == branch and by_branch is None:
            by_branch = path
    own = [s for s in suspects if pr is not None and s.name == state_file_name(pr=pr, branch="")]
    if own or (by_branch is None and suspects):
        names = ", ".join(str(s) for s in own or suspects)
        raise StateCorruptError(f"狀態檔損毀，拒絕另建新狀態：{names}")
    return by_branch


def _may_be(name: str, *, pr: int | None, branch: str | None) -> bool:
    if branch is not None and name == state_file_name(pr=None, branch=branch):
        return True
    if pr is not None:
        return name == state_file_name(pr=pr, branch="")
    return re.fullmatch(r"pr-\d+\.json", name) is not None
