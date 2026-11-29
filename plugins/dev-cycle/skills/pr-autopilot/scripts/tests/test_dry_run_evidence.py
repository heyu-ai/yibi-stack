"""dry-run 以 review 證據（而非 commit 數）推論修復 push，並逐 head 比對 review 與 CI 的先後。

這些測試來自對真實 PR #678 的第一次 dry-run：原本把 6 個 commit 當成「5 次修復 push」，報出
`bounded_rounds`；但真實歷史（兩則 checkpoint-final 留言）顯示 review 只在 2 個 head 上跑過，
完全落在有界迴圈之內。那是推論方法太粗造成的誤報，不是 PR 的問題。
"""

from __future__ import annotations

import json
from pathlib import Path

from pr_autopilot import dry_run
from pr_autopilot.dry_run import (
    Head,
    Recorded,
    RecordedComment,
    RecordedIssue,
    ReviewedHead,
    parse_reviewed_heads,
    simulate,
)
from pr_autopilot.ports import ShellResult

# 與 pr-cycle-deep 實際貼在 PR 上的 final.md 開頭相同的格式（取自 PR #678 的留言）
MARKER = (
    '<!-- checkpoint-final:{"pr_url": "https://github.com/acme/widgets/pull/7", '
    '"head": "%s", "review_round": %d, "voice_digest": "x"} -->\n# Final Aggregated\n內容'
)


def rec(**over: object) -> Recorded:
    base: dict[str, object] = {
        "pr": 7,
        "repo": "acme/widgets",
        "branch": "feat/x",
        "base": "main",
        "created_at": "2026-11-27T08:00:00Z",
        "merged_at": "2026-11-27T11:56:12Z",
        "merged_by": "howie",
        "merged_by_is_bot": False,
        "merge_commit": "m" * 40,
        "heads": (Head("a" * 40, "2026-11-27T08:00:00Z", "feat: x"),),
        "comments": (),
        "checks_by_head": {"a" * 40: (("check", "pass", "2026-11-27T08:20:00Z"),)},
        "issues_after_merge": (),
        "retro_id": "retro-7",
        "changed_paths": ("src/x.py",),
        "remote_branch_deleted": True,
    }
    base.update(over)
    return Recorded(**base)  # type: ignore[arg-type]


def kinds(report: dry_run.Report) -> set[str]:
    return {d.kind for d in report.differences}


def six_commits() -> tuple[Head, ...]:
    return tuple(Head(f"{i:040x}", f"2026-11-27T0{i}:00:00Z", f"c{i}") for i in range(1, 7))


def test_parse_reviewed_heads_reads_checkpoint_markers() -> None:
    comments = (
        RecordedComment("2026-11-27T08:17:04Z", "howie", MARKER % ("a" * 40, 1)),
        RecordedComment("2026-11-27T09:15:12Z", "howie", MARKER % ("b" * 40, 2)),
        RecordedComment("2026-11-27T09:20:00Z", "howie", "一般留言"),
        RecordedComment("2026-11-27T09:21:00Z", "howie", "<!-- checkpoint-final:{ broken -->"),
    )
    assert parse_reviewed_heads(comments) == (
        ReviewedHead(1, "a" * 40, "2026-11-27T08:17:04Z"),
        ReviewedHead(2, "b" * 40, "2026-11-27T09:15:12Z"),
    )


def test_parse_reviewed_heads_ignores_markers_without_the_needed_fields() -> None:
    body = '<!-- checkpoint-final:{"head": "abc"} -->'
    assert parse_reviewed_heads((RecordedComment("t", "u", body),)) == ()


def test_review_evidence_beats_the_commit_count_when_inferring_fix_pushes(tmp_path: Path) -> None:
    """6 個 commit 不等於 5 次修復：review 只在 2 個 head 上跑過，正好落在有界迴圈之內。"""
    heads = six_commits()
    reviewed = (
        ReviewedHead(1, heads[3].sha, "2026-11-27T08:17:04Z"),
        ReviewedHead(2, heads[5].sha, "2026-11-27T09:15:12Z"),
    )
    checks = {h.sha: (("check", "pass", "2026-11-27T07:00:00Z"),) for h in heads}
    report = simulate(
        rec(heads=heads, reviewed_heads=reviewed, checks_by_head=checks), work_dir=tmp_path
    )
    assert "bounded_rounds" not in kinds(report)
    assert "push_count" not in kinds(report)
    assert report.planned["push"] == 2
    facts = " ".join(report.facts)
    assert "6 個 commit" in facts and "2 個 head" in facts


def test_without_review_evidence_the_commit_count_is_still_the_fallback(tmp_path: Path) -> None:
    report = simulate(rec(heads=six_commits(), reviewed_heads=()), work_dir=tmp_path)
    assert "bounded_rounds" in kinds(report)


def test_review_vs_ci_is_judged_on_the_reviewed_head_not_the_earliest_ci(tmp_path: Path) -> None:
    h1 = Head("a" * 40, "2026-11-27T04:00:00Z", "c1")
    h2 = Head("b" * 40, "2026-11-27T05:00:00Z", "c2")
    reviewed = (ReviewedHead(1, "b" * 40, "2026-11-27T08:17:00Z"),)
    # 較早的 head 的 CI 很早就跑完；但被 review 的 h2 的 CI 在 review 留言之後才完成
    late = rec(
        heads=(h1, h2),
        reviewed_heads=reviewed,
        checks_by_head={
            "a" * 40: (("check", "pass", "2026-11-27T04:20:00Z"),),
            "b" * 40: (("check", "pass", "2026-11-27T08:50:00Z"),),
        },
    )
    diff = next(
        d
        for d in simulate(late, work_dir=tmp_path / "a").differences
        if d.kind == "review_vs_ci_order"
    )
    assert "08:17" in diff.actual and "08:50" in diff.actual and "bbbbbbbb" in diff.actual

    early = rec(
        heads=(h1, h2),
        reviewed_heads=reviewed,
        checks_by_head={
            "a" * 40: (("check", "pass", "2026-11-27T04:20:00Z"),),
            "b" * 40: (("check", "pass", "2026-11-27T07:53:00Z"),),
        },
    )
    report = simulate(early, work_dir=tmp_path / "b")
    assert "review_vs_ci_order" not in kinds(report)
    assert any("07:53" in f and "08:17" in f for f in report.facts), report.facts


def test_followup_issue_first_line_is_compared_with_the_probe_marker(tmp_path: Path) -> None:
    mc = "m" * 40
    good = RecordedIssue(
        901, "2026-11-27T12:00:00Z", "t", first_line=f"來源：PR #7（merge commit {mc}）"
    )
    bad = RecordedIssue(902, "2026-11-27T12:00:00Z", "t", first_line="隨便一行")
    ok_report = simulate(rec(merge_commit=mc, issues_after_merge=(good,)), work_dir=tmp_path / "a")
    bad_report = simulate(rec(merge_commit=mc, issues_after_merge=(bad,)), work_dir=tmp_path / "b")
    ok_note = next(d.note for d in ok_report.differences if d.kind == "followup_issue")
    bad_note = next(d.note for d in bad_report.differences if d.kind == "followup_issue")
    assert "首行符合" in ok_note and "首行不符" not in ok_note
    assert "首行不符" in bad_note and "首行符合" not in bad_note


def test_local_branch_still_present_is_a_cleanup_difference(tmp_path: Path) -> None:
    assert "cleanup" in kinds(simulate(rec(local_branch_present=True), work_dir=tmp_path / "a"))
    assert "cleanup" not in kinds(
        simulate(rec(local_branch_present=False), work_dir=tmp_path / "b")
    )
    assert "cleanup" not in kinds(simulate(rec(local_branch_present=None), work_dir=tmp_path / "c"))


class Canned:
    """依 argv 前綴回覆固定輸出；沒有對應的呼叫就失敗，確保 fetch_recorded 只發出預期的指令。"""

    def __init__(self, table: dict[tuple[str, ...], ShellResult]) -> None:
        self.table = table
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], **_: object) -> ShellResult:
        self.calls.append(argv)
        for prefix, result in self.table.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return result
        raise AssertionError(f"沒有預期的指令：{argv}")


def test_fetch_recorded_extracts_review_heads_issue_first_lines_and_local_branch() -> None:
    mc = "m" * 40
    pr_json = {
        "number": 7,
        "state": "MERGED",
        "headRefName": "feat/x",
        "baseRefName": "main",
        "createdAt": "2026-11-27T04:06:39Z",
        "mergedAt": "2026-11-27T11:56:12Z",
        "mergedBy": {"login": "howie", "is_bot": False},
        "mergeCommit": {"oid": mc},
        "commits": [
            {"oid": "a" * 40, "committedDate": "2026-11-27T07:46:33Z", "messageHeadline": "c1"}
        ],
        "comments": [
            {
                "createdAt": "2026-11-27T08:17:04Z",
                "author": {"login": "howie"},
                "body": MARKER % ("a" * 40, 1),
            }
        ],
        "files": [{"path": "src/x.py"}],
    }
    runs = [
        {
            "name": "CI",
            "status": "completed",
            "conclusion": "success",
            "headSha": "a" * 40,
            "updatedAt": "2026-11-27T07:53:43Z",
        }
    ]
    issues = [
        {
            "number": 680,
            "created_at": "2026-11-27T11:56:55Z",
            "title": "t",
            "body": f"來源：PR #7（merge commit {mc}）\n\n內容 PR #7",
        }
    ]
    shell = Canned(
        {
            ("gh", "pr", "view"): ShellResult(0, json.dumps(pr_json), ""),
            ("gh", "run", "list"): ShellResult(0, json.dumps(runs), ""),
            ("gh", "api", "--paginate"): ShellResult(0, json.dumps(issues), ""),
            ("gh", "api", "repos/acme/widgets/branches/feat/x"): ShellResult(
                1, "", "gh: Not Found (HTTP 404)"
            ),
            ("mycelium",): ShellResult(0, "[]", ""),
            ("git", "for-each-ref"): ShellResult(0, "refs/heads/feat/x\n", ""),
        }
    )
    recorded = dry_run.fetch_recorded(shell, pr=7, repo="acme/widgets")
    assert recorded.reviewed_heads == (ReviewedHead(1, "a" * 40, "2026-11-27T08:17:04Z"),)
    assert recorded.issues_after_merge[0].first_line == f"來源：PR #7（merge commit {mc}）"
    assert recorded.local_branch_present is True
    assert recorded.remote_branch_deleted is True
    assert recorded.checks_by_head["a" * 40] == (("CI", "pass", "2026-11-27T07:53:43Z"),)
    assert recorded.retro_id is None


def test_fetch_recorded_local_branch_is_unknown_when_git_is_unavailable() -> None:
    pr_json = {
        "number": 7,
        "state": "MERGED",
        "headRefName": "feat/x",
        "baseRefName": "main",
        "mergedAt": None,
        "mergedBy": None,
        "mergeCommit": None,
        "commits": [],
        "comments": [],
        "files": [],
    }
    shell = Canned(
        {
            ("gh", "pr", "view"): ShellResult(0, json.dumps(pr_json), ""),
            ("gh", "api", "repos/acme/widgets/branches/feat/x"): ShellResult(0, "{}", ""),
            ("mycelium",): ShellResult(0, "[]", ""),
            ("git", "for-each-ref"): ShellResult(128, "", "fatal: not a git repository"),
        }
    )
    recorded = dry_run.fetch_recorded(shell, pr=7, repo="acme/widgets")
    assert recorded.local_branch_present is None
