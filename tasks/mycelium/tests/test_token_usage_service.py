"""測試 token_usage_service：transcript 定位、usage 加總、成本計算、optimization notes。

_project_slug_for_cwd() 直接把字面 cwd 路徑的 `/` 和 `.` 都換成 `-`，不解析 git
repo 根目錄（實測驗證跟 Claude Code 真實的 `~/.claude/projects/<slug>/` 命名一致，
見 TestProjectSlugForCwd）。測試直接用同一條轉換規則建構假的
`~/.claude/projects/<slug>/` 目錄。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tasks.mycelium.token_usage_service import (
    _PRICING_KEYS_LONGEST_FIRST,
    _PRICING_USD_PER_1M,
    TokenUsageReport,
    UsageAccumulator,
    _accumulate_usage_by_model,
    _count_tool_uses,
    _find_subagent_transcripts,
    _generate_optimization_notes,
    _model_cost,
    _normalize_model_id,
    _project_slug_for_cwd,
    compute_auto_token_fields,
    compute_token_usage_report,
    find_current_transcript,
)


def _slug_for(cwd: Path) -> str:
    """跟 _project_slug_for_cwd() 的轉換規則一致（測試用）。"""
    return re.sub(r"[/\\.]", "-", str(cwd))


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _assistant_message(
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_creation_5m: int = 0,
    cache_creation_1h: int = 0,
    cwd: str | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "message": {
            "role": "assistant",
            "model": model,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": cache_read_tokens,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": cache_creation_5m,
                    "ephemeral_1h_input_tokens": cache_creation_1h,
                },
            },
        }
    }
    if cwd is not None:
        record["cwd"] = cwd
    return record


def _tool_use_message(*tool_names: str, cwd: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "name": name} for name in tool_names],
        }
    }
    if cwd is not None:
        record["cwd"] = cwd
    return record


class TestNormalizeModelId:
    def test_toksvc_dt_001_exact_match_passthrough(self) -> None:
        """TOKSVC-DT-001：定價表已有的 model id 原樣回傳。"""
        assert _normalize_model_id("claude-sonnet-5") == "claude-sonnet-5"

    def test_toksvc_dt_002_context_mode_suffix_stripped(self) -> None:
        """TOKSVC-DT-002：`[1m]` 這類 context-mode 後綴會被去掉。"""
        assert _normalize_model_id("claude-opus-4-8[1m]") == "claude-opus-4-8"

    def test_toksvc_dt_003_dated_snapshot_prefix_matched(self) -> None:
        """TOKSVC-DT-003：dated snapshot（如 -20251001）比對回 undated 定價表 key。"""
        assert _normalize_model_id("claude-haiku-4-5-20251001") == "claude-haiku-4-5"

    def test_toksvc_dt_004_unknown_model_passthrough(self) -> None:
        """TOKSVC-DT-004：定價表沒有的 model 原樣回傳（讓呼叫端判斷 unpriced）。"""
        assert _normalize_model_id("claude-unknown-9000") == "claude-unknown-9000"

    def test_toksvc_dt_013_opus_5_5_not_swallowed_by_opus_5(self) -> None:
        """TOKSVC-DT-013：opus-5-5 不得被 opus-5 前綴吃掉（含後綴與 dated 形式）。"""
        assert _normalize_model_id("claude-opus-5-5") == "claude-opus-5-5"
        assert _normalize_model_id("claude-opus-5-5[1m]") == "claude-opus-5-5"
        assert _normalize_model_id("claude-opus-5-5-20260901") == "claude-opus-5-5"
        assert _normalize_model_id("claude-opus-5-20260101") == "claude-opus-5"

    def test_toksvc_dt_015_prefix_lookup_order_is_longest_first(self) -> None:
        """TOKSVC-DT-015：前綴比對順序中，較長的 key 一定排在它的前綴 key 之前。

        不依賴 dict 的插入順序：日後有人把 claude-opus-5 寫在 claude-opus-5-5 前面，
        dated snapshot 仍不得被較短的 key 搶先命中。
        """
        order = {key: index for index, key in enumerate(_PRICING_KEYS_LONGEST_FIRST)}
        assert set(order) == set(_PRICING_USD_PER_1M)
        for longer in order:
            for shorter in order:
                if longer.startswith(shorter + "-"):
                    assert order[longer] < order[shorter], (longer, shorter)

    def test_toksvc_dt_014_new_models_are_priced(self) -> None:
        """TOKSVC-DT-014：opus-5 與各個 5-x 點版本都在定價表內（不靠前綴 fallback）。"""
        for model in (
            "claude-opus-5",
            "claude-opus-5-5",
            "claude-fable-5-1",
            "claude-fable-5-2",
            "claude-mythos-5-1",
            "claude-mythos-5-2",
            "claude-sonnet-5-5",
        ):
            assert model in _PRICING_USD_PER_1M, model
            assert _model_cost(model, UsageAccumulator(input_tokens=1)).priced is True, model


class TestProjectSlugForCwd:
    """回歸測試：linked worktree 的 slug 不可收斂到主 repo 根目錄，`.` 也要換成 `-`。

    這兩個規則都是實測 `~/.claude/projects/` 目錄命名反推出來的（不是文件記載的
    官方行為）：Claude Code 用「目前所在的字面 cwd」當 slug 來源，
    `/.claude/` 會變成 `--claude-`（`.` 也被換成 `-`，不是只換 `/`）。
    """

    def test_toksvc_dt_005_slash_and_dot_both_replaced(self) -> None:
        """TOKSVC-DT-005：`.` 和 `/` 都要換成 `-`，不是只換 `/`。"""
        cwd = Path("/Users/howie/Workspace/github/yibi-stack/.claude/worktrees/my-feature")
        assert _project_slug_for_cwd(cwd) == (
            "-Users-howie-Workspace-github-yibi-stack--claude-worktrees-my-feature"
        )

    def test_toksvc_dt_006_real_git_worktree_slug_does_not_collapse_to_main_repo(
        self, tmp_path: Path
    ) -> None:
        """TOKSVC-DT-006：對一個真實的 git worktree 呼叫，slug 不可收斂成主 repo 根目錄的 slug。

        用真的 `git init` + `git worktree add` 建構，確保這個測試真正踩過
        `git -C <path> rev-parse --git-common-dir` 會成功解析的那條路徑——如果日後
        有人不小心把 git-common-dir 解析邏輯加回來，這裡會失敗（純假路徑測試不會，
        因為假路徑會讓 git 指令失敗、直接落到「用 cwd 本身」的 fallback，跟修好後的
        正確行為表面上一樣，蓋不住這個 bug class）。

        這是這個函式最核心的正確性要求：如果 worktree 被錯誤收斂成主 repo 的 slug，
        `find_current_transcript` 會去錯的 `~/.claude/projects/<slug>/` 目錄找，
        永遠找不到（或更糟，找到主 repo 裡其他不相關 session 的舊 transcript）。
        """
        import os
        import subprocess  # nosec B404

        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        main_repo = tmp_path / "main-repo"
        main_repo.mkdir()
        subprocess.run(  # nosec B603 B607
            ["git", "init", "-q", str(main_repo)], check=True, timeout=10
        )
        subprocess.run(  # nosec B603 B607
            ["git", "-C", str(main_repo), "commit", "-q", "--allow-empty", "-m", "init"],
            check=True,
            timeout=10,
            env=git_env,
        )
        worktree = tmp_path / "worktrees" / "my-feature"
        worktree.parent.mkdir()
        subprocess.run(  # nosec B603 B607
            [
                "git",
                "-C",
                str(main_repo),
                "worktree",
                "add",
                "-q",
                "-b",
                "my-feature",
                str(worktree),
            ],
            check=True,
            timeout=10,
        )

        assert _project_slug_for_cwd(worktree) != _project_slug_for_cwd(main_repo)
        assert _project_slug_for_cwd(worktree) == _slug_for(worktree)


class TestFindCurrentTranscript:
    def test_toksvc_st_001_found_single_match(self, tmp_path: Path) -> None:
        """TOKSVC-ST-001：cwd 相符且唯一時回傳 found。"""
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        transcript = projects_dir / slug / "session-a.jsonl"
        _write_jsonl(
            transcript,
            [_assistant_message("claude-sonnet-5", cwd=str(working_dir))],
        )

        result = find_current_transcript(working_dir, projects_dir=projects_dir)
        assert result.status == "found"
        assert result.path == transcript

    def test_toksvc_st_002_not_found_when_project_dir_missing(self, tmp_path: Path) -> None:
        """TOKSVC-ST-002：project transcript 目錄不存在時回傳 not_found。"""
        working_dir = (tmp_path / "repo").resolve()
        result = find_current_transcript(working_dir, projects_dir=tmp_path / "projects")
        assert result.status == "not_found"

    def test_toksvc_st_003_not_found_when_no_cwd_match(self, tmp_path: Path) -> None:
        """TOKSVC-ST-003：有 transcript 但 cwd 不相符時回傳 not_found。"""
        working_dir = (tmp_path / "repo").resolve()
        other_dir = (tmp_path / "other-repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [_assistant_message("claude-sonnet-5", cwd=str(other_dir))],
        )

        result = find_current_transcript(working_dir, projects_dir=projects_dir)
        assert result.status == "not_found"

    def test_toksvc_eg_002_matches_on_last_cwd_not_first(self, tmp_path: Path) -> None:
        """TOKSVC-EG-002：session 中途換過 cwd（如呼叫 EnterWorktree）時，要比對
        最後一筆記錄的 cwd，不是第一筆——否則正在使用中的 worktree session 會被
        排除在候選之外（真實踩過的 bug：這個 repo 自己的 session transcript 第一筆
        cwd 是 EnterWorktree 前的主 repo根目錄，但呼叫這個函式當下 cwd 早已是
        worktree 路徑）。"""
        old_dir = (tmp_path / "main-repo").resolve()
        new_dir = (tmp_path / "main-repo" / ".claude" / "worktrees" / "my-feature").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(new_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [
                _assistant_message("claude-sonnet-5", cwd=str(old_dir)),
                _assistant_message("claude-sonnet-5", cwd=str(new_dir)),
            ],
        )

        result = find_current_transcript(new_dir, projects_dir=projects_dir)
        assert result.status == "found"

    def test_toksvc_eg_001_ambiguous_when_mtimes_close(self, tmp_path: Path) -> None:
        """TOKSVC-EG-001：兩個候選檔案 mtime 太接近時回傳 ambiguous，不硬猜。"""
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        record = [_assistant_message("claude-sonnet-5", cwd=str(working_dir))]
        _write_jsonl(projects_dir / slug / "session-a.jsonl", record)
        _write_jsonl(projects_dir / slug / "session-b.jsonl", record)

        result = find_current_transcript(
            working_dir, projects_dir=projects_dir, ambiguity_window_seconds=3600.0
        )
        assert result.status == "ambiguous"


class TestAccumulateUsageByModel:
    def test_toksvc_st_004_sums_across_multiple_records(self, tmp_path: Path) -> None:
        """TOKSVC-ST-004：同一 model 多筆記錄的 usage 會加總。"""
        path = tmp_path / "t.jsonl"
        _write_jsonl(
            path,
            [
                _assistant_message("claude-sonnet-5", input_tokens=100, output_tokens=10),
                _assistant_message("claude-sonnet-5", input_tokens=50, output_tokens=5),
            ],
        )
        result = _accumulate_usage_by_model(path)
        assert result["claude-sonnet-5"].input_tokens == 150
        assert result["claude-sonnet-5"].output_tokens == 15

    def test_toksvc_st_005_separates_by_model(self, tmp_path: Path) -> None:
        """TOKSVC-ST-005：不同 model 的 usage 分開累加。"""
        path = tmp_path / "t.jsonl"
        _write_jsonl(
            path,
            [
                _assistant_message("claude-sonnet-5", input_tokens=100),
                _assistant_message("claude-opus-4-8", input_tokens=200),
            ],
        )
        result = _accumulate_usage_by_model(path)
        assert set(result) == {"claude-sonnet-5", "claude-opus-4-8"}

    def test_toksvc_eg_009_legacy_flat_cache_creation_folds_into_5m(self, tmp_path: Path) -> None:
        """TOKSVC-EG-009：舊格式的攤平 cache_creation_input_tokens 保守歸入 5m 分桶。"""
        path = tmp_path / "t.jsonl"
        _write_jsonl(
            path,
            [
                {
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-5",
                        "usage": {
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "cache_creation_input_tokens": 999,
                        },
                    }
                }
            ],
        )
        result = _accumulate_usage_by_model(path)
        assert result["claude-sonnet-5"].cache_creation_5m_tokens == 999
        assert result["claude-sonnet-5"].cache_creation_1h_tokens == 0

    def test_toksvc_eg_003_malformed_line_skipped(self, tmp_path: Path) -> None:
        """TOKSVC-EG-003：無法解析的行被跳過，不中斷掃描。"""
        path = tmp_path / "t.jsonl"
        path.write_text(
            "not json\n" + json.dumps(_assistant_message("claude-sonnet-5", input_tokens=1)) + "\n",
            encoding="utf-8",
        )
        result = _accumulate_usage_by_model(path)
        assert result["claude-sonnet-5"].input_tokens == 1


class TestModelCost:
    def test_toksvc_st_006_priced_model_formula(self) -> None:
        """TOKSVC-ST-006：定價表內的 model 依公式計算成本（含 cache 倍率）。"""
        acc = UsageAccumulator(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_read_tokens=1_000_000,
            cache_creation_5m_tokens=1_000_000,
            cache_creation_1h_tokens=1_000_000,
        )
        # claude-sonnet-5: input=2.00, output=10.00 ($/1M)，cache read 0.1x
        breakdown = _model_cost("claude-sonnet-5", acc)
        expected = (
            2.00
            + (1_000_000 * 2.00 * 1.25) / 1_000_000
            + (1_000_000 * 2.00 * 2.0) / 1_000_000
            + (1_000_000 * 2.00 * 0.1) / 1_000_000
            + 10.00
        )
        assert breakdown.priced is True
        assert breakdown.cost_usd is not None
        assert abs(breakdown.cost_usd - expected) < 1e-9

    def test_toksvc_st_013_opus_5_5_prices_at_4_20_not_opus_5(self) -> None:
        """TOKSVC-ST-013：opus-5-5 以 $4/$20 計價，不得落到 opus-5 的 $5/$25。"""
        acc = UsageAccumulator(input_tokens=1_000_000, output_tokens=1_000_000)
        breakdown = _model_cost("claude-opus-5-5", acc)
        assert breakdown.cost_usd is not None
        assert abs(breakdown.cost_usd - 24.00) < 1e-9
        opus_5 = _model_cost("claude-opus-5", acc)
        assert opus_5.cost_usd is not None
        assert abs(opus_5.cost_usd - 30.00) < 1e-9

    def test_toksvc_st_014_cache_read_multiplier_is_per_model(self) -> None:
        """TOKSVC-ST-014：cache read 倍率依 model 而異。

        fable / mythos 的 5-1 與 5-2 為 0.025x、opus-5-5 / sonnet-5-5 為 0.05x、其他 0.1x。
        """
        acc = UsageAccumulator(cache_read_tokens=1_000_000)
        expected = {
            "claude-fable-5-1": 0.25,  # 10 * 0.025
            "claude-fable-5-2": 0.20,  # 8 * 0.025（官方定價頁：cache hit $0.20 / MTok）
            "claude-mythos-5-1": 0.25,  # 10 * 0.025
            "claude-mythos-5-2": 0.20,  # 8 * 0.025
            "claude-opus-5-5": 0.20,  # 4 * 0.05
            "claude-sonnet-5-5": 0.10,  # 2 * 0.05
            "claude-sonnet-5-5[1m]": 0.10,
            "claude-sonnet-5": 0.20,  # 2 * 0.1
            "claude-fable-5": 1.00,  # 10 * 0.1
            "claude-opus-5": 0.50,  # 5 * 0.1
        }
        for model, cost in expected.items():
            breakdown = _model_cost(model, acc)
            assert breakdown.cost_usd is not None, model
            assert abs(breakdown.cost_usd - cost) < 1e-9, model

    def test_toksvc_st_015_context_suffix_keeps_model_pricing(self) -> None:
        """TOKSVC-ST-015：`[1m]` 後綴的 model id 仍解析到自己的價格與 cache 倍率。"""
        acc = UsageAccumulator(input_tokens=1_000_000, cache_read_tokens=1_000_000)
        breakdown = _model_cost("claude-opus-5-5[1m]", acc)
        assert breakdown.cost_usd is not None
        assert abs(breakdown.cost_usd - (4.00 + 0.20)) < 1e-9
        fable = _model_cost("claude-fable-5-1[1m]", acc)
        assert fable.cost_usd is not None
        assert abs(fable.cost_usd - (10.00 + 0.25)) < 1e-9

    def test_toksvc_st_016_5_2_models_price_every_token_class(self) -> None:
        """TOKSVC-ST-016：fable-5-2 / mythos-5-2（含 `[1m]`）各類 token 都用官方牌價（#653、#711）。

        逐項斷言定價頁的金額；缺列時會落到前一代的 $10/$50/$1/$12.50/$20。
        """
        expected = {
            "input_tokens": 8.00,
            "output_tokens": 40.00,
            "cache_read_tokens": 0.20,
            "cache_creation_5m_tokens": 10.00,
            "cache_creation_1h_tokens": 16.00,
        }
        for model in (
            "claude-fable-5-2",
            "claude-fable-5-2[1m]",
            "claude-mythos-5-2",
            "claude-mythos-5-2[1m]",
        ):
            for field, cost in expected.items():
                breakdown = _model_cost(model, UsageAccumulator(**{field: 1_000_000}))
                assert breakdown.cost_usd is not None, (model, field)
                assert abs(breakdown.cost_usd - cost) < 1e-9, (model, field)

    def test_toksvc_dt_011_unpriced_model_returns_none_cost(self) -> None:
        """TOKSVC-DT-011：定價表沒有的 model，cost_usd=None、priced=False。"""
        breakdown = _model_cost("claude-unknown-9000", UsageAccumulator(input_tokens=100))
        assert breakdown.priced is False
        assert breakdown.cost_usd is None


class TestCountToolUses:
    def test_toksvc_st_007_counts_mutating_and_read_only(self, tmp_path: Path) -> None:
        """TOKSVC-ST-007：正確分類 mutating 與 read_only tool call。"""
        path = tmp_path / "agent-x.jsonl"
        _write_jsonl(path, [_tool_use_message("Read", "Grep", "Write")])
        counts = _count_tool_uses(path)
        assert counts == {"mutating": 1, "read_only": 2, "total": 3}


class TestFindSubagentTranscripts:
    def test_toksvc_st_008_finds_sibling_subagents_dir(self, tmp_path: Path) -> None:
        """TOKSVC-ST-008：subagent transcript 位於 `<main stem>/subagents/agent-*.jsonl`。"""
        main = tmp_path / "session-a.jsonl"
        main.write_text("", encoding="utf-8")
        agent_path = tmp_path / "session-a" / "subagents" / "agent-abc123.jsonl"
        _write_jsonl(agent_path, [_assistant_message("claude-opus-4-8")])

        found = _find_subagent_transcripts(main)
        assert found == [agent_path]

    def test_toksvc_st_009_no_subagents_dir_returns_empty(self, tmp_path: Path) -> None:
        """TOKSVC-ST-009：沒有 subagents 目錄時回傳空 list。"""
        main = tmp_path / "session-a.jsonl"
        main.write_text("", encoding="utf-8")
        assert _find_subagent_transcripts(main) == []


class TestGenerateOptimizationNotes:
    def test_toksvc_dt_012_flags_expensive_model_with_zero_mutating(self) -> None:
        """TOKSVC-DT-012：昂貴 model + 零 mutating tool call → 產生 best-effort 建議。"""
        notes = _generate_optimization_notes(
            [
                {
                    "model": "claude-opus-4-8",
                    "agent_type": "Explore",
                    "tool_counts": {"mutating": 0, "read_only": 5, "total": 5},
                }
            ]
        )
        assert len(notes) == 1
        assert "[best-effort]" in notes[0]
        assert "claude-opus-4-8" in notes[0]

    def test_toksvc_dt_007_no_note_when_mutating_present(self) -> None:
        """TOKSVC-DT-007：有 mutating tool call 時不產生建議（可能有正當理由用貴的 model）。"""
        notes = _generate_optimization_notes(
            [
                {
                    "model": "claude-opus-4-8",
                    "agent_type": "general-purpose",
                    "tool_counts": {"mutating": 2, "read_only": 3, "total": 5},
                }
            ]
        )
        assert notes == []

    def test_toksvc_dt_008_no_note_for_cheap_model(self) -> None:
        """TOKSVC-DT-008：便宜 model（非 opus/fable/mythos 家族）不觸發建議。"""
        notes = _generate_optimization_notes(
            [
                {
                    "model": "claude-sonnet-5",
                    "agent_type": "Explore",
                    "tool_counts": {"mutating": 0, "read_only": 5, "total": 5},
                }
            ]
        )
        assert notes == []

    def test_toksvc_eg_004_no_note_when_zero_tool_calls(self) -> None:
        """TOKSVC-EG-004：完全沒有 tool call 的 subagent 不觸發建議（無法判斷是否讀取類）。"""
        notes = _generate_optimization_notes(
            [
                {
                    "model": "claude-opus-4-8",
                    "agent_type": "unknown",
                    "tool_counts": {"mutating": 0, "read_only": 0, "total": 0},
                }
            ]
        )
        assert notes == []


class TestComputeTokenUsageReport:
    def test_toksvc_st_010_merges_main_and_subagent_usage(self, tmp_path: Path) -> None:
        """TOKSVC-ST-010：計算結果合併主 transcript 與所有 subagent transcript 的用量。"""
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        main = projects_dir / slug / "session-a.jsonl"
        _write_jsonl(
            main,
            [_assistant_message("claude-sonnet-5", input_tokens=100, cwd=str(working_dir))],
        )
        _write_jsonl(
            projects_dir / slug / "session-a" / "subagents" / "agent-x.jsonl",
            [_assistant_message("claude-opus-4-8", input_tokens=50)],
        )

        report = compute_token_usage_report(working_dir, projects_dir=projects_dir)
        assert report.status == "computed"
        assert report.total_input_tokens == 150
        models = {row["model"] for row in report.by_model}
        assert models == {"claude-sonnet-5", "claude-opus-4-8"}

    def test_toksvc_eg_007_synthetic_zero_usage_model_ignored(self, tmp_path: Path) -> None:
        """TOKSVC-EG-007：`<synthetic>`（Claude Code 內部零用量標記）不觸發 computed_partial。

        真實觀察到的資料：Claude Code 會在 transcript 插入
        `model="<synthetic>"`、usage 全 0 的記錄——不是真的 API 呼叫，不該被當成
        「未定價的 model」而讓整份報告降級成 computed_partial。
        """
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [
                _assistant_message("claude-sonnet-5", input_tokens=10, cwd=str(working_dir)),
                _assistant_message("<synthetic>", input_tokens=0, output_tokens=0),
            ],
        )

        report = compute_token_usage_report(working_dir, projects_dir=projects_dir)
        assert report.status == "computed"
        assert report.warning is None
        assert {row["model"] for row in report.by_model} == {"claude-sonnet-5"}

    def test_toksvc_eg_008_zero_usage_non_synthetic_model_not_swallowed(
        self, tmp_path: Path
    ) -> None:
        """TOKSVC-EG-008：全零用量但 model 名稱不是 `<synthetic>` 時不可被濾掉。

        這是 `_is_synthetic_marker` 只鎖定 model 名稱字面等於 `<synthetic>`
        （而非任何全零用量）的存在理由：一個真正未定價、剛好全零用量的 model
        代表值得回報的異常（例如 SDK 回應被截斷），必須讓 unpriced_models
        檢查看到它、觸發 computed_partial，不能被靜默吞掉。
        """
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [
                _assistant_message("claude-sonnet-5", input_tokens=10, cwd=str(working_dir)),
                _assistant_message("claude-unknown-9000", input_tokens=0, output_tokens=0),
            ],
        )

        report = compute_token_usage_report(working_dir, projects_dir=projects_dir)
        assert report.status == "computed_partial"
        assert report.warning is not None
        assert "claude-unknown-9000" in report.warning
        assert {row["model"] for row in report.by_model} == {
            "claude-sonnet-5",
            "claude-unknown-9000",
        }

    def test_toksvc_dt_009_unpriced_model_marks_computed_partial(self, tmp_path: Path) -> None:
        """TOKSVC-DT-009：出現定價表沒有的 model 時，status=computed_partial + warning。"""
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [_assistant_message("claude-unknown-9000", input_tokens=10, cwd=str(working_dir))],
        )

        report = compute_token_usage_report(working_dir, projects_dir=projects_dir)
        assert report.status == "computed_partial"
        assert report.warning is not None
        assert "claude-unknown-9000" in report.warning

    def test_toksvc_eg_005_unavailable_when_not_found(self, tmp_path: Path) -> None:
        """TOKSVC-EG-005：找不到 transcript 時回傳 unavailable（不是 lookup 內部用的
        not_found，那個字串不是合法的 TokenUsageSource 值），不 raise。"""
        working_dir = (tmp_path / "repo").resolve()
        report = compute_token_usage_report(working_dir, projects_dir=tmp_path / "projects")
        assert report.status == "unavailable"
        assert isinstance(report, TokenUsageReport)

    def test_toksvc_eg_006_session_effort_from_env(self, tmp_path: Path, monkeypatch) -> None:
        """TOKSVC-EG-006：session_effort 讀取 $CLAUDE_EFFORT 環境變數。"""
        monkeypatch.setenv("CLAUDE_EFFORT", "high")
        working_dir = (tmp_path / "repo").resolve()
        projects_dir = tmp_path / "projects"
        slug = _slug_for(working_dir)
        _write_jsonl(
            projects_dir / slug / "session-a.jsonl",
            [_assistant_message("claude-sonnet-5", input_tokens=1, cwd=str(working_dir))],
        )

        report = compute_token_usage_report(working_dir, projects_dir=projects_dir)
        assert report.session_effort == "high"


class TestComputeAutoTokenFields:
    def test_toksvc_dt_010_disabled_returns_empty_dict(self, tmp_path: Path) -> None:
        """TOKSVC-DT-010：enabled=False 時直接回傳空 dict，不呼叫任何計算。"""
        assert compute_auto_token_fields(tmp_path, False) == {}

    def test_toksvc_st_011_computed_returns_all_fields(self, tmp_path: Path, monkeypatch) -> None:
        """TOKSVC-ST-011：status=computed 時回傳完整的 8 個欄位 + token_usage_source。"""
        report = TokenUsageReport(
            status="computed",
            total_input_tokens=10,
            total_output_tokens=2,
            total_cache_read_tokens=1,
            total_cache_creation_tokens=1,
            total_cost_usd=0.001,
            by_model=[{"model": "claude-sonnet-5"}],
            session_effort="high",
            optimization_notes=["note"],
        )
        monkeypatch.setattr(
            "tasks.mycelium.token_usage_service.compute_token_usage_report",
            lambda *a, **k: report,
        )
        fields = compute_auto_token_fields(tmp_path, True)
        assert fields["token_usage_source"] == "computed"
        assert fields["token_input_tokens"] == 10
        assert fields["token_total_cost_usd"] == 0.001
        assert fields["session_effort"] == "high"

    def test_toksvc_st_012_ambiguous_returns_only_source(self, tmp_path: Path, monkeypatch) -> None:
        """TOKSVC-ST-012：status=ambiguous/unavailable 時只回傳 token_usage_source。"""
        report = TokenUsageReport(status="ambiguous", warning="並行 session")
        monkeypatch.setattr(
            "tasks.mycelium.token_usage_service.compute_token_usage_report",
            lambda *a, **k: report,
        )
        fields = compute_auto_token_fields(tmp_path, True)
        assert fields == {"token_usage_source": "ambiguous"}

    def test_toksvc_eg_010_internal_exception_returns_unavailable(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """TOKSVC-EG-010：內部 raise 時回傳 unavailable，不往外拋也不靜默吞掉。"""

        def _raise(*a: object, **k: object) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr("tasks.mycelium.token_usage_service.compute_token_usage_report", _raise)
        assert compute_auto_token_fields(tmp_path, True) == {"token_usage_source": "unavailable"}
