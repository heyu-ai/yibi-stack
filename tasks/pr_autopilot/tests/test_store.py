"""PAUTO-ST-1NN：state 持久化（原子寫入、損毀、鎖）與錯誤分類。"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from tasks.pr_autopilot.errors import (
    PermanentError,
    RunnerBusyError,
    StateCorruptError,
    TransientError,
    UsageLimitError,
    classify_error_text,
)
from tasks.pr_autopilot.models import Phase, RunState
from tasks.pr_autopilot.store import StateStore


def make_state(**kw: object) -> RunState:
    base = {"pr": 7, "repo": "acme/widgets"}
    return RunState(**{**base, **kw})


class TestStore:
    def test_pauto_st_100_roundtrip(self, tmp_path: Path) -> None:
        """PAUTO-ST-100: save/load 往返不失真"""
        s = StateStore(tmp_path)
        st = make_state(phase=Phase.CI_GREEN, head_sha="abc")
        s.save(st)
        assert s.load("acme/widgets", 7) == st

    def test_pauto_st_101_failed_replace_keeps_old_file_and_no_tmp(self, tmp_path: Path) -> None:
        """PAUTO-ST-101: 寫入中途失敗（os.replace 丟錯）→ 舊檔完整、不留 tmp"""
        s = StateStore(tmp_path)
        s.save(make_state(head_sha="old"))
        with (
            patch("tasks.pr_autopilot.store.os.replace", side_effect=OSError("boom")),
            pytest.raises(OSError),
        ):
            s.save(make_state(head_sha="new"))
        assert s.load("acme/widgets", 7).head_sha == "old"
        assert not list(tmp_path.rglob("*.tmp"))

    def test_pauto_st_102_corrupt_file_is_error_not_reset(self, tmp_path: Path) -> None:
        """PAUTO-ST-102: 損毀 JSON 一律報錯，不自動重置"""
        s = StateStore(tmp_path)
        s.save(make_state())
        p = s.path("acme/widgets", 7)
        p.write_text("{not json", encoding="utf-8")
        with pytest.raises(StateCorruptError):
            s.load("acme/widgets", 7)
        assert p.read_text(encoding="utf-8") == "{not json"

    def test_pauto_st_103_repo_pr_mismatch_rejected(self, tmp_path: Path) -> None:
        """PAUTO-ST-103: 內容的 repo／pr 與路徑不符 → 拒絕（防 state 檔碰撞）"""
        s = StateStore(tmp_path)
        s.save(make_state())
        s.path("acme/widgets", 7).rename(s.path("acme/widgets", 8))
        with pytest.raises(StateCorruptError):
            s.load("acme/widgets", 8)

    def test_pauto_st_104_second_runner_is_rejected(self, tmp_path: Path) -> None:
        """PAUTO-ST-104: 同一 PR 的第二個 runner 取鎖失敗；釋放後可再取"""
        s = StateStore(tmp_path)
        with s.lock("acme/widgets", 7), pytest.raises(RunnerBusyError), s.lock("acme/widgets", 7):
            pass
        with s.lock("acme/widgets", 7):
            pass

    def test_pauto_st_107_tmp_name_is_unique_per_save(self, tmp_path: Path) -> None:
        """PAUTO-ST-107: 暫存檔名每次 save 都不同（兩個 writer 不會踩同一個 tmp）"""
        s = StateStore(tmp_path)
        seen: list[str] = []
        real = os.replace

        def spy(src: object, dst: object) -> None:
            seen.append(str(src))
            real(src, dst)  # type: ignore[arg-type]

        with patch("tasks.pr_autopilot.store.os.replace", side_effect=spy):
            s.save(make_state())
            s.save(make_state())
        assert len(seen) == 2 and seen[0] != seen[1]

    def test_pauto_st_105_schema_version_checked(self, tmp_path: Path) -> None:
        """PAUTO-ST-105: schema_version 不符 → StateCorruptError"""
        s = StateStore(tmp_path)
        s.save(make_state(schema_version=99))
        with pytest.raises(StateCorruptError):
            s.load("acme/widgets", 7)

    def test_pauto_st_106_save_fsyncs_file_and_directory(self, tmp_path: Path) -> None:
        """PAUTO-ST-106: 先 fsync 檔案再 replace，再 fsync 目錄"""
        s = StateStore(tmp_path)
        with patch("tasks.pr_autopilot.store.os.fsync", wraps=os.fsync) as m:
            s.save(make_state())
        assert m.call_count == 2


class TestClassify:
    @pytest.mark.parametrize(
        "text",
        [
            "HTTP 504: Gateway Timeout (https://api.github.com/graphql)",
            "HTTP 502: Bad Gateway",
            "HTTP 503 Service Unavailable",
            "Post https://api.github.com: context deadline exceeded (timeout)",
        ],
    )
    def test_pauto_vl_110_transient(self, text: str) -> None:
        """PAUTO-VL-110: GitHub 5xx／逾時 → TransientError"""
        assert isinstance(classify_error_text(text), TransientError)

    @pytest.mark.parametrize(
        "text", ["HTTP 404: Not Found", "HTTP 401: Bad credentials", "HTTP 422"]
    )
    def test_pauto_vl_111_permanent(self, text: str) -> None:
        """PAUTO-VL-111: 4xx → PermanentError"""
        assert isinstance(classify_error_text(text), PermanentError)

    def test_pauto_vl_112_usage_limit(self) -> None:
        """PAUTO-VL-112: Claude usage limit → UsageLimitError"""
        assert isinstance(
            classify_error_text("Claude usage limit reached. Your limit will reset at 5pm"),
            UsageLimitError,
        )
