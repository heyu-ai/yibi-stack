"""PAUTO-GW-06N：follow-up PR 的 git 部分，對本機 bare remote 實跑（不呼叫 GitHub）。

重點是「只搬修正本身」：審查途中 PR 已 merge、main 又合了別的改動時，follow-up 不可把整個檔案
從舊 ref 蓋回去（見 CLAUDE.md：搬的是 ref 時間點的全貌，不是 diff）。
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path
from unittest.mock import patch

import pytest

from tasks.pr_autopilot.errors import PermanentError
from tasks.pr_autopilot.gh_gateway import GhGateway
from tasks.pr_autopilot.models import Finding, Severity

URL = "https://github.com/acme/widgets/pull/77"


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(  # nosec B603 B607
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return r.stdout.strip()


def commit_file(repo: Path, name: str, text: str, msg: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def make_world(tmp_path: Path, main_edit: str) -> tuple[Path, str, str]:
    """回傳 (repo, base_ref, source_ref)。

    main：C0 -> 「已 merge 的 PR」(a.py 第 1 行改 L1) -> 另一個 PR 的改動（main_edit）。
    feature：C0 -> P（PR 內容）-> F（審查修正：第 6 行改 L6，新增 c.py）。
    """
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)  # nosec
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)  # nosec
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "checkout", "-q", "-b", "main")
    c0 = commit_file(repo, "a.py", "line1\nline2\nline3\nline4\nline5\nline6\n", "c0")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "feat", c0)
    p = commit_file(repo, "a.py", "L1\nline2\nline3\nline4\nline5\nline6\n", "pr content")
    f = commit_file(repo, "a.py", "L1\nline2\nline3\nline4\nline5\nL6\n", "review fix")
    (repo / "c.py").write_text("c\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--amend", "-m", "review fix")
    f = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "a.py", "L1\nline2\nline3\nline4\nline5\nline6\n", "squash-merge of the PR")
    commit_file(repo, "a.py", main_edit, "another PR landed on main")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "feat")  # 呼叫端停在 feature 分支，與實際情況一致
    return repo, p, f


MAIN_OK = "L1\nline2\nM3\nline4\nline5\nline6\n"  # main 上另一個 PR 改了第 3 行
MAIN_OK_PLUS_FIX = "L1\nline2\nM3\nline4\nline5\nL6\n"
FINDING = Finding(id="F1", severity=Severity.IMPORTANT, title="t", evidence="a.py:1")


class TestFollowupGit:
    def test_pauto_gw_060_moves_only_the_fix_and_keeps_later_main_changes(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-GW-060: 只套用 base..source 的差異；main 上後來的改動（M3）不會被舊檔蓋掉"""
        repo, base, source = make_world(tmp_path, main_edit=MAIN_OK)
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        with patch.object(gw, "_gh", return_value=URL):
            pr = gw.create_followup("pr1-followup", base, source, [FINDING])
        assert pr == 77
        wt = repo / ".claude" / "worktrees" / "pr1-followup"
        assert (wt / "a.py").read_text(encoding="utf-8") == MAIN_OK_PLUS_FIX  # M3 與 L6 並存
        assert (wt / "c.py").read_text(encoding="utf-8") == "c\n"  # 新增的檔案也在
        assert "autopilot/pr1-followup" in git(repo, "ls-remote", "origin", "refs/heads/*")

    def test_pauto_gw_061_conflicting_main_change_needs_human_not_silent_overwrite(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-GW-061: main 改到同一行 → 3-way 衝突 → PermanentError（轉人工），不靜默蓋掉"""
        repo, base, source = make_world(
            tmp_path, main_edit="L1\nline2\nline3\nline4\nline5\nMAIN6\n"
        )
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        with (
            patch.object(gw, "_gh", return_value=URL),
            pytest.raises(PermanentError, match="無法乾淨套用"),
        ):
            gw.create_followup("pr1-followup", base, source, [FINDING])

    def test_pauto_gw_062_findings_only_followup_makes_empty_commit(self, tmp_path: Path) -> None:
        """PAUTO-GW-062: 沒有程式碼（只有 findings）→ 空 commit 的 draft PR，不套任何差異"""
        repo, _base, _source = make_world(tmp_path, main_edit=MAIN_OK)
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        with patch.object(gw, "_gh", return_value=URL):
            pr = gw.create_followup("pr2-followup", "", "", [FINDING])
        assert pr == 77
        wt = repo / ".claude" / "worktrees" / "pr2-followup"
        assert (wt / "a.py").read_text(encoding="utf-8") == MAIN_OK
