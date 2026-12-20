"""FUG: fleet-usage-guard 的 transcript 成本估算與觸發測試。

Test ID 規則見 .claude/rules/09-test-conventions.md。

覆蓋對映（Issue #421）：
- 06:00 UTC 已知高用量小時 $72.26/hr：FUG-DT-001（issue #421 當初以舊的 opus-5 $15/$75 算出 $216.78；
  2026-09-30 依官方定價 $5/$25 修正，所有項目等比例為 1/3）
- 04:00 UTC 已知低用量小時 $0.18/hr：FUG-DT-002
- (message.id, requestId) 去重不可移除：FUG-DT-003
- Claude Fable 特價、context suffix、視窗與全 pricing formula：FUG-DT-004..009
- 未定價 model、未知 qualifier、缺欄位與非 object usage 不得靜默通過：FUG-EG-001..004, FUG-EG-007
- 不一致 signature 的重複 request 排除且回報 incomplete：FUG-EG-005
- 高用量超標 + 未定價 model 並存時超標判定不得被 incomplete 壓過：FUG-EG-006
- 官方定價頁現行價格（opus-5-5、sonnet-5、opus 家族、mythos-5-1、sonnet-4-6）：FUG-DT-010..016
- Fable 5.2 全部 token 類別與 `[1m]` suffix（Issue #653）：FUG-DT-017..018
- Claude Fable 5 標準價（不經 fallback）：FUG-DT-019
- Sonnet 5.5 cache read 倍率、Mythos 5.2 全部 token 類別（Issue #711）：FUG-DT-020..021
- CLI 輸出可供 skill 決定廣播，設定缺失／時間戳無效會 fail loud：FUG-ST-001..002 / FUG-VL-001
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = (
    REPO_ROOT
    / "plugins"
    / "harness"
    / "skills"
    / "fleet-usage-guard"
    / "scripts"
    / "fleet_usage_guard.py"
)
_FIXTURES = Path(__file__).parent / "fixtures" / "fleet_usage_guard"
_DEFAULT_USAGE = object()

_spec = importlib.util.spec_from_file_location("fleet_usage_guard", _SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None
fleet_usage_guard = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("fleet_usage_guard", fleet_usage_guard)
_spec.loader.exec_module(fleet_usage_guard)


def _at(hour: int) -> datetime:
    return datetime(2026, 9, 3, hour, tzinfo=UTC)


def _write_usage_row(
    path: Path,
    *,
    model: str,
    cache_read_tokens: int,
    message_id: str = "msg_test",
    request_id: str = "req_test",
    timestamp: str = "2026-09-03T06:30:00Z",
    usage_override: object = _DEFAULT_USAGE,
) -> None:
    usage: object = (
        {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": cache_read_tokens,
            "cache_creation_input_tokens": 0,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 0,
                "ephemeral_1h_input_tokens": 0,
            },
        }
        if usage_override is _DEFAULT_USAGE
        else usage_override
    )
    row = {
        "type": "assistant",
        "timestamp": timestamp,
        "requestId": request_id,
        "message": {
            "id": message_id,
            "model": model,
            "role": "assistant",
            "content": [],
            "usage": usage,
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")


class TestKnownHourlyControls:
    def test_fug_dt_001_high_usage_hour_triggers_at_known_cost(self) -> None:
        """FUG-DT-001: 06:00 UTC replay 為 $72.26/hr，超過 $50/hr。"""
        result = fleet_usage_guard.evaluate_burn_rate(
            _FIXTURES,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "burn_rate_exceeded"
        assert result.estimated_cost_usd == Decimal("72.26")
        assert result.estimated_usd_per_hour == Decimal("72.26")

    def test_fug_dt_002_low_usage_hour_does_not_trigger(self) -> None:
        """FUG-DT-002: 04:00 UTC replay 為 $0.18/hr，不得誤觸發。"""
        result = fleet_usage_guard.evaluate_burn_rate(
            _FIXTURES,
            now=_at(5),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.18")
        assert result.estimated_usd_per_hour == Decimal("0.18")
        assert fleet_usage_guard.build_broadcast_message(result) is None

    def test_fug_dt_003_duplicate_rows_do_not_inflate_known_cost(self) -> None:
        """FUG-DT-003: 移除 request 去重會把 $72.26 高估為 $77.26 並讓此測試變紅。"""
        result = fleet_usage_guard.evaluate_burn_rate(
            _FIXTURES,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.rows_with_usage == 155
        assert result.unique_requests == 145
        assert result.duplicate_rows == 10
        assert result.estimated_cost_usd == Decimal("72.26")


class TestPricingRules:
    def test_fug_dt_004_fable_5_1_cache_read_uses_quarter_standard_rate(
        self, tmp_path: Path
    ) -> None:
        """FUG-DT-004: Fable 5.1 cache read 是 input 的 0.025x，而非標準 0.1x。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-1",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("1"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.25")

    def test_fug_dt_005_short_window_extrapolates_to_hourly_rate(self, tmp_path: Path) -> None:
        """FUG-DT-005: 30 分鐘內 $0.25 外推為 $0.50/hr。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-1",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=datetime(2026, 9, 3, 6, 45, tzinfo=UTC),
            window_minutes=30,
            threshold_usd_per_hour=Decimal("0.4"),
        )

        assert result.status == "burn_rate_exceeded"
        assert result.estimated_cost_usd == Decimal("0.25")
        assert result.estimated_usd_per_hour == Decimal("0.50")

    def test_fug_eg_001_unknown_model_is_measurement_incomplete(self, tmp_path: Path) -> None:
        """FUG-EG-001: 未定價 model 的部分金額不得被當作低於閾值。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-unknown-9000",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "measurement_incomplete"
        assert result.unpriced_models == ("claude-unknown-9000",)
        assert fleet_usage_guard.build_broadcast_message(result) is None

    def test_fug_dt_006_fable_5_2_has_its_own_cache_read_rate(self, tmp_path: Path) -> None:
        """FUG-DT-006: Fable 5.2 的 input 是 $8，cache read 是 0.025x，即 $0.20 / MTok。

        官方定價頁：Fable 5.2 的 cache hit 為 $0.20 / MTok，且與 5.1 同為 0.025x 倍率。
        若價格表缺這一列，長前綴比對會落到 claude-fable-5（$10、0.1x），算成 $1.00（issue #653）。
        """
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-2",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("0.5"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.20")

    def test_fug_dt_017_fable_5_2_prices_every_token_class(self, tmp_path: Path) -> None:
        """FUG-DT-017: Fable 5.2 各類 token 都用自己的價格，不落到 claude-fable-5。

        各 1M token：input $8 + output $40 + cache read $0.20 + 5m write $10 + 1h write $16
        （官方定價頁；寫入倍率 1.25x / 2x 與其他 model 相同）。
        """
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-2",
            cache_read_tokens=0,
            usage_override={
                "input_tokens": 1_000_000,
                "output_tokens": 1_000_000,
                "cache_read_input_tokens": 1_000_000,
                "cache_creation_input_tokens": 2_000_000,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 1_000_000,
                    "ephemeral_1h_input_tokens": 1_000_000,
                },
            },
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("1000"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("74.20")

    def test_fug_dt_018_context_suffix_preserves_fable_5_2_pricing(self, tmp_path: Path) -> None:
        """FUG-DT-018: `[1m]` context suffix 不得讓 Fable 5.2 落到 claude-fable-5 的價格。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-2[1m]",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("1"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.20")

    def test_fug_dt_019_fable_5_keeps_standard_price(self, tmp_path: Path) -> None:
        """FUG-DT-019: claude-fable-5 維持 input $10 + output $50 + cache read $1（各 1M）。"""
        cost = _single_row_cost(
            tmp_path, "claude-fable-5", _io_usage(1_000_000, 1_000_000, 1_000_000)
        )
        assert cost == Decimal("61.00")

    def test_fug_eg_002_missing_core_counters_is_measurement_incomplete(
        self, tmp_path: Path
    ) -> None:
        """FUG-EG-002: 空 usage object 不得被當成零成本有效 request。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-opus-5",
            cache_read_tokens=0,
            usage_override={},
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "measurement_incomplete"
        assert result.invalid_recent_rows == 1

    def test_fug_dt_007_context_suffix_preserves_fable_5_1_discount(self, tmp_path: Path) -> None:
        """FUG-DT-007: `[1m]` context suffix 不得讓 Fable 5.1 落到標準價。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-fable-5-1[1m]",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("1"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.25")

    def test_fug_eg_004_unknown_model_suffix_is_measurement_incomplete(
        self, tmp_path: Path
    ) -> None:
        """FUG-EG-004: 僅已知 context suffix 可沿用基礎 model 定價。"""
        model = "claude-opus-5[unpriced-preview]"
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model=model,
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("100"),
        )

        assert result.status == "measurement_incomplete"
        assert result.unpriced_models == (model,)

    def test_fug_eg_007_word_only_qualifier_is_measurement_incomplete(self, tmp_path: Path) -> None:
        """FUG-EG-007: 非數值 context qualifier（如 [beta]）不得沿用基礎 model 定價。"""
        model = "claude-opus-5[beta]"
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model=model,
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("100"),
        )

        assert result.status == "measurement_incomplete"
        assert result.unpriced_models == (model,)

    def test_fug_dt_009_numeric_context_suffix_inherits_base_pricing(self, tmp_path: Path) -> None:
        """FUG-DT-009: 數值 context suffix（如 [200k]）沿用基礎 model 定價。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-opus-5[200k]",
            cache_read_tokens=1_000_000,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("100"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("0.50")

    def test_fug_dt_008_all_pricing_terms_contribute_to_exact_cost(self, tmp_path: Path) -> None:
        """FUG-DT-008: input/output/read/5m-write/1h-write 任何一項消失都會變紅。"""
        usage = {
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
            "cache_read_input_tokens": 1_000_000,
            "cache_creation_input_tokens": 2_000_000,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 1_000_000,
                "ephemeral_1h_input_tokens": 1_000_000,
            },
        }
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-opus-5",
            cache_read_tokens=0,
            usage_override=usage,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("200"),
        )

        assert result.status == "below_threshold"
        assert result.estimated_cost_usd == Decimal("46.75")

    def test_fug_eg_003_non_object_usage_is_measurement_incomplete(self, tmp_path: Path) -> None:
        """FUG-EG-003: `usage: null` 不得被當成沒有 usage 的普通 row。"""
        _write_usage_row(
            tmp_path / "project" / "session.jsonl",
            model="claude-opus-5",
            cache_read_tokens=0,
            usage_override=None,
        )

        result = fleet_usage_guard.evaluate_burn_rate(
            tmp_path,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "measurement_incomplete"
        assert result.invalid_recent_rows == 1


def _io_usage(input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cache_read_tokens,
        "cache_creation_input_tokens": 0,
        "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
    }


def _single_row_cost(tmp_path: Path, model: str, usage: dict[str, Any]) -> Decimal:
    _write_usage_row(
        tmp_path / "project" / "session.jsonl",
        model=model,
        cache_read_tokens=0,
        usage_override=usage,
    )
    result = fleet_usage_guard.evaluate_burn_rate(
        tmp_path,
        now=_at(7),
        window_minutes=60,
        threshold_usd_per_hour=Decimal("1000"),
    )
    assert result.status == "below_threshold", result
    return result.estimated_cost_usd


class TestCurrentListPrices:
    """官方定價頁（2026-12-19 查核）的價格與 cache read 倍率。"""

    def test_fug_dt_010_opus_5_5_prices_at_4_20_not_opus_5(self, tmp_path: Path) -> None:
        """FUG-DT-010: opus-5-5 以 $4/$20 計價，不得落到 claude-opus-5 前綴。"""
        cost = _single_row_cost(tmp_path, "claude-opus-5-5", _io_usage(1_000_000, 1_000_000))
        assert cost == Decimal("24.00")

    def test_fug_dt_011_opus_5_5_cache_read_uses_own_multiplier(self, tmp_path: Path) -> None:
        """FUG-DT-011: opus-5-5 cache read 為 input 的 0.05x（$0.20/MTok）。"""
        cost = _single_row_cost(tmp_path, "claude-opus-5-5", _io_usage(0, 0, 1_000_000))
        assert cost == Decimal("0.20")

    def test_fug_dt_012_sonnet_5_prices_at_2_10(self, tmp_path: Path) -> None:
        """FUG-DT-012: sonnet-5 為 $2/$10（不是舊的 $3/$15）。"""
        cost = _single_row_cost(tmp_path, "claude-sonnet-5", _io_usage(1_000_000, 1_000_000))
        assert cost == Decimal("12.00")

    def test_fug_dt_013_opus_family_prices_at_5_25(self, tmp_path: Path) -> None:
        """FUG-DT-013: opus-5 / 4-8 / 4-7 / 4-6 皆為 $5/$25（不是 $15/$75）。"""
        for index, model in enumerate(
            ("claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6")
        ):
            cost = _single_row_cost(tmp_path / str(index), model, _io_usage(1_000_000, 1_000_000))
            assert cost == Decimal("30.00"), model

    def test_fug_dt_014_mythos_5_1_suffix_uses_quarter_cache_rate(self, tmp_path: Path) -> None:
        """FUG-DT-014: `[1m]` 後綴的 mythos-5-1 仍用自己的 0.025x cache read。"""
        cost = _single_row_cost(tmp_path, "claude-mythos-5-1[1m]", _io_usage(0, 0, 1_000_000))
        assert cost == Decimal("0.25")

    def test_fug_dt_015_opus_5_5_context_suffix_resolves(self, tmp_path: Path) -> None:
        """FUG-DT-015: `claude-opus-5-5[1m]` 仍解析到 opus-5-5 定價。"""
        cost = _single_row_cost(tmp_path, "claude-opus-5-5[1m]", _io_usage(1_000_000, 0, 1_000_000))
        assert cost == Decimal("4.20")

    def test_fug_dt_016_sonnet_4_6_is_priced(self, tmp_path: Path) -> None:
        """FUG-DT-016: sonnet-4-6 以 $3/$15 計價，不是未定價 model。"""
        cost = _single_row_cost(tmp_path, "claude-sonnet-4-6", _io_usage(1_000_000, 1_000_000))
        assert cost == Decimal("18.00")

    def test_fug_dt_020_sonnet_5_5_cache_read_uses_own_multiplier(self, tmp_path: Path) -> None:
        """FUG-DT-020: sonnet-5-5 cache read 為 $0.10/MTok（0.05x）；sonnet-5 仍為 $0.20（0.1x）。"""
        usage = _io_usage(0, 0, 1_000_000)
        for index, (model, expected) in enumerate(
            (
                ("claude-sonnet-5-5", "0.10"),
                ("claude-sonnet-5-5[1m]", "0.10"),
                ("claude-sonnet-5", "0.20"),
            )
        ):
            cost = _single_row_cost(tmp_path / str(index), model, usage)
            assert cost == Decimal(expected), model

    def test_fug_dt_021_mythos_5_2_prices_every_token_class(self, tmp_path: Path) -> None:
        """FUG-DT-021: mythos-5-2 用自己的牌價，不落到 claude-mythos-5 的 $10/$50。

        各 1M token：input $8 + output $40 + cache read $0.20 + 5m write $10 + 1h write $16。
        """
        usage = _io_usage(1_000_000, 1_000_000, 1_000_000)
        usage["cache_creation_input_tokens"] = 2_000_000
        usage["cache_creation"] = {
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        }
        for index, model in enumerate(("claude-mythos-5-2", "claude-mythos-5-2[1m]")):
            assert _single_row_cost(tmp_path / str(index), model, usage) == Decimal("74.20"), model


class TestSkillContract:
    def test_fug_st_001_cli_emits_distinct_burn_rate_broadcast(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """FUG-ST-001: CLI 超標時以專用 exit code 與 burn-rate 理由交給 skill 廣播。"""
        config = tmp_path / "fleet-usage-guard.json"
        config.write_text(
            json.dumps({"window_minutes": 60, "max_usd_per_hour": 50}),
            encoding="utf-8",
        )

        exit_code = fleet_usage_guard.main(
            [
                "--config",
                str(config),
                "--projects-dir",
                str(_FIXTURES),
                "--now",
                "2026-09-03T07:00:00Z",
            ]
        )

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == fleet_usage_guard.EXIT_BURN_RATE_EXCEEDED
        assert payload["reason"] == "burn_rate"
        assert payload["estimated_usd_per_hour"] == 72.26
        assert "燒錢速率" in payload["broadcast_message"]
        assert "$72.26/hr" in payload["broadcast_message"]
        assert "不是額度" in payload["broadcast_message"]

    def test_fug_st_002_timezone_less_recent_usage_exits_incomplete(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """FUG-ST-002: 近期 transcript 的 timezone-less timestamp 必須 exit 3。"""
        projects_dir = tmp_path / "projects"
        _write_usage_row(
            projects_dir / "project" / "session.jsonl",
            model="claude-opus-5",
            cache_read_tokens=1_000_000,
            timestamp="2026-09-03T06:30:00",
        )
        config = tmp_path / "fleet-usage-guard.json"
        config.write_text(
            json.dumps({"window_minutes": 60, "max_usd_per_hour": 50}),
            encoding="utf-8",
        )

        exit_code = fleet_usage_guard.main(
            [
                "--config",
                str(config),
                "--projects-dir",
                str(projects_dir),
                "--now",
                "2026-09-03T07:00:00Z",
            ]
        )

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == fleet_usage_guard.EXIT_MEASUREMENT_INCOMPLETE
        assert payload["status"] == "measurement_incomplete"
        assert payload["invalid_recent_rows"] == 1

    def test_fug_vl_001_missing_config_fails_loud(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """FUG-VL-001: 沒有使用者閾值設定時，不得套用隱藏預設值。"""
        exit_code = fleet_usage_guard.main(
            [
                "--config",
                str(tmp_path / "missing.json"),
                "--projects-dir",
                str(_FIXTURES),
            ]
        )

        payload = json.loads(capsys.readouterr().err)
        assert exit_code == fleet_usage_guard.EXIT_CONFIG_ERROR
        assert payload["status"] == "config_error"
        assert "config not found" in payload["error"]


class TestEdgeCaseDedup:
    def test_fug_eg_005_inconsistent_signatures_excluded_and_flagged(self, tmp_path: Path) -> None:
        """FUG-EG-005: 同 (message.id, requestId) 但 token 不同時排除並回報 incomplete。"""
        projects = tmp_path / "projects"
        transcript = projects / "project" / "session.jsonl"
        transcript.parent.mkdir(parents=True)
        row_a = json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-09-03T06:30:00Z",
                "requestId": "req_dup",
                "message": {
                    "id": "msg_dup",
                    "model": "claude-opus-5",
                    "role": "assistant",
                    "content": [],
                    "usage": {
                        "input_tokens": 1000,
                        "output_tokens": 500,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                        "cache_creation": {
                            "ephemeral_5m_input_tokens": 0,
                            "ephemeral_1h_input_tokens": 0,
                        },
                    },
                },
            }
        )
        row_b = json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-09-03T06:31:00Z",
                "requestId": "req_dup",
                "message": {
                    "id": "msg_dup",
                    "model": "claude-opus-5",
                    "role": "assistant",
                    "content": [],
                    "usage": {
                        "input_tokens": 2000,
                        "output_tokens": 500,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                        "cache_creation": {
                            "ephemeral_5m_input_tokens": 0,
                            "ephemeral_1h_input_tokens": 0,
                        },
                    },
                },
            }
        )
        transcript.write_text(row_a + "\n" + row_b + "\n", encoding="utf-8")

        result = fleet_usage_guard.evaluate_burn_rate(
            projects,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.inconsistent_requests == 1
        assert result.status == "measurement_incomplete"
        assert result.estimated_cost_usd == Decimal(0)

    def test_fug_eg_006_breach_wins_over_incomplete_measurement(self, tmp_path: Path) -> None:
        """FUG-EG-006: 高用量超標同時有未定價 model 時，超標判定優先。"""
        projects = tmp_path / "projects"
        transcript = projects / "project" / "session.jsonl"
        transcript.parent.mkdir(parents=True)
        high_cost_row = json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-09-03T06:30:00Z",
                "requestId": "req_expensive",
                "message": {
                    "id": "msg_expensive",
                    "model": "claude-opus-5",
                    "role": "assistant",
                    "content": [],
                    "usage": {
                        "input_tokens": 10_000_000,
                        "output_tokens": 5_000_000,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                        "cache_creation": {
                            "ephemeral_5m_input_tokens": 0,
                            "ephemeral_1h_input_tokens": 0,
                        },
                    },
                },
            }
        )
        unpriced_row = json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-09-03T06:31:00Z",
                "requestId": "req_unknown",
                "message": {
                    "id": "msg_unknown",
                    "model": "claude-mystery-99",
                    "role": "assistant",
                    "content": [],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                        "cache_creation": {
                            "ephemeral_5m_input_tokens": 0,
                            "ephemeral_1h_input_tokens": 0,
                        },
                    },
                },
            }
        )
        transcript.write_text(high_cost_row + "\n" + unpriced_row + "\n", encoding="utf-8")

        result = fleet_usage_guard.evaluate_burn_rate(
            projects,
            now=_at(7),
            window_minutes=60,
            threshold_usd_per_hour=Decimal("50"),
        )

        assert result.status == "burn_rate_exceeded"
        assert result.unpriced_models == ("claude-mystery-99",)
        assert result.estimated_usd_per_hour > Decimal("50")
