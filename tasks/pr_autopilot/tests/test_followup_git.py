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


class FailOnceOnCommit:
    """包住 `_run`：第一次遇到 `git commit` 就丟錯，模擬行程在 apply 與 commit 之間被殺。"""

    def __init__(self, gw: GhGateway) -> None:
        self.real = gw._run  # noqa: SLF001
        self.fired = False

    def __call__(self, argv: list[str], input_text: str | None = None) -> str:
        if "commit" in argv and not self.fired:
            self.fired = True
            raise PermanentError("simulated kill before commit")
        return self.real(argv, input_text)


class TestFollowupResume:
    def test_pauto_gw_063_resume_after_kill_between_apply_and_commit(self, tmp_path: Path) -> None:
        """PAUTO-GW-063: apply 成功、commit 前被殺 → 重跑直接 commit，不重複 apply，結果正確"""
        repo, base, source = make_world(tmp_path, main_edit=MAIN_OK)
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        killer = FailOnceOnCommit(gw)
        with (
            patch.object(gw, "_gh", return_value=URL),
            patch.object(gw, "_run", side_effect=killer),
            pytest.raises(PermanentError, match="simulated kill"),
        ):
            gw.create_followup("pr1-followup", base, source, [FINDING])
        with (
            patch.object(gw, "_gh", return_value=URL),
            patch.object(gw, "_run", side_effect=killer),
        ):
            assert gw.create_followup("pr1-followup", base, source, [FINDING]) == 77
        wt = repo / ".claude" / "worktrees" / "pr1-followup"
        assert (wt / "a.py").read_text(encoding="utf-8") == MAIN_OK_PLUS_FIX
        assert git(wt, "rev-list", "--count", "origin/main..HEAD") == "1"  # 恰好一個 commit

    def test_pauto_gw_064_unresolved_conflict_on_resume_reports_conflict(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-GW-064: 衝突後直接重跑 → 明確回報「未解衝突」，不是 git 的 patch does not apply"""
        repo, base, source = make_world(
            tmp_path, main_edit="L1\nline2\nline3\nline4\nline5\nMAIN6\n"
        )
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        with patch.object(gw, "_gh", return_value=URL):
            with pytest.raises(PermanentError, match="無法乾淨套用"):
                gw.create_followup("pr1-followup", base, source, [FINDING])
            with pytest.raises(PermanentError, match="未解衝突"):
                gw.create_followup("pr1-followup", base, source, [FINDING])


class TestIsAncestor:
    def test_pauto_gw_066_is_ancestor_real_git(self, tmp_path: Path) -> None:
        """PAUTO-GW-066: is_ancestor 以真實 git 判斷；非 SHA 拒絕（不把表達式交給 git）"""
        repo, base, source = make_world(tmp_path, main_edit=MAIN_OK)
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        assert gw.is_ancestor(base, source) is True
        assert gw.is_ancestor(source, base) is False
        with pytest.raises(PermanentError, match="SHA"):
            gw.is_ancestor("--output=x", source)
        with pytest.raises(PermanentError, match="SHA"):
            gw.is_ancestor(base, "HEAD")


class TestRefValidation:
    @pytest.mark.parametrize("bad", ["--output={out}", "-p", "HEAD~1", "abc", "main..feat"])
    def test_pauto_vl_065_non_sha_refs_rejected_before_git(self, tmp_path: Path, bad: str) -> None:
        """PAUTO-VL-065: base／source 必須是 40 位 SHA；選項與表達式一律拒絕（防參數注入）"""
        out = tmp_path / "pwned"
        bad = bad.format(out=out)
        repo, base, source = make_world(tmp_path, main_edit=MAIN_OK)
        gw = GhGateway("acme/widgets", repo, tmp_path / "jobs")
        for b, s in ((bad, source), (base, bad)):
            with (
                patch.object(gw, "_gh", return_value=URL),
                pytest.raises(PermanentError, match="SHA"),
            ):
                gw.create_followup("pr9-followup", b, s, [FINDING])
        assert not out.exists()  # 修正前 `--output=` 會真的被 git diff 執行並寫出這個檔案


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
