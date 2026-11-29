"""dry-run：PR 建立之後、第一輪 review 之前還有繼續開發（來自 PR #678 的真實時間軸）。

真實歷史：PR 建立於 04:06，第一輪 review 的 head 卻是 07:46 的第 4 個 commit；中間 3 個 commit
都是 review 開始前的持續開發。autopilot 在 PUSH 之後會立刻進入 CI 與 review，不會等「建 PR 後
還在改」；這類開發應在建 PR 之前（IMPLEMENT）完成，或由人類決定何時啟動 autopilot。
"""

from __future__ import annotations

from pathlib import Path

from pr_autopilot.dry_run import Head, ReviewedHead, simulate
from test_dry_run_evidence import kinds, rec


def commits(n: int) -> tuple[Head, ...]:
    return tuple(Head(f"{i:040x}", f"2026-11-27T0{i}:00:00Z", f"c{i}") for i in range(1, n + 1))


def ok_checks(heads: tuple[Head, ...]) -> dict[str, tuple[tuple[str, str, str], ...]]:
    return {h.sha: (("check", "pass", "2026-11-27T01:00:00Z"),) for h in heads}


def test_commits_between_pr_creation_and_the_first_review_are_reported(tmp_path: Path) -> None:
    heads = commits(4)
    reviewed = (ReviewedHead(1, heads[3].sha, "2026-11-27T08:17:04Z"),)
    report = simulate(
        rec(heads=heads, reviewed_heads=reviewed, checks_by_head=ok_checks(heads)),
        work_dir=tmp_path,
    )
    diff = next(d for d in report.differences if d.kind == "pre_review_iteration")
    assert diff.basis == "measured"
    assert "3 個 commit" in diff.actual
    assert "2026-11-27T01:00:00Z" in diff.actual and "2026-11-27T04:00:00Z" in diff.actual


def test_no_difference_when_the_first_commit_is_the_one_reviewed(tmp_path: Path) -> None:
    heads = commits(3)
    reviewed = (ReviewedHead(1, heads[0].sha, "2026-11-27T08:17:04Z"),)
    report = simulate(
        rec(heads=heads, reviewed_heads=reviewed, checks_by_head=ok_checks(heads)),
        work_dir=tmp_path,
    )
    assert "pre_review_iteration" not in kinds(report)


def test_no_claim_is_made_without_review_evidence(tmp_path: Path) -> None:
    """沒有 review 證據就不知道哪個 commit 才是第一輪 review 的對象，不能亂報。"""
    heads = commits(4)
    report = simulate(
        rec(heads=heads, reviewed_heads=(), checks_by_head=ok_checks(heads)), work_dir=tmp_path
    )
    assert "pre_review_iteration" not in kinds(report)


def test_reviewed_head_that_is_not_among_the_commits_is_ignored(tmp_path: Path) -> None:
    """被 review 的 head 可能已被 force-push 洗掉；找不到就不報，而不是亂猜。"""
    heads = commits(3)
    reviewed = (ReviewedHead(1, "f" * 40, "2026-11-27T08:17:04Z"),)
    report = simulate(
        rec(heads=heads, reviewed_heads=reviewed, checks_by_head=ok_checks(heads)),
        work_dir=tmp_path,
    )
    assert "pre_review_iteration" not in kinds(report)
