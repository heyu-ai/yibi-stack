"""State 持久化：原子寫入（tmp + fsync + os.replace）與 per-PR 檔案鎖。"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

from pydantic import ValidationError

from .errors import RunnerBusyError, StateCorruptError
from .models import SCHEMA_VERSION, RunState


def _safe_repo(repo: str) -> str:
    return repo.replace("/", "-").replace("\\", "-") or "unknown"


class StateStore:
    """每個 PR 一個 JSON 檔：`<root>/<repo>/<pr>.json`。"""

    def __init__(self, root: Path, durable: bool = True) -> None:
        self.root = root
        self.durable = durable

    def path(self, repo: str, pr: int) -> Path:
        return self.root / _safe_repo(repo) / f"{pr}.json"

    def exists(self, repo: str, pr: int) -> bool:
        return self.path(repo, pr).is_file()

    def load(self, repo: str, pr: int) -> RunState:
        p = self.path(repo, pr)
        try:
            raw = p.read_text(encoding="utf-8")
        except OSError as e:
            raise StateCorruptError(f"State 檔無法讀取：{p}") from e
        try:
            data = json.loads(raw)
            state = RunState.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as e:
            raise StateCorruptError(f"State 檔損毀，不會自動重置，請人工檢查：{p}") from e
        if state.schema_version != SCHEMA_VERSION:
            raise StateCorruptError(
                f"State schema_version={state.schema_version}，預期 {SCHEMA_VERSION}：{p}"
            )
        if state.repo != repo or state.pr != pr:
            raise StateCorruptError(f"State 內容與路徑不符（repo/pr）：{p}")
        return state

    def save(self, state: RunState) -> None:
        p = self.path(state.repo, state.pr)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as f:
                f.write(state.model_dump_json(indent=2) + "\n")
                f.flush()
                if self.durable:
                    os.fsync(f.fileno())
            os.replace(tmp, p)
            if self.durable:
                self._fsync_dir(p.parent)
        finally:
            if tmp.is_file():
                tmp.unlink(missing_ok=True)

    @staticmethod
    def _fsync_dir(d: Path) -> None:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def lock(self, repo: str, pr: int) -> Iterator[None]:
        """非阻塞排他鎖；行程死亡時由 OS 釋放，不會留下 stale lock。"""
        p = self.path(repo, pr)
        p.parent.mkdir(parents=True, exist_ok=True)
        lock_path = p.with_name(p.name + ".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise RunnerBusyError(f"PR #{pr} 已有另一個 runner 在執行") from e
            yield
        finally:
            os.close(fd)
