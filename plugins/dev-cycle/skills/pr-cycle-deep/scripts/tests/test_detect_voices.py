"""detect_voices.py 的測試：pr-cycle-deep Step 0 的外部 reviewer 偵測。

偵測原本是 SKILL.md 裡的 5 段 inline bash，agent 每次照抄重寫。搬進 script 後，
輸出格式（`CODEX_AUTH: KEY_SET` 等）仍是 SKILL.md Mode determination 表與
`~/.claude/mob-detection-cache` 依賴的介面，所以這裡逐一鎖住每個狀態的輸出字串。

兩層：
  * 函式層——直接餵 env mapping 與假 HOME，覆蓋每個 if/elif 分支。
  * 端到端——以 subprocess 執行 script，HOME／PATH 指向 tmp_path，確認 CLI 輸出與 exit code。
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess  # nosec B404
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import detect_voices as dv
import pytest
from agy_isolate import (
    CLEANUP_FAILED_EXIT,
    CLEANUP_FAILED_UNFINISHED_EXIT,
    LIST_AGY_FAILED_EXIT,
)
from test_agy_scripts import require_isolation

SCRIPT = Path(__file__).resolve().parent.parent / "detect_voices.py"
AGY_SCRIPTS = ["agy-r1-stage1.sh", "agy-r1-stage2.sh", "agy-r2.sh"]


def _write_onboarding(home: Path, payload: object) -> Path:
    p = home / ".gemini" / "antigravity-cli" / "cache" / "onboarding.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(payload) if not isinstance(payload, str) else payload)
    return p


def _write_settings(home: Path, allow: Sequence[object]) -> None:
    p = home / ".claude" / "settings.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"permissions": {"allow": list(allow)}}))


def _agy_allow_entries(home: Path) -> list[str]:
    scripts = home / ".agents" / "skills" / "pr-cycle-deep" / "scripts"
    return [f"Bash(bash {scripts / name})" for name in AGY_SCRIPTS]


# --------------------------------------------------------------------------- #
# Codex auth
# --------------------------------------------------------------------------- #


class TestCodexAuth:
    @pytest.mark.parametrize("key", ["CODEX_API_KEY", "OPENAI_API_KEY"])
    def test_dv_dt_001_key_set(self, tmp_path: Path, key: str) -> None:
        """DV-DT-001: 任一 key 以非空白字元開頭即 KEY_SET。"""
        assert dv.codex_auth({key: "sk-abc"}, tmp_path) == "KEY_SET"

    def test_dv_dt_002_whitespace_prefix(self, tmp_path: Path) -> None:
        """DV-DT-002: key 以空白開頭（從終端機複製常見）回報 KEY_WHITESPACE_PREFIX。"""
        assert dv.codex_auth({"OPENAI_API_KEY": " sk-abc"}, tmp_path) == "KEY_WHITESPACE_PREFIX"

    def test_dv_dt_003_good_key_beats_whitespace_key(self, tmp_path: Path) -> None:
        """DV-DT-003: 一把好 key 就夠——另一把帶空白不應讓結果變成失敗。"""
        env = {"CODEX_API_KEY": " bad", "OPENAI_API_KEY": "good"}
        assert dv.codex_auth(env, tmp_path) == "KEY_SET"

    def test_dv_dt_004_auth_file(self, tmp_path: Path) -> None:
        """DV-DT-004: 無 key 但 ~/.codex/auth.json 非空 → FILE_EXISTS。"""
        (tmp_path / ".codex").mkdir()
        (tmp_path / ".codex" / "auth.json").write_text("{}")
        assert dv.codex_auth({}, tmp_path) == "FILE_EXISTS"

    def test_dv_dt_005_empty_auth_file_is_not_authed(self, tmp_path: Path) -> None:
        """DV-DT-005: 空的 auth.json 等同沒登入（對應原本 `test -s`）。"""
        (tmp_path / ".codex").mkdir()
        (tmp_path / ".codex" / "auth.json").write_text("")
        assert dv.codex_auth({}, tmp_path) == "NOT_AUTHED"

    def test_dv_dt_006_empty_key_falls_through(self, tmp_path: Path) -> None:
        """DV-DT-006: 空字串 key 不算設定，繼續看 auth.json，最後 NOT_AUTHED。"""
        assert dv.codex_auth({"CODEX_API_KEY": ""}, tmp_path) == "NOT_AUTHED"

    def test_dv_dt_007_unreadable_codex_dir_warns_not_authed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-007: ~/.codex 無權限（chmod 000）不 crash，視為沒有 auth.json。

        結果 NOT_AUTHED，stderr 留 [WARN]。

        對應原 bash 的 `test -s`：讀不到就是不成立，不會讓整段偵測失敗。
        """
        codex_dir = tmp_path / ".codex"
        codex_dir.mkdir()
        (codex_dir / "auth.json").write_text("{}")
        codex_dir.chmod(0)
        try:
            assert dv.codex_auth({}, tmp_path) == "NOT_AUTHED"
        finally:
            codex_dir.chmod(stat.S_IRWXU)
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_008_whitespace_key_beats_auth_file(self, tmp_path: Path) -> None:
        """DV-DT-008: 帶前導空白的 key 優先於非空 auth.json → KEY_WHITESPACE_PREFIX。

        對應原 bash 的 elif 順序。

        使用者設了 key 卻設壞了，要讓他知道 key 壞掉，而不是被 auth.json 蓋過。
        """
        (tmp_path / ".codex").mkdir()
        (tmp_path / ".codex" / "auth.json").write_text("{}")
        assert dv.codex_auth({"OPENAI_API_KEY": " sk"}, tmp_path) == "KEY_WHITESPACE_PREFIX"

    @pytest.mark.parametrize("prefix", [" ", "\t", "\n", "\r", "\v", "\f"])
    def test_dv_dt_009_ascii_space_is_whitespace_prefix(self, tmp_path: Path, prefix: str) -> None:
        """DV-DT-009: ASCII 空白字元開頭都算 KEY_WHITESPACE_PREFIX。

        `\\n` 開頭是與原 `env | grep` 刻意的差異（見 `_key_state` docstring），
        其餘五個與原 bash 一致。
        """
        assert dv.codex_auth({"CODEX_API_KEY": prefix + "sk"}, tmp_path) == "KEY_WHITESPACE_PREFIX"

    def test_dv_dt_009b_nbsp_prefix_is_whitespace_prefix(self, tmp_path: Path) -> None:
        """DV-DT-009b: U+00A0 開頭 → KEY_WHITESPACE_PREFIX。

        原 inline bash 在使用者的 UTF-8 locale 下跑，macOS grep 的 `[[:space:]]` 會匹配 U+00A0
        （`LANG=en_US.UTF-8` 實測；只有 `LANG=C` 不匹配），所以原本也是判成 key 設壞了。
        """
        assert dv.codex_auth({"CODEX_API_KEY": "\u00a0sk"}, tmp_path) == "KEY_WHITESPACE_PREFIX"

    def test_dv_dt_009c_absent_auth_file_is_silent(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-009c: 沒有 key、也沒有 ~/.codex/auth.json 是正常情況（沒裝 codex），不 [WARN]。"""
        assert dv.codex_auth({}, tmp_path) == "NOT_AUTHED"
        assert capsys.readouterr().err == ""


# --------------------------------------------------------------------------- #
# Gemini (agy) auth
# --------------------------------------------------------------------------- #


class TestGeminiAuth:
    def test_dv_dt_010_onboarded(self, tmp_path: Path) -> None:
        """DV-DT-010: onboardingComplete: true → ONBOARDED（優先於 env key）。"""
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        assert dv.gemini_auth({"GEMINI_API_KEY": " x"}, tmp_path) == "ONBOARDED"

    def test_dv_dt_011_onboarding_incomplete_falls_to_key(self, tmp_path: Path) -> None:
        """DV-DT-011: onboardingComplete: false 不算，改看 env key。"""
        _write_onboarding(tmp_path, {"onboardingComplete": False})
        assert dv.gemini_auth({"GOOGLE_API_KEY": "abc"}, tmp_path) == "KEY_SET"

    def test_dv_dt_012_whitespace_prefix(self, tmp_path: Path) -> None:
        """DV-DT-012: Gemini key 帶前導空白 → KEY_WHITESPACE_PREFIX。"""
        assert dv.gemini_auth({"GEMINI_API_KEY": "\tabc"}, tmp_path) == "KEY_WHITESPACE_PREFIX"

    def test_dv_dt_013_not_authed(self, tmp_path: Path) -> None:
        """DV-DT-013: 什麼都沒有 → NOT_AUTHED。"""
        assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"

    def test_dv_dt_014_corrupt_onboarding_warns_and_falls_through(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-014: onboarding.json 壞掉不 crash，往下判斷，並在 stderr 留 [WARN]。"""
        _write_onboarding(tmp_path, "{not json")
        assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_015_non_dict_onboarding(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-015: onboarding.json 是合法 JSON 但不是 object → 不算 onboarded，stderr [WARN]。"""
        _write_onboarding(tmp_path, [True])
        assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"
        err = capsys.readouterr().err
        assert "[WARN]" in err
        assert "onboarding.json" in err

    def test_dv_dt_016_non_utf8_onboarding_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-016: onboarding.json 不是 UTF-8 → 不 crash，往下看 env key，stderr [WARN]。"""
        p = _write_onboarding(tmp_path, "{}")
        p.write_bytes(b"\xff\xfe{")
        assert dv.gemini_auth({"GEMINI_API_KEY": "abc"}, tmp_path) == "KEY_SET"
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_017_absent_onboarding_is_silent(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-017: onboarding.json 不存在是正常情況（沒裝 agy），不印任何 [WARN]。"""
        assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"
        assert capsys.readouterr().err == ""

    def test_dv_dt_018_null_onboarding_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-018: onboarding.json 內容是 JSON null → 形狀不對，[WARN]。

        不可與「檔案不存在」混為一談。
        """
        _write_onboarding(tmp_path, None)
        assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_019_unreadable_agy_cache_dir_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-019: agy cache 目錄無權限 → [WARN]，不可靜默當成「不存在」。

        Python 3.14 的 `Path.is_file()` 遇到權限錯誤會回 False 而不 raise，
        所以判斷存在與否不能靠 `is_file()`。
        """
        p = _write_onboarding(tmp_path, {"onboardingComplete": True})
        p.parent.chmod(0)
        try:
            assert dv.gemini_auth({}, tmp_path) == "NOT_AUTHED"
        finally:
            p.parent.chmod(stat.S_IRWXU)
        assert "[WARN]" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# agy allow-list
# --------------------------------------------------------------------------- #


class TestAllowList:
    def test_dv_dt_020_all_present(self, tmp_path: Path) -> None:
        """DV-DT-020: 三支 agy script 的絕對路徑 entry 都在 → OK。"""
        _write_settings(tmp_path, _agy_allow_entries(tmp_path))
        assert dv.agy_allow_list(tmp_path) == "OK"

    def test_dv_dt_021_one_missing(self, tmp_path: Path) -> None:
        """DV-DT-021: 少一支 → MISSING。"""
        _write_settings(tmp_path, _agy_allow_entries(tmp_path)[:2])
        assert dv.agy_allow_list(tmp_path) == "MISSING"

    def test_dv_dt_022_no_settings(self, tmp_path: Path) -> None:
        """DV-DT-022: 沒有 settings.json → MISSING。"""
        assert dv.agy_allow_list(tmp_path) == "MISSING"

    def test_dv_dt_023_corrupt_settings_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-023: settings.json 壞掉 → MISSING + stderr [WARN]，不 crash。"""
        p = tmp_path / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_text("{oops")
        assert dv.agy_allow_list(tmp_path) == "MISSING"
        assert "[WARN]" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "payload",
        [
            ["x"],  # 頂層不是 object
            None,  # 頂層是 JSON null（檔案存在，不是「沒有檔案」）
            {"permissions": ["x"]},  # permissions 不是 object
            {"permissions": None},  # permissions 存在但是 null
            {"permissions": {"allow": "x"}},  # allow 不是 list
        ],
    )
    def test_dv_dt_024_wrong_shape_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], payload: object
    ) -> None:
        """DV-DT-024: settings.json 形狀不對時不 crash，回 MISSING，stderr [WARN] 並指名檔案。"""
        p = tmp_path / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(payload))
        assert dv.agy_allow_list(tmp_path) == "MISSING"
        err = capsys.readouterr().err
        assert "[WARN]" in err
        assert "settings.json" in err

    @pytest.mark.parametrize("payload", [{}, {"permissions": {}}])
    def test_dv_dt_025_missing_key_is_silent_missing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], payload: object
    ) -> None:
        """DV-DT-025: 沒有 permissions／allow key 是「沒設 allow-list」，回 MISSING 但不警告。"""
        p = tmp_path / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(payload))
        assert dv.agy_allow_list(tmp_path) == "MISSING"
        assert capsys.readouterr().err == ""

    def test_dv_dt_026_unhashable_allow_entry(self, tmp_path: Path) -> None:
        """DV-DT-026: allow 內有 dict 等不可 hash 的元素也不 crash，其餘 entry 照常比對。"""
        _write_settings(tmp_path, [{"a": 1}, *_agy_allow_entries(tmp_path)])
        assert dv.agy_allow_list(tmp_path) == "OK"


# --------------------------------------------------------------------------- #
# agy 模型可用性
# --------------------------------------------------------------------------- #

# 取自 agy 1.6.1 的 `agy models`：代號與顯示名以 tab 分隔
# 釘選的代號刻意不放第一列，才測得到「只讀第一列」的錯誤
_MODELS = "gemini-4-hydrogen-high\tGemini Hydrogen (High)\ngemini-4-neon-high\tGemini Neon (High)\n"


def _fake_agy(tmp_path: Path, body: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy = bin_dir / "agy"
    agy.write_text(f"#!/bin/sh\n{body}\n")
    agy.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.defpath}"}


def _agy_printing(tmp_path: Path, stdout: str) -> dict[str, str]:
    listing = tmp_path / "models.txt"
    listing.write_text(stdout)
    return _fake_agy(tmp_path, f'[ "$1" = models ] || exit 9\ncat "{listing}"')


class TestGeminiModel:
    def test_dv_dt_050_available(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """DV-DT-050: `agy models` 左欄有釘選的代號 → AVAILABLE，不警告。"""
        assert dv.gemini_model(_agy_printing(tmp_path, _MODELS), "ONBOARDED") == "AVAILABLE"
        assert capsys.readouterr().err == ""

    def test_dv_dt_051_missing_lists_gemini_choices(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-051: 清單沒有釘選的代號 → MISSING，stderr 列出可用的 Gemini 代號（#706）。

        相近代號（xhigh、preview）不可當成命中；不列 Claude 代號，避免有人改用同家模型。
        """
        listing = (
            "gemini-4-neon-xhigh\tGemini Neon (XHigh)\n"
            "gemini-4-neon-high-preview\tPreview\n"
            "claude-opus-5-5-high\tClaude\n"
        )
        assert dv.gemini_model(_agy_printing(tmp_path, listing), "KEY_SET") == "MISSING"
        err = capsys.readouterr().err
        assert "[WARN]" in err and "gemini-4-neon-high" in err and "gemini-4-neon-xhigh" in err
        assert "claude" not in err

    @pytest.mark.parametrize(
        "body",
        [
            "exit 1",  # 指令失敗
            # 失敗但印出可解析的清單：只有 exit code 能分辨，有無釘選代號各一
            r"printf 'gemini-4-neon-high\tG\n'; exit 1",
            r"printf 'gemini-4-hydrogen-high\tG\n'; exit 1",
            "exit 0",  # 沒有任何輸出
            "echo 'Gemini Neon (High)'",  # 只有顯示名、沒有代號欄的格式
            # 一般文字不是「代號<TAB>顯示名」，不可當成清單
            "echo 'sign-in required: run agy'",
            "echo 'gemini-4-neon-high is not available for this account'",
        ],
    )
    def test_dv_dt_052_inconclusive_is_unknown_not_missing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str
    ) -> None:
        """DV-DT-052: 查不出結論 → UNKNOWN + [WARN]；不可當成 MISSING 而丟掉可用的 voice。"""
        assert dv.gemini_model(_fake_agy(tmp_path, body), "ONBOARDED") == "UNKNOWN"
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_053_timeout_is_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DV-DT-053: `agy models` 卡住 → 逾時後 UNKNOWN + [WARN]，不會卡住 Step 0。

        假 agy 睡醒後會印出合法清單：沒有逾時的話結果是 AVAILABLE，測試才分得出來。
        """
        monkeypatch.setattr(dv, "AGY_MODELS_TIMEOUT_SECS", 0.2)
        env = _fake_agy(tmp_path, r"sleep 3; printf 'gemini-4-neon-high\tG\n'")
        assert dv.gemini_model(env, "ONBOARDED") == "UNKNOWN"
        assert "TimeoutExpired" in capsys.readouterr().err

    @pytest.mark.parametrize("auth", ["NOT_AUTHED", "KEY_WHITESPACE_PREFIX"])
    def test_dv_dt_054_not_checked_without_auth(self, tmp_path: Path, auth: str) -> None:
        """DV-DT-054: 沒登入就不呼叫 agy（可能觸發登入流程）→ NOT_CHECKED。"""
        called = tmp_path / "called"
        env = _fake_agy(tmp_path, f'touch "{called}"')
        assert dv.gemini_model(env, auth) == "NOT_CHECKED"
        assert not called.exists()

    def test_dv_dt_055_not_checked_without_binary(self, tmp_path: Path) -> None:
        """DV-DT-055: 沒裝 agy → NOT_CHECKED。"""
        assert dv.gemini_model({"PATH": str(tmp_path)}, "ONBOARDED") == "NOT_CHECKED"

    def test_dv_dt_057_unrunnable_agy_is_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-057: agy 在 PATH 上但無法執行（直譯器不存在）→ UNKNOWN + [WARN]，不 traceback。"""
        env = _fake_agy(tmp_path, "")
        (tmp_path / "bin" / "agy").write_text("#!/nonexistent/interpreter\n")
        assert dv.gemini_model(env, "ONBOARDED") == "UNKNOWN"
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_058_non_utf8_listing_is_still_parsed(self, tmp_path: Path) -> None:
        """DV-DT-058: 顯示名含非 UTF-8 位元組時不 crash，代號照常解析。"""
        env = _fake_agy(tmp_path, r"printf 'gemini-4-neon-high\t\377\n'")
        assert dv.gemini_model(env, "ONBOARDED") == "AVAILABLE"

    @pytest.mark.parametrize(
        "name", ["agy-r1-stage1.sh", "agy-r1-stage2.sh", "agy-r2.sh", "agy_isolate.py"]
    )
    def test_dv_dt_056_detects_the_model_the_scripts_pin(self, name: str) -> None:
        """DV-DT-056: 偵測的代號就是各 agy 執行入口釘選的代號；改一處漏改另一處會紅。"""
        src = (SCRIPT.parent / name).read_text(encoding="utf-8")
        code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
        pins = re.findall(r"""--model(?:",\s*default=|\s+)['"]([^'"]+)['"]""", code)
        assert pins == [dv.AGY_MODEL]


class TestIsolatedAuth:
    """#754：一般環境登入正常，不代表 R1 的私有 HOME 讀得到登入。"""

    @staticmethod
    def _helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
        helper = tmp_path / "helper.py"
        helper.write_text(body, encoding="utf-8")
        monkeypatch.setattr(dv, "ISOLATION_HELPER", helper)

    @pytest.mark.parametrize("auth_only", [True, False])
    @pytest.mark.parametrize("code", [0, LIST_AGY_FAILED_EXIT])
    @pytest.mark.parametrize("stream", ["stdout", "stderr"])
    @pytest.mark.parametrize(
        "message",
        [
            "Error: Please sign in to view available models.",
            "Error: authentication required. Run 'agy login' or 'agy' to log in, then retry.",
        ],
    )
    def test_dv_dt_060_isolated_sign_in_has_its_own_state(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        auth_only: bool,
        code: int,
        stream: str,
        message: str,
    ) -> None:
        """DV-DT-060: 一般環境可用、隔離環境要求登入 → ISOLATION_NO_LOGIN，warm path 也要抓到。

        不可回 NOT_AUTHED：SKILL.md 對它的處理是重新登入再試，在這裡永遠不會成功。
        exit code 與輸出位置都不是 agy 的保證，四種組合都要抓到。
        """
        self._helper(
            tmp_path,
            monkeypatch,
            "import sys\nassert sys.argv[1] == '--list-models'\n"
            f"print({message!r}, file=sys.{stream})\n"
            f"sys.exit({code})\n",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=auth_only)
        assert "GEMINI_AUTH: ISOLATION_NO_LOGIN" in lines
        assert "GEMINI_MODEL: NOT_CHECKED" in lines
        err = capsys.readouterr().err
        assert "[WARN]" in err and "agy_isolate.py" in err

    def test_dv_dt_061_isolated_success_is_silent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-061: 隔離環境也列得出模型 → 結果不變，不警告。"""
        self._helper(tmp_path, monkeypatch, "print('gemini-4-neon-high\\tG')\n")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: AVAILABLE"]
        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize(
        "body",
        [
            "import sys; sys.exit('[FAIL] reviewer isolation: bwrap is required on Linux')",
            "import time; time.sleep(5)",
            "pass",  # exit 0 但沒有清單：不能當成已確認
            # 失敗但印出清單（例如列到一半逾時）：只有退出碼能分辨，有無釘選代號各一
            r"import sys; print('gemini-4-hydrogen-high\tG'); sys.exit(124)",
            rf"import sys; print('gemini-4-neon-high\tG'); sys.exit({LIST_AGY_FAILED_EXIT})",
        ],
    )
    def test_dv_dt_062_inconclusive_isolation_keeps_voice_and_warns(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        body: str,
    ) -> None:
        """DV-DT-062: 沙箱不可用或逾時不是認證失敗 → UNKNOWN：不丟掉 voice，但要 [WARN]。

        不可留在 AVAILABLE：SKILL.md 定義它是隔離環境也確認過，且只有 UNKNOWN 要求轉達警告。
        """
        self._helper(tmp_path, monkeypatch, body)
        monkeypatch.setattr(dv, "ISOLATION_TIMEOUT_SECS", 1.0)
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"]
        assert "[WARN]" in capsys.readouterr().err

    def test_dv_dt_063_api_key_does_not_skip_the_isolated_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DV-DT-063: 只設 API key 也要查隔離環境。

        agy 1.6.7 沒有登入時，設了（假的）key 仍要求登入，所以有設 key 不能當成免檢查的理由。
        """
        self._helper(
            tmp_path,
            monkeypatch,
            f"import sys; print('Error: Please sign in'); sys.exit({LIST_AGY_FAILED_EXIT})",
        )
        env = {**_agy_printing(tmp_path, _MODELS), "GEMINI_API_KEY": "k"}
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ISOLATION_NO_LOGIN", "GEMINI_MODEL: NOT_CHECKED"]

    def test_dv_dt_064_isolated_list_without_pinned_model_is_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-064: 隔離環境的清單沒有釘選代號 → MISSING；R1 用的是那份清單。"""
        self._helper(tmp_path, monkeypatch, "print('gemini-4-hydrogen-high\\tG')\n")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: MISSING"]
        assert "[WARN]" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("code", "extra", "expected"),
        [
            (0, "", "UNKNOWN"),
            (1, "", "UNKNOWN"),
            (0, "gemini-4-hydrogen-high\tG", "MISSING"),
            (LIST_AGY_FAILED_EXIT, "Error: Please sign in", "NOT_CHECKED"),
            (CLEANUP_FAILED_EXIT, "", "UNKNOWN"),
        ],
    )
    def test_dv_dt_065_never_repeats_agy_output(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        code: int,
        extra: str,
        expected: str,
    ) -> None:
        """DV-DT-065: agy 的錯誤行可能帶 key（例如請求 URL），每一條分支都不可轉印。

        `expected` 證明每組參數真的走到不同分支，不是全落在同一條。
        """
        secret = "sk-SECRET-VALUE-456"
        self._helper(
            tmp_path,
            monkeypatch,
            "import os, sys\n"
            "line = 'Get https://example.invalid/models?key=' + os.environ['GEMINI_API_KEY']\n"
            "for stream in (sys.stdout, sys.stderr):\n"
            f"    print(line, {extra!r}, sep='\\n', file=stream)\n"
            f"sys.exit({code})\n",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        env = {**_agy_printing(tmp_path, _MODELS), "GEMINI_API_KEY": secret}
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[-1] == f"GEMINI_MODEL: {expected}"
        err = capsys.readouterr().err
        assert "[WARN]" in err
        assert secret not in err and secret not in "\n".join(lines)

    def test_dv_dt_066_timeout_lets_helper_clean_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-066: 逾時先送 SIGTERM，helper 有機會清掉私有 HOME；清完就不警告殘留。"""
        cleaned = tmp_path / "cleaned"
        self._helper(
            tmp_path,
            monkeypatch,
            "import signal, sys, time\n"
            f"def stop(*_): open({str(cleaned)!r}, 'w').close(); sys.exit(143)\n"
            "signal.signal(signal.SIGTERM, stop)\ntime.sleep(30)\n",
        )
        monkeypatch.setattr(dv, "ISOLATION_TIMEOUT_SECS", 2.0)
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert cleaned.exists()
        err = capsys.readouterr().err
        assert "[WARN]" in err and "agy-review-" not in err

    def test_dv_dt_067_stuck_helper_is_killed_and_leftovers_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-067: helper 不理 SIGTERM → 寬限期後強制終止，並說明可能殘留登入檔副本。"""
        self._helper(
            tmp_path,
            monkeypatch,
            "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(30)\n",
        )
        monkeypatch.setattr(dv, "ISOLATION_TIMEOUT_SECS", 2.0)
        monkeypatch.setattr(dv, "ISOLATION_GRACE_SECS", 0.5)
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        started = time.monotonic()
        dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert time.monotonic() - started < 15
        assert "agy-review-" in capsys.readouterr().err

    def test_dv_dt_068_timeout_leaves_no_login_copy_or_agy_process(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-068: 真的 helper 加上卡住的 agy：逾時後沒有登入檔副本，agy 也不在了。"""
        require_isolation()
        monkeypatch.setattr(dv, "ISOLATION_TIMEOUT_SECS", 4.0)
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        (tmp_path / ".gemini/oauth_creds.json").write_text("fake-auth")
        scratch_parent = tmp_path / "tmp"
        scratch_parent.mkdir()
        # 隔離環境的 HOME 在 scratch 底下；只有那裡才卡住
        body = (
            'if [ "${HOME%/scratch/home}" != "$HOME" ]; then sleep 30; fi\n'
            r"printf 'gemini-4-neon-high\tG\n'"
        )
        env = {
            **_fake_agy(tmp_path, body),
            "HOME": str(tmp_path),
            "TMPDIR": str(scratch_parent),
        }
        env["PATH"] += f"{os.pathsep}/usr/sbin{os.pathsep}/sbin"
        dv.detect(env, tmp_path, auth_only=True)
        assert "TimeoutExpired" in capsys.readouterr().err  # 沒有真的逾時就什麼都沒證明
        assert not list(scratch_parent.iterdir())
        running = subprocess.run(  # nosec B603 B607
            ["ps", "-axo", "command="], capture_output=True, text=True, timeout=20, check=True
        ).stdout
        assert str(tmp_path / "bin" / "agy") not in running

    def test_dv_dt_069_real_isolation_confirms_login(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-069: 真的 helper 加上正常的 agy → AVAILABLE 且不警告。"""
        require_isolation()
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        env = {**_agy_printing(tmp_path, _MODELS), "HOME": str(tmp_path)}
        env["PATH"] += f"{os.pathsep}/usr/sbin{os.pathsep}/sbin"
        lines = dv.detect(env, tmp_path, auth_only=True)
        err = capsys.readouterr().err
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: AVAILABLE"], err
        assert err == ""

    @pytest.mark.parametrize(
        ("code", "message"),
        [
            # helper 自己失敗：agy 沒跑，文字裡的路徑或字樣都不能當成登入狀態
            (1, "[FAIL] reviewer isolation: [Errno 13] Permission denied: '/Users/sign-in/x'"),
            (1, "Error: Please sign in to view available models."),
            # agy 跑了，但錯誤與登入無關
            (LIST_AGY_FAILED_EXIT, "Error: open /Users/please sign in/x: permission denied"),
            (
                LIST_AGY_FAILED_EXIT,
                "Get https://example.invalid: 407 Proxy Authentication Required",
            ),
        ],
    )
    def test_dv_dt_070_unrelated_errors_are_not_a_missing_login(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        code: int,
        message: str,
    ) -> None:
        """DV-DT-070: 路徑名稱、proxy 錯誤或 helper 自己的失敗都不是「沒登入」→ UNKNOWN。"""
        self._helper(
            tmp_path,
            monkeypatch,
            f"import sys\nprint({message!r}, file=sys.stderr)\nsys.exit({code})\n",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"]
        assert "[WARN]" in capsys.readouterr().err

    @pytest.mark.parametrize("times_out", [True, False])
    def test_dv_dt_071_leftover_login_copy_is_reported_with_its_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        times_out: bool,
    ) -> None:
        """DV-DT-071: helper 回報刪不掉私有 HOME → 正常與逾時兩條路徑都要說明殘留在哪裡。

        路徑含空白與訊息用的分隔符號「；」時也要完整，否則會叫人刪錯目錄。同時要說明登入檢查
        沒有結論，不能只叫人刪檔。
        """
        leftover = tmp_path / "x；y z" / "agy-review-ab12"
        leftover.mkdir(parents=True)
        message = f"[FAIL] 無法清除隔離工作目錄 {leftover}；仍有暫存狀態需處理：原因"
        wait = "signal.signal(signal.SIGTERM, stop)\ntime.sleep(30)\n" if times_out else "stop()\n"
        code = CLEANUP_FAILED_UNFINISHED_EXIT if times_out else CLEANUP_FAILED_EXIT
        self._helper(
            tmp_path,
            monkeypatch,
            "import signal, sys, time\n"
            "def stop(*_):\n"
            f"    print('agy noise', {message!r}, sep='\\n', file=sys.stderr)\n"
            f"    sys.exit({code})\n" + wait,
        )
        monkeypatch.setattr(dv, "ISOLATION_TIMEOUT_SECS", 2.0)
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"]
        err = capsys.readouterr().err
        assert f"{leftover}\n" in err and "登入檔副本" in err
        assert "R1 可能失敗" in err
        assert "agy noise" not in err

    @pytest.mark.parametrize("code", [0, 1])
    @pytest.mark.parametrize("redirect", ["", " >&2"])
    @pytest.mark.parametrize("auth", ["onboarded", "key", "both"])
    def test_dv_dt_072_signed_out_everywhere_is_not_authed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        code: int,
        redirect: str,
        auth: str,
    ) -> None:
        """DV-DT-072: onboardingComplete 登出後仍是 true；一般環境就要求登入 → NOT_AUTHED。

        這時重新登入有效，不可回 ISOLATION_NO_LOGIN，也不必再跑隔離檢查。設了 API key 也一樣：
        agy 自己說要登入，就代表它沒有用那把 key。
        """
        called = tmp_path / "called"
        self._helper(tmp_path, monkeypatch, f"open({str(called)!r}, 'w')")
        secret = "sk-SECRET-VALUE-456"
        env = _fake_agy(
            tmp_path,
            f"echo 'Get https://x.invalid?key={secret}'{redirect}\n"
            f"echo 'Error: Please sign in to view available models.'{redirect}\nexit {code}",
        )
        if auth != "key":
            _write_onboarding(tmp_path, {"onboardingComplete": True})
        if auth != "onboarded":
            env["GEMINI_API_KEY"] = secret
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: NOT_AUTHED", "GEMINI_MODEL: NOT_CHECKED"]
        err = capsys.readouterr().err
        assert "登入" in err and secret not in err
        assert not called.exists()

    def test_dv_dt_073_isolated_success_does_not_upgrade_an_inconclusive_normal_query(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DV-DT-073: 一般環境查不出結論時仍要查隔離環境；隔離環境正常時維持 UNKNOWN。"""
        self._helper(tmp_path, monkeypatch, r"print('gemini-4-neon-high\tG')")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_fake_agy(tmp_path, "exit 1"), tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"]

    @pytest.mark.parametrize("normal_ok", [True, False])
    def test_dv_dt_074_isolated_sign_in_only_claims_what_was_checked(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        normal_ok: bool,
    ) -> None:
        """DV-DT-074: 一般環境沒查出結論時，不可說「一般環境沒有要求登入」或「重新登入沒用」。

        兩種情況都要停下來（R1 一定讀不到登入），但沒查出結論時可能是完全登出，要先查清楚。
        """
        self._helper(
            tmp_path,
            monkeypatch,
            f"import sys; print('Error: Please sign in'); sys.exit({LIST_AGY_FAILED_EXIT})",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        env = _agy_printing(tmp_path, _MODELS) if normal_ok else _fake_agy(tmp_path, "exit 1")
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ISOLATION_NO_LOGIN", "GEMINI_MODEL: NOT_CHECKED"]
        err = capsys.readouterr().err
        assert ("重新登入多半無效" in err) is normal_ok
        assert ("請先執行 `agy models`" in err) is not normal_ok
        assert "private_home()" in err

    @pytest.mark.parametrize(
        "last",
        [
            # agy 的輸出沒有換行，和 helper 的訊息接在同一行，還剛好含有同一句話
            "無法清除隔離工作目錄 {secret}；[FAIL] 無法清除隔離工作目錄 /x；仍有暫存狀態需處理：e",
            "{secret}",
            # 格式完全符合，但那個目錄不存在：不是 helper 說的殘留
            "[FAIL] 無法清除隔離工作目錄 /nowhere/agy-review-{secret}；仍有暫存狀態需處理：e",
        ],
    )
    def test_dv_dt_075_leftover_warning_never_repeats_agy_output(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        last: str,
    ) -> None:
        """DV-DT-075: 只有格式完全符合、且真的存在的目錄才印出來；其他一律用固定說明。"""
        secret = "sk-SECRET-VALUE-456"
        self._helper(
            tmp_path,
            monkeypatch,
            f"import sys; print({last.format(secret=secret)!r}, file=sys.stderr)\n"
            f"sys.exit({CLEANUP_FAILED_EXIT})\n",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        err = capsys.readouterr().err
        assert secret not in err
        assert "agy-review-*/scratch/home" in err and "/tmp" in err

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            (
                CLEANUP_FAILED_EXIT,
                ["GEMINI_AUTH: ISOLATION_NO_LOGIN", "GEMINI_MODEL: NOT_CHECKED"],
            ),
            # 查詢沒有完成（例如逾時）：半截的登入提示不是結論，只能警告
            (
                CLEANUP_FAILED_UNFINISHED_EXIT,
                ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"],
            ),
        ],
    )
    def test_dv_dt_076_cleanup_failure_keeps_the_login_result(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        code: int,
        expected: list[str],
    ) -> None:
        """DV-DT-076: 刪不掉副本時仍要回報登入結果，但只有查詢真的完成才能當成結論。"""
        self._helper(
            tmp_path,
            monkeypatch,
            "import sys\nprint('Error: Please sign in', '[FAIL] x', sep='\\n', file=sys.stderr)\n"
            f"sys.exit({code})\n",
        )
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        lines = dv.detect(_agy_printing(tmp_path, _MODELS), tmp_path, auth_only=True)
        assert lines[1:] == expected
        assert "登入檔副本" in capsys.readouterr().err

    def test_dv_dt_077_normal_missing_model_stays_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DV-DT-077: 一般環境就沒有釘選的模型 → 維持 MISSING（要停），不被隔離檢查改成 UNKNOWN。"""
        self._helper(tmp_path, monkeypatch, "raise SystemExit(1)")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        env = _agy_printing(tmp_path, "gemini-4-hydrogen-high\tGemini Hydrogen (High)\n")
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: MISSING"]

    @pytest.mark.parametrize("ending", ["kill -TERM $$", "exit 143"])
    def test_dv_dt_079_interrupted_normal_query_is_inconclusive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
    ) -> None:
        """DV-DT-079: 一般環境的 agy 印了登入提示後被訊號中止 → UNKNOWN，照樣查隔離環境。"""
        self._helper(tmp_path, monkeypatch, r"print('gemini-4-neon-high\tG')")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        env = _fake_agy(tmp_path, f"echo 'Error: Please sign in'\n{ending}")
        lines = dv.detect(env, tmp_path, auth_only=True)
        assert lines[1:] == ["GEMINI_AUTH: ONBOARDED", "GEMINI_MODEL: UNKNOWN"]

    def test_dv_dt_078_ctrl_c_during_grace_still_kills_and_warns(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """DV-DT-078: 寬限期間再按一次 Ctrl-C：終止 helper、說明殘留，而且不吞掉中斷。"""
        calls: list[str] = []

        class Interrupted:
            returncode = None

            def terminate(self) -> None:
                calls.append("terminate")

            def kill(self) -> None:
                calls.append("kill")

            def communicate(self, timeout: float) -> tuple[str, str]:
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            dv._stop_helper(Interrupted())
        assert calls == ["terminate", "kill"]
        assert "agy-review-*/scratch/home" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# End-to-end CLI
# --------------------------------------------------------------------------- #


def _fake_bin(bin_dir: Path, name: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    p = bin_dir / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)


def _run(home: Path, path: str, *args: str, extra_env: dict[str, str] | None = None):
    env = {"HOME": str(home), "PATH": path}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


class TestCli:
    def test_dv_dt_030_full_output_lines_in_order(self, tmp_path: Path) -> None:
        """DV-DT-030: 預設模式依序輸出 6 行；除 GEMINI_MODEL 外，前綴沿用舊 bash 區塊。"""
        bin_dir = tmp_path / "bin"
        _fake_bin(bin_dir, "codex")
        _fake_bin(bin_dir, "agy")
        (bin_dir / "agy").write_text("#!/bin/sh\nprintf 'gemini-4-neon-high\\tx\\n'\n")
        _write_onboarding(tmp_path, {"onboardingComplete": True})
        _write_settings(tmp_path, _agy_allow_entries(tmp_path))
        result = _run(tmp_path, str(bin_dir), extra_env={"OPENAI_API_KEY": "sk"})
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "CODEX: BINARY_OK",
            "CODEX_AUTH: KEY_SET",
            "GEMINI: BINARY_OK",
            "GEMINI_AUTH: ONBOARDED",
            # PATH 只有假的 bin，找不到沙箱程式，隔離檢查查不出結論
            "GEMINI_MODEL: UNKNOWN",
            "GEMINI_ALLOW_LIST: OK",
        ]

    def test_dv_dt_031_binaries_not_found(self, tmp_path: Path) -> None:
        """DV-DT-031: PATH 上沒有 codex／agy → NOT_FOUND（仍 exit 0：偵測結果不是錯誤）。"""
        empty = tmp_path / "empty"
        empty.mkdir()
        result = _run(tmp_path, str(empty))
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        assert "CODEX: NOT_FOUND" in lines
        assert "GEMINI: NOT_FOUND" in lines

    def test_dv_dt_032_auth_only(self, tmp_path: Path) -> None:
        """DV-DT-032: --auth-only（Step 0a warm path）只輸出兩行 auth 與一行模型狀態。"""
        empty = tmp_path / "empty"
        empty.mkdir()
        result = _run(tmp_path, str(empty), "--auth-only")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "CODEX_AUTH: NOT_AUTHED",
            "GEMINI_AUTH: NOT_AUTHED",
            "GEMINI_MODEL: NOT_CHECKED",
        ]

    @pytest.mark.parametrize("args", [(), ("--auth-only",)])
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (r"printf 'gemini-4-neon-high\tG\n'", "AVAILABLE"),
            (r"printf 'gemini-4-hydrogen-high\tG\n'", "MISSING"),
            ("exit 1", "UNKNOWN"),
        ],
    )
    def test_dv_dt_039_model_state_reaches_both_modes_with_exit_0(
        self, tmp_path: Path, body: str, expected: str, args: tuple[str, ...]
    ) -> None:
        """DV-DT-039: 完整模式與 --auth-only 都回報實際模型狀態，且一律 exit 0。"""
        if expected == "AVAILABLE":
            require_isolation()  # AVAILABLE 代表隔離環境也確認過，需要真的沙箱
        path = _fake_agy(tmp_path, body)["PATH"]
        result = _run(tmp_path, path, *args, extra_env={"GEMINI_API_KEY": "k"})
        assert result.returncode == 0, result.stderr
        assert f"GEMINI_MODEL: {expected}" in result.stdout.splitlines()

    def test_dv_dt_033_unknown_flag_is_usage_error(self, tmp_path: Path) -> None:
        """DV-DT-033: 未知參數 → exit 2，不輸出任何偵測結果。"""
        result = _run(tmp_path, os.defpath, "--bogus")
        assert result.returncode == 2
        assert result.stdout == ""

    def test_dv_dt_034_never_prints_key_value(self, tmp_path: Path) -> None:
        """DV-DT-034: 任何輸出都不得包含 key 本身（避免 key 進 session transcript）。"""
        secret = "sk-SECRET-VALUE-123"
        result = _run(
            tmp_path,
            os.defpath,
            extra_env={"CODEX_API_KEY": secret, "GEMINI_API_KEY": " " + secret},
        )
        assert secret not in result.stdout
        assert secret not in result.stderr

    def test_dv_dt_035_unhashable_allow_entry_end_to_end(self, tmp_path: Path) -> None:
        """DV-DT-035: allow 含 dict → 仍 exit 0、6 行齊全，最後一行 MISSING（不 traceback）。"""
        p = tmp_path / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"permissions": {"allow": [{"a": 1}]}}))
        result = _run(tmp_path, os.defpath)
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        assert len(lines) == 6
        assert lines[-1] == "GEMINI_ALLOW_LIST: MISSING"

    def test_dv_dt_036_non_utf8_settings_end_to_end(self, tmp_path: Path) -> None:
        """DV-DT-036: settings.json 不是 UTF-8 → exit 0、MISSING、stderr [WARN]。"""
        p = tmp_path / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_bytes(b'{"permissions": "\xb4\xfa"}')
        result = _run(tmp_path, os.defpath)
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        assert len(lines) == 6
        assert lines[-1] == "GEMINI_ALLOW_LIST: MISSING"
        assert "[WARN]" in result.stderr

    def test_dv_dt_037_non_utf8_onboarding_end_to_end(self, tmp_path: Path) -> None:
        """DV-DT-037: onboarding.json 不是 UTF-8 → exit 0、退回 env key 判斷、stderr [WARN]。"""
        p = _write_onboarding(tmp_path, "{}")
        p.write_bytes(b"\xff")
        empty = tmp_path / "empty"
        empty.mkdir()
        result = _run(tmp_path, str(empty), "--auth-only", extra_env={"GOOGLE_API_KEY": "k"})
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "CODEX_AUTH: NOT_AUTHED",
            "GEMINI_AUTH: KEY_SET",
            "GEMINI_MODEL: NOT_CHECKED",
        ]
        assert "[WARN]" in result.stderr

    def test_dv_dt_038_unreadable_dirs_end_to_end(self, tmp_path: Path) -> None:
        """DV-DT-038: ~/.codex 與 ~/.claude 都無權限 → exit 0、6 行齊全、NOT_AUTHED／MISSING。

        兩個檔案都要在 stderr 各留一行 [WARN]（不能因為讀不到就當成不存在而靜默）。
        """
        locked = [tmp_path / ".codex", tmp_path / ".claude"]
        for d in locked:
            d.mkdir()
        (tmp_path / ".codex" / "auth.json").write_text("{}")
        (tmp_path / ".claude" / "settings.json").write_text("{}")
        try:
            for d in locked:
                d.chmod(0)
            result = _run(tmp_path, os.defpath)
        finally:
            for d in locked:
                d.chmod(stat.S_IRWXU)
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        assert len(lines) == 6
        assert lines[1] == "CODEX_AUTH: NOT_AUTHED"
        assert lines[-1] == "GEMINI_ALLOW_LIST: MISSING"
        assert "auth.json" in result.stderr
        assert "settings.json" in result.stderr


SKILLS_DIR = SCRIPT.parent.parent.parent
WIRED_SKILL_MDS = [
    SKILLS_DIR / "pr-cycle-deep" / "SKILL.md",
    SKILLS_DIR / "mob-code-review-only" / "SKILL.md",
]
# 被 detect_voices.py 取代的舊 inline 偵測 bash 的特徵字串；任何一個回到 SKILL.md 就代表回流。
REMOVED_INLINE_MARKERS = [
    'echo "CODEX_AUTH:',
    'echo "GEMINI_AUTH:',
    'echo "GEMINI_ALLOW_LIST:',
    'echo "CODEX: BINARY_OK',
    "env | grep -qE",
]


class TestSkillMdWiring:
    @pytest.mark.parametrize("skill_md", WIRED_SKILL_MDS, ids=lambda p: p.parent.name)
    def test_dv_dt_040_skill_md_calls_script_not_inline_bash(self, skill_md: Path) -> None:
        """DV-DT-040: 兩份 SKILL.md 都呼叫 detect_voices.py，且不含舊 inline 偵測 bash 的特徵字串。

        只檢查字串層級的接線：script 名稱出現、舊區塊的 echo／env grep 形狀不出現。
        不驗證 agent 實際照做（那是執行期行為，文件測試證明不了）。
        """
        src = skill_md.read_text(encoding="utf-8")
        assert "detect_voices.py" in src
        for marker in REMOVED_INLINE_MARKERS:
            assert marker not in src, (
                f"{skill_md.parent.name}/SKILL.md 出現舊 inline 偵測：{marker}"
            )

    def test_dv_dt_042_skill_md_matches_output_contract(self, tmp_path: Path) -> None:
        """DV-DT-042: SKILL.md 寫的行數與 GEMINI_MODEL 輸出值、處理規則和腳本一致。

        行數寫錯時，agent 每次都會把正常輸出當成 script 失敗而停止。
        """
        src = WIRED_SKILL_MDS[0].read_text(encoding="utf-8")
        env = {"PATH": str(tmp_path)}
        full = len(dv.detect(env, tmp_path, auth_only=False))
        auth = len(dv.detect(env, tmp_path, auth_only=True))
        word = {5: "five", 6: "six", 7: "seven"}[full]
        assert f"It prints {word} lines" in src
        assert f"a line count other than {full} ({auth} with `--auth-only`)" in src
        assert f"not exactly {auth} lines" in src
        row = next(ln for ln in src.splitlines() if ln.startswith("| `GEMINI_MODEL:` |"))
        assert re.findall(r"`([A-Z_]+)`", row.split("|")[2]) == [
            "AVAILABLE",
            "MISSING",
            "UNKNOWN",
            "NOT_CHECKED",
        ]
        assert "`GEMINI_MODEL: MISSING` → also **stop**" in src
        assert "(`UNKNOWN` still counts" in src
        assert "wrong line count with exit 0" in src
        mob = WIRED_SKILL_MDS[1].read_text(encoding="utf-8")
        assert "Handle `GEMINI_MODEL: MISSING` and " in mob

    def test_dv_dt_043_isolation_no_login_has_its_own_branch(self) -> None:
        """DV-DT-043: ISOLATION_NO_LOGIN 在每個 Step 0 分支點都有處理，且不叫使用者重新登入。

        只寫在狀態表或 FAQ 不夠：agent 照分支做事，少一處就會落到「重新登入再試」的迴圈。
        """
        src = WIRED_SKILL_MDS[0].read_text(encoding="utf-8")
        step0 = src[src.index("### Step 0a") : src.index("MODE={{3-voice-full-mob | 2-voice-mob}}")]
        row = next(ln for ln in step0.splitlines() if ln.startswith("| `GEMINI_AUTH:` |"))
        assert re.findall(r"`([A-Z_]+)`", row.split("|")[2]) == [
            "ONBOARDED",
            "KEY_SET",
            "KEY_WHITESPACE_PREFIX",
            "ISOLATION_NO_LOGIN",
            "NOT_AUTHED",
        ]
        warm = step0[: step0.index("### Step 0b")]
        assert "`GEMINI_AUTH: ISOLATION_NO_LOGIN` → re-run **0b** without re-login" in warm
        assert (
            "`GEMINI_AUTH: ISOLATION_NO_LOGIN` → also **stop**, but never ask for re-login" in step0
        )
        assert "`agy_isolate.py` `private_home()`, or no Gemini this run" in step0
        assert "nor `GEMINI_AUTH: ISOLATION_NO_LOGIN`: never cache a one-run skip" in step0
        for path in WIRED_SKILL_MDS:
            text = path.read_text(encoding="utf-8")
            zero = next(ln for ln in text.splitlines() if ln.startswith("| 0 (no auth failures;"))
            assert "`GEMINI_MODEL: MISSING` or `GEMINI_AUTH: ISOLATION_NO_LOGIN`" in zero, path
        mob = WIRED_SKILL_MDS[1].read_text(encoding="utf-8")
        assert "and `GEMINI_AUTH: ISOLATION_NO_LOGIN` as `/pr-cycle-deep` does" in mob

    def test_dv_dt_041_step_0a_uses_auth_only(self) -> None:
        """DV-DT-041: pr-cycle-deep Step 0a warm path 實際呼叫 `detect_voices.py --auth-only`。

        比對完整的 `python3 ~/.agents/...` 呼叫字串，而不是只找 `--auth-only`——
        allow-list 說明段落也含 `detect_voices.py --auth-only`（`/Users/<you>/` 形式），
        只找片段的話 Step 0a 呼叫被刪掉測試仍會綠。
        """
        src = WIRED_SKILL_MDS[0].read_text(encoding="utf-8")
        assert "python3 ~/.agents/skills/pr-cycle-deep/scripts/detect_voices.py --auth-only" in src
