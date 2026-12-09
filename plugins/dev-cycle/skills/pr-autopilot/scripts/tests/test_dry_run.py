"""dry-run：只用唯讀 gh、絕不寫入、絕不自簽核准，並能指出「規劃行為」與「實際歷史」的差異。

差異偵測一律成對測試：製造差異時要報、沒有差異時不能報（負樣本比正樣本重要）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pr_autopilot import dry_run
from pr_autopilot.dry_run import (
    DryRunWriteError,
    Head,
    ReadOnlyShell,
    Recorded,
    RecordedComment,
    RecordedIssue,
    simulate,
)
from pr_autopilot.ports import ShellResult


class Inner:
    def __init__(self) -> None:
        self.ran: list[list[str]] = []

    def run(self, argv: list[str], **_: object) -> ShellResult:
        self.ran.append(argv)
        return ShellResult(0, "[]", "")


# ------------------------------------------------------------------- 唯讀


@pytest.mark.parametrize(
    "argv",
    [
        ["gh", "pr", "merge", "5", "--squash"],
        ["gh", "pr", "comment", "5", "--body", "x"],
        ["gh", "pr", "create", "--title", "x"],
        ["gh", "pr", "edit", "5", "--add-label", "x"],
        ["gh", "pr", "ready", "5"],
        ["gh", "issue", "create", "--title", "x"],
        ["gh", "api", "--method", "POST", "repos/o/r/issues/5/comments"],
        ["gh", "api", "-X", "DELETE", "repos/o/r/issues/comments/1"],
        ["gh", "api", "repos/o/r/issues/5/comments", "-f", "body=x"],
        ["git", "push", "origin", "x:x"],
        ["git", "commit", "-m", "x"],
        ["git", "branch", "-D", "x"],
        ["git", "worktree", "remove", "x"],
        ["bash", "clean_wt.sh", "--apply"],
        ["mycelium", "retro", "write"],
        ["rm", "-rf", "x"],
    ],
)
def test_read_only_shell_refuses_every_write(argv: list[str]) -> None:
    inner = Inner()
    with pytest.raises(DryRunWriteError):
        ReadOnlyShell(inner).run(argv)
    assert inner.ran == []


@pytest.mark.parametrize(
    "argv",
    [
        ["gh", "pr", "view", "5", "--json", "state"],
        ["gh", "pr", "list", "--head", "x"],
        ["gh", "pr", "checks", "5", "--json", "name"],
        ["gh", "run", "list", "--commit", "abc"],
        ["gh", "api", "repos/o/r/issues?state=all"],
        ["gh", "api", "--paginate", "repos/o/r/issues/5/comments"],
        ["gh", "label", "list", "--search", "x"],
        ["git", "fetch", "origin"],
        ["git", "rev-parse", "HEAD"],
        ["git", "log", "--oneline"],
        ["mycelium", "retro", "search", "--pr-number", "5"],
        ["bash", "clean_wt.sh"],
    ],
)
def test_read_only_shell_passes_reads(argv: list[str]) -> None:
    inner = Inner()
    ReadOnlyShell(inner).run(argv)
    assert inner.ran == [argv]


def test_unknown_command_is_refused_by_default() -> None:
    with pytest.raises(DryRunWriteError, match="allow"):
        ReadOnlyShell(Inner()).run(["curl", "-X", "POST", "https://example.com"])


def test_clean_wt_apply_is_refused_even_when_hidden_in_a_longer_argv() -> None:
    with pytest.raises(DryRunWriteError):
        ReadOnlyShell(Inner()).run(
            ["bash", "/x/clean_wt.sh", "--base", "main", "--apply", "--only", "a"]
        )


# ------------------------------------------------------------ simulate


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


def test_simulate_walks_the_planned_route_and_never_writes(tmp_path: Path) -> None:
    report = simulate(rec(), work_dir=tmp_path)
    assert report.route[0] == "PREFLIGHT" and report.route[-1] == "CLEANED"
    assert "MERGE_APPROVAL" in report.route and "RETRO_WRITTEN" in report.route
    assert report.planned["merge"] == 0, "dry-run 與 manual 模式都不執行 merge"
    assert report.planned["push"] >= 1  # 計畫中的 push：只計數，沒有真的推


def test_simulate_does_not_write_any_state_outside_the_work_dir(tmp_path: Path) -> None:
    before = {p for p in tmp_path.parent.rglob("*") if p.is_file()}
    simulate(rec(), work_dir=tmp_path / "dry")
    after = {p for p in tmp_path.parent.rglob("*") if p.is_file()}
    assert all((tmp_path / "dry") in p.parents for p in after - before)


def test_assumed_approvals_are_labelled_and_never_persisted(tmp_path: Path) -> None:
    report = simulate(rec(), work_dir=tmp_path)
    assert report.assumed_approvals, "dry-run 要推進就必須假設人類核准，並明示"
    assert all(a.startswith("[assumed]") for a in report.assumed_approvals)
    assert not list(tmp_path.rglob("approvals*")), "dry-run 不得留下可被誤認為真實核准的檔案"
    assert "不是真實核准" in report.render()


def test_bounded_rounds_difference_fires_only_when_history_needs_more_than_two_rounds(
    tmp_path: Path,
) -> None:
    many = tuple(Head(f"{i:040x}", f"2026-11-27T0{i}:00:00Z", f"fix {i}") for i in range(1, 6))
    assert "bounded_rounds" in kinds(simulate(rec(heads=many), work_dir=tmp_path / "a"))
    two = many[:2]
    assert "bounded_rounds" not in kinds(simulate(rec(heads=two), work_dir=tmp_path / "b"))


def test_missing_retro_is_reported_only_when_actual_has_none(tmp_path: Path) -> None:
    assert "retro" in kinds(simulate(rec(retro_id=None), work_dir=tmp_path / "a"))
    assert "retro" not in kinds(simulate(rec(retro_id="retro-7"), work_dir=tmp_path / "b"))


def test_bot_merge_is_reported_because_autopilot_never_merges_by_itself(tmp_path: Path) -> None:
    assert "merge_actor" in kinds(
        simulate(rec(merged_by="dependabot[bot]", merged_by_is_bot=True), work_dir=tmp_path / "a")
    )
    assert "merge_actor" not in kinds(simulate(rec(), work_dir=tmp_path / "b"))


def test_review_before_ci_ordering_is_reported_with_the_actual_timestamps(tmp_path: Path) -> None:
    """D1：現行流程 review 先於 CI；指定順序是 CI 先。若歷史顯示 review 留言早於 CI 完成就要揭露。"""
    review_first = rec(
        comments=(RecordedComment("2026-11-27T08:05:00Z", "howie", "## Review summary\n..."),),
        checks_by_head={"a" * 40: (("check", "pass", "2026-11-27T08:20:00Z"),)},
    )
    report = simulate(review_first, work_dir=tmp_path / "a")
    diff = next(d for d in report.differences if d.kind == "review_vs_ci_order")
    assert "08:05" in diff.actual and "08:20" in diff.actual

    ci_first = rec(
        comments=(RecordedComment("2026-11-27T08:30:00Z", "howie", "## Review summary\n..."),),
        checks_by_head={"a" * 40: (("check", "pass", "2026-11-27T08:20:00Z"),)},
    )
    assert "review_vs_ci_order" not in kinds(simulate(ci_first, work_dir=tmp_path / "b"))


def test_followup_issue_difference_compares_planned_against_actual_issues(tmp_path: Path) -> None:
    issue = RecordedIssue(901, "2026-11-27T12:00:00Z", "某模組症狀")
    assert "followup_issue" in kinds(
        simulate(rec(issues_after_merge=(issue,)), work_dir=tmp_path / "a")
    )
    assert "followup_issue" not in kinds(simulate(rec(), work_dir=tmp_path / "b"))


def test_cleanup_difference_when_the_remote_branch_was_not_deleted(tmp_path: Path) -> None:
    assert "cleanup" in kinds(simulate(rec(remote_branch_deleted=False), work_dir=tmp_path / "a"))
    assert "cleanup" not in kinds(
        simulate(rec(remote_branch_deleted=True), work_dir=tmp_path / "b")
    )


def test_a_matching_history_has_no_differences_except_the_unverifiable_ones(tmp_path: Path) -> None:
    report = simulate(rec(), work_dir=tmp_path)
    assert kinds(report) <= {"approvals_unverifiable"}


def test_every_difference_says_whether_it_is_measured_or_inferred(tmp_path: Path) -> None:
    many = tuple(Head(f"{i:040x}", f"2026-11-27T0{i}:00:00Z", f"fix {i}") for i in range(1, 6))
    report = simulate(rec(heads=many, retro_id=None), work_dir=tmp_path)
    assert report.differences
    assert all(d.basis in {"measured", "inferred"} for d in report.differences)


def test_render_is_a_markdown_report_with_route_and_differences(tmp_path: Path) -> None:
    report = simulate(rec(retro_id=None), work_dir=tmp_path)
    text = report.render()
    assert text.startswith("# ")
    assert "PREFLIGHT" in text and "retro" in text


# ------------------------------------------------------------ fetch_recorded


def test_fetch_recorded_uses_only_read_only_commands() -> None:
    inner = Inner()
    shell = ReadOnlyShell(inner)
    with pytest.raises(Exception) as ei:  # 空 JSON 會讓解析失敗；重點是呼叫的指令全是唯讀
        dry_run.fetch_recorded(shell, pr=7, repo="acme/widgets")
    assert not isinstance(ei.value, DryRunWriteError)
    assert inner.ran, "至少要發出一個唯讀查詢"
    for argv in inner.ran:
        assert argv[0] in {"gh", "git", "mycelium"}
        assert not {"merge", "create", "comment", "edit", "push"} & set(argv[:4])
