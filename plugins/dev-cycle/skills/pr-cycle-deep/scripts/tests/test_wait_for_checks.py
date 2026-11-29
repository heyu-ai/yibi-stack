"""wait_for_checks.py 的行為測試（以假 gh 重現「checks 尚未註冊」的競態）。

gh 實測（2.105.0，對沒有 CI 的公開 PR）：`gh pr checks`、`--watch`、`--json` 三種形式都是
exit 1、stdout 空、stderr `no checks reported on the '<branch>' branch`；而「有 check 失敗」
同樣是 exit 1，所以單看 exit code 分不出「還沒註冊」與「CI 失敗」。
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "wait_for_checks.py"

# 假 gh：state 目錄內的 calls 檔記錄第幾次呼叫；plan.json 依序給每次呼叫的 (rc, stdout, stderr)，
# 超出 plan 長度就重複最後一筆。--watch 與 --json 兩種形式共用同一份 plan，以免測試綁死實作。
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
d = Path(os.environ["FAKE_GH_DIR"])
calls = d / "calls"
n = int(calls.read_text()) if calls.exists() else 0
calls.write_text(str(n + 1))
plan = json.loads((d / "plan.json").read_text())
rc, out, err = plan[min(n, len(plan) - 1)]
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(rc)
"""

NO_CHECKS = (1, "", "no checks reported on the 'feat' branch\n")


def _checks(*buckets: str) -> tuple[int, str, str]:
    body = json.dumps([{"name": f"job{i}", "bucket": b} for i, b in enumerate(buckets)])
    rc = 1 if any(b in ("fail", "cancel") for b in buckets) else (8 if "pending" in buckets else 0)
    return (rc, body, "")


def _run(tmp_path: Path, plan: list, *extra: str) -> tuple[subprocess.CompletedProcess[str], int]:
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    env = {**os.environ, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}"}
    env["FAKE_GH_DIR"] = str(tmp_path)
    proc = subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), "--pr", "1", "--interval", "0", *extra],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    calls = tmp_path / "calls"
    return proc, int(calls.read_text()) if calls.exists() else 0


class TestWaitForChecks:
    def test_wfc_st_001_checks_register_late_then_pass(self, tmp_path: Path) -> None:
        """WFC-ST-001: 先「no checks」數次，之後 checks 註冊且全綠 -> exit 0。"""
        plan = [
            NO_CHECKS,
            NO_CHECKS,
            _checks("pending"),
            _checks("pass", "pass"),
            _checks("pass", "pass"),
        ]
        proc, _ = _run(tmp_path, plan)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_wfc_st_002_never_registers_is_not_a_pass(self, tmp_path: Path) -> None:
        """WFC-ST-002: checks 永遠不出現 -> 逾時且 exit 2、明確 [FAIL]，絕不當成通過。"""
        proc, calls = _run(tmp_path, [NO_CHECKS], "--register-timeout", "0.2", "--timeout", "1")
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "[FAIL]" in proc.stdout + proc.stderr
        assert calls >= 2  # 有輪詢過，不是第一次就放棄

    def test_wfc_dt_003_failing_check_still_fails(self, tmp_path: Path) -> None:
        """WFC-DT-003: 註冊後有 check fail -> exit 1（negative control：沒放寬失敗判定）。"""
        proc, _ = _run(tmp_path, [NO_CHECKS, _checks("pass", "fail"), _checks("pass", "fail")])
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "[FAIL]" in proc.stdout + proc.stderr

    def test_wfc_dt_004_other_gh_error_is_not_waited_out(self, tmp_path: Path) -> None:
        """WFC-DT-004: auth 等非「no checks」錯誤 -> 立刻 exit 2，不輪詢到逾時。"""
        proc, calls = _run(tmp_path, [(1, "", "HTTP 401: Bad credentials\n")])
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert calls == 1

    def test_wfc_dt_005_pending_forever_times_out(self, tmp_path: Path) -> None:
        """WFC-DT-005: 一直 pending -> 總逾時 exit 2，不當成通過。"""
        proc, _ = _run(tmp_path, [_checks("pending")], "--timeout", "0.3")
        assert proc.returncode == 2, proc.stdout + proc.stderr

    def test_wfc_dt_006_partial_registration_is_not_final(self, tmp_path: Path) -> None:
        """WFC-DT-006: 先只有 1 個 check 全綠，隨後註冊第 2 個且 fail -> exit 1。"""
        plan = [_checks("pass"), _checks("pass", "fail"), _checks("pass", "fail")]
        proc, _ = _run(tmp_path, plan)
        assert proc.returncode == 1, proc.stdout + proc.stderr


@pytest.mark.parametrize("flag", ["--register-timeout", "--timeout", "--interval"])
def test_wfc_eg_007_negative_values_rejected(flag: str, tmp_path: Path) -> None:
    """WFC-EG-007: 負的時間參數是用法錯誤 -> exit 2。"""
    proc, _ = _run(tmp_path, [_checks("pass")], flag, "-1")
    assert proc.returncode == 2


_REPO = Path(__file__).resolve().parents[6]
_BARE_WATCH = __import__("re").compile(r"gh pr checks\s+\S+\s+--watch")
_CALLERS = [
    "plugins/dev-cycle/skills/pr-review-cycle/SKILL.md",
    "plugins/dev-cycle/skills/pr-cycle-deep/SKILL.md",
    "plugins/dev-cycle/skills/pr-cycle-fast/SKILL.md",
    "tasks/pr_orchestrator/dispatcher.py",
]


def test_wfc_dt_008_pattern_positive_control() -> None:
    """WFC-DT-008: 掃描用的 regex 必須先能命中已知的裸 watch 寫法（正向對照）。"""
    assert _BARE_WATCH.search('gh pr checks "{{pr_number}}" --watch')
    assert _BARE_WATCH.search("gh pr checks 12 --watch")
    assert _BARE_WATCH.search("`gh pr checks {pr} --watch`")


@pytest.mark.parametrize("rel", _CALLERS)
def test_wfc_dt_009_callers_use_bounded_wait(rel: str) -> None:
    """WFC-DT-009: 四個呼叫點都用 wait_for_checks.py，不再裸 `gh pr checks --watch`。"""
    text = (_REPO / rel).read_text(encoding="utf-8")
    assert "wait_for_checks.py" in text
    assert not _BARE_WATCH.search(text)
