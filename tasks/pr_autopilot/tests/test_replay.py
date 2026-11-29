"""PAUTO-RP-NNN：dry-run 重播（離線，用合成 facts；絕不呼叫 gh／git）。"""

from __future__ import annotations

from unittest.mock import patch

from tasks.pr_autopilot.replay import (
    CheckRunFact,
    ReplayFacts,
    parse_comment,
    run_replay,
)

CHECKPOINT = (
    '<!-- checkpoint-final:{"pr_url": "https://github.com/o/r/pull/9", '
    '"head": "h1", "review_round": %d, "voice_digest": "x"} -->\n'
    "# Final Aggregated Review — PR #9\n\n## Mode\n2-voice-mob (2/3 voices active)\n\n"
    "## Consensus Critical (must fix)\n%s\n\n## Consensus Important (must fix)\n- none\n\n"
    "## Actionable NIT (deferred — never blocks; fix opportunistically)\n1. 命名不一致\n\n"
    "## Verified Deferred Important (verified reproducible; routed after merge)\n1. 缺測試\n"
)


def ok(name: str, start: float, end: float) -> CheckRunFact:
    return CheckRunFact(
        name=name,
        run_id=f"r-{name}-{start}",
        started_at=start,
        completed_at=end,
        conclusion="success",
    )


def make_facts(with_review: bool = True) -> ReplayFacts:
    comments = []
    if with_review:
        comments = [
            parse_comment(2000.0, CHECKPOINT % (1, "1. 漏掉空輸入檢查")),
            parse_comment(
                4000.0, CHECKPOINT.replace('"head": "h1"', '"head": "h2"') % (2, "- none")
            ),
        ]
    return ReplayFacts(
        pr=9,
        repo="o/r",
        branch="feat/y",
        base="main",
        final_head="h2",
        merged_at=6000.0,
        merge_commit="mc",
        files=["a.py"],
        commits=[("h1", 1000.0), ("h2", 3000.0)],
        check_runs={"h1": [ok("check", 1010.0, 1100.0)], "h2": [ok("check", 3010.0, 3100.0)]},
        comments=comments,
        retro_exists_now=False,
        remote_branch_exists=False,
        local_branch_exists=True,
    )


class TestParseComment:
    def test_pauto_rp_001_extracts_round_head_voices_and_sections(self) -> None:
        """PAUTO-RP-001: 解析真實 checkpoint-final 格式：輪次、head、voice 數、各區段項目"""
        c = parse_comment(1.0, CHECKPOINT % (1, "1. 漏掉空輸入檢查"))
        assert (c.review_round, c.head) == (1, "h1")
        assert (c.voices_active, c.voices_total) == (2, 3)
        assert ("critical", "漏掉空輸入檢查", True) in c.items
        assert ("nit", "命名不一致", False) in c.items
        assert ("important", "缺測試", False) in c.items  # 已驗證延後項目：不 blocking

    def test_pauto_rp_002_none_items_ignored(self) -> None:
        """PAUTO-RP-002: 「- none」不是 finding"""
        c = parse_comment(1.0, CHECKPOINT % (2, "- none"))
        assert not any(sev == "critical" for sev, _, _ in c.items)


class TestRunReplay:
    def test_pauto_rp_010_replays_to_cleaned_without_any_external_call(self) -> None:
        """PAUTO-RP-010: 重播走完 13 phase 到 CLEANED，且全程不呼叫 subprocess（唯讀）"""
        with patch(
            "tasks.pr_autopilot.replay.subprocess.run", side_effect=AssertionError("寫入！")
        ):
            rep = run_replay(make_facts())
        assert rep.final_phase == "CLEANED" and rep.final_status == "done"
        phases = [p for _, p, _, _ in rep.timeline]
        assert (
            phases.index("REVIEW_ROUND_N")
            < phases.index("FIXES_PUSHED")
            < phases.index("MERGE_APPROVAL")
        )

    def test_pauto_rp_011_comparison_reports_real_differences(self) -> None:
        """PAUTO-RP-011: 與歷史比對：輪數相符、merge head 相符、retro 缺漏會被標出 DIFFERS"""
        rep = run_replay(make_facts())
        by = {d.topic: d for d in rep.differences}
        assert by["review 輪數"].verdict == "match"
        assert by["merge 的 head"].verdict == "match"
        assert by["retro"].verdict == "DIFFERS"
        assert by["review 摘要留言"].verdict == "match"  # 採用既有 checkpoint-final，不重複留言
        assert by["人類核准"].verdict == "unknown"  # 歷史觀察不到就回報 unknown，不推論

    def test_pauto_rp_012_merged_without_review_stalls_instead_of_inventing(self) -> None:
        """PAUTO-RP-012: 沒有任何 review 紀錄的 PR → runner 停在等 reviewer，不憑空捏造結果"""
        rep = run_replay(make_facts(with_review=False))
        assert rep.final_phase == "REVIEW_ROUND_N"
        assert "reviewer_missing" in rep.stalled  # 逾時後轉人工，不是繼續等
