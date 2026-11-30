"""GitCli：用真實 git（本機 bare remote）驗證，不用 mock。

重點是兩個真實發生過的資料風險：
1. 從 origin/main 建的分支會 track origin/main，``push.default=upstream`` 下一般 push 會直推 main。
2. squash merge 後再 ``checkout <舊 ref> -- <path>`` 會把 main 之後的新改動蓋掉；follow-up 必須只搬
   「修復差異」（since_ref..source_ref），讓 main 的新改動留著。
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
from pr_autopilot.adapters import FollowupConflict, GitCli, SubprocessShell

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")


def sh(*args: str, cwd: Path) -> str:
    out = subprocess.run(  # nosec B603 B607
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return out.stdout.strip()


def write_commit(repo: Path, name: str, text: str, msg: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    sh("add", name, cwd=repo)
    sh("commit", "-m", msg, cwd=repo)
    return sh("rev-parse", "HEAD", cwd=repo)


BASE_TEXT = "l1\nl2\nl3\nl4\nl5\nl6\n"


class World:
    def __init__(self, tmp: Path) -> None:
        self.remote = tmp / "origin.git"
        self.work = tmp / "work"
        self.other = tmp / "other"
        sh("init", "--bare", "-b", "main", str(self.remote), cwd=tmp)
        sh("clone", str(self.remote), str(self.work), cwd=tmp)
        sh("config", "push.default", "upstream", cwd=self.work)  # 使用者的實際設定
        write_commit(self.work, "a.txt", BASE_TEXT, "init")
        sh("branch", "-M", "main", cwd=self.work)
        sh("push", "-u", "origin", "main", cwd=self.work)
        sh("clone", str(self.remote), str(self.other), cwd=tmp)
        self.git = GitCli(SubprocessShell(), cwd=self.work, base="main")

    def feature(self, name: str = "feat/x") -> None:
        # 重現事故：從 origin/main 建分支，upstream 就是 origin/main
        sh("checkout", "-b", name, "origin/main", cwd=self.work)

    def remote_sha(self, ref: str) -> str:
        return sh("rev-parse", ref, cwd=self.remote)

    def main_advances(self, name: str, text: str, msg: str) -> str:
        sh("pull", "--ff-only", cwd=self.other)
        sha = write_commit(self.other, name, text, msg)
        sh("push", "origin", "main", cwd=self.other)
        return sha


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_current_branch_head_and_cleanliness(world: World) -> None:
    world.feature()
    head = write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    assert world.git.current_branch() == "feat/x"
    assert world.git.head() == head
    assert world.git.is_clean()
    (world.work / "untracked.txt").write_text("x", encoding="utf-8")
    assert not world.git.is_clean(), "untracked 檔案也算不乾淨（--untracked-files=all）"


def test_is_clean_ignores_the_users_showuntrackedfiles_setting(world: World) -> None:
    sh("config", "status.showUntrackedFiles", "no", cwd=world.work)
    (world.work / "secret-notes.txt").write_text("x", encoding="utf-8")
    assert not world.git.is_clean()


def test_push_with_explicit_refspec_never_touches_main_even_when_tracking_it(world: World) -> None:
    world.feature()
    head = write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    main_before = world.remote_sha("refs/heads/main")
    assert sh("rev-parse", "--abbrev-ref", "feat/x@{upstream}", cwd=world.work) == "origin/main"

    world.git.push("feat/x")

    assert world.remote_sha("refs/heads/main") == main_before, "不可直推 main"
    assert world.remote_sha("refs/heads/feat/x") == head


@pytest.mark.parametrize("target", ["main", "master"])
def test_push_to_a_base_branch_is_refused_before_running_git(world: World, target: str) -> None:
    with pytest.raises(ValueError, match="base|main"):
        world.git.push(target)


def test_remote_branch_sha_probe(world: World) -> None:
    world.feature()
    head = write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    assert world.git.remote_branch_sha("feat/x") is None
    world.git.push("feat/x")
    assert world.git.remote_branch_sha("feat/x") == head


def test_fetch_updates_origin_main(world: World) -> None:
    world.feature()
    new_main = world.main_advances("b.txt", "b\n", "main moves")
    assert sh("rev-parse", "origin/main", cwd=world.work) != new_main
    world.git.fetch()
    assert sh("rev-parse", "origin/main", cwd=world.work) == new_main


def test_commits_ahead_and_changed_paths_use_origin_main(world: World) -> None:
    world.feature()
    assert world.git.commits_ahead("main") == 0
    write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    write_commit(world.work, "new.txt", "n\n", "c2")
    assert world.git.commits_ahead("main") == 2
    assert sorted(world.git.changed_paths("main", "HEAD")) == ["a.txt", "new.txt"]


def test_changed_paths_ignore_main_commits_made_after_the_fork(world: World) -> None:
    """三點 diff：main 之後的新 commit 不能被算成這個分支改的檔案。"""
    world.feature()
    write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    world.main_advances("unrelated.txt", "u\n", "main moves")
    world.git.fetch()
    assert world.git.changed_paths("main", "HEAD") == ["a.txt"]


def test_is_ancestor(world: World) -> None:
    world.feature()
    first = write_commit(world.work, "a.txt", "L1\nline2\nline3\n", "c1")
    second = write_commit(world.work, "a.txt", "L1\nL2\nline3\n", "c2")
    assert world.git.is_ancestor(first, second)
    assert not world.git.is_ancestor(second, first)


def test_refuses_to_operate_on_a_detached_head(world: World) -> None:
    sh("checkout", "--detach", cwd=world.work)
    with pytest.raises(RuntimeError, match="detached|分支"):
        world.git.current_branch()


# ---------------------------------------------------------------- follow-up


def _squash_merged_with_newer_main_change(world: World) -> tuple[str, str]:
    """PR 分支改 l1 並 push；main 以 squash 收下它，之後 main 又改了同檔的 l4。

    回傳 (已推送的 PR head A, 尚未推送的修復 commit B)。B 只改 l2。

    main 的新改動（l4）刻意落在修復 hunk 的 context 範圍內、但與修復（l2）隔著一行 l3：
    純 ``git apply`` 因 context 對不上而失敗，``--3way`` 才能乾淨合併。若新改動離得太遠
    （例如 l6），純 apply 也套得上，就證明不了 3-way 是必要的（mutation 驗證抓到過）。
    """
    world.feature()
    a = write_commit(world.work, "a.txt", "L1\nl2\nl3\nl4\nl5\nl6\n", "pr change")
    world.git.push("feat/x")
    world.main_advances("a.txt", "L1\nl2\nl3\nl4\nl5\nl6\n", "squash of PR")  # PR 內容進 main
    world.main_advances(
        "a.txt", "L1\nl2\nl3\nM4\nl5\nl6\n", "later: main changes l4"
    )  # main 的新改動
    b = write_commit(world.work, "a.txt", "L1\nF2\nl3\nl4\nl5\nl6\n", "fix from review")
    world.git.fetch()
    return a, b


def test_followup_carries_only_the_fix_delta_and_keeps_mains_newer_change(
    world: World, tmp_path: Path
) -> None:
    a, b = _squash_merged_with_newer_main_change(world)

    sha = world.git.create_followup_branch(
        name="followup/pr-1-fixes",
        from_ref="origin/main",
        source_ref=b,
        since_ref=a,
        paths=["a.txt"],
    )

    text = sh("show", f"{sha}:a.txt", cwd=world.work)
    assert text == "L1\nF2\nl3\nM4\nl5\nl6", "修復（l2）要在，main 之後的改動（l4=M4）不能被蓋掉"
    # 直接 `checkout <b> -- a.txt` 的結果會是 l4 被還原：這正是要避開的風險
    assert sh("show", f"{b}:a.txt", cwd=world.work) == "L1\nF2\nl3\nl4\nl5\nl6"
    assert sh("rev-parse", f"{sha}^", cwd=world.work) == sh(
        "rev-parse", "origin/main", cwd=world.work
    )


def test_followup_does_not_move_the_current_checkout(world: World) -> None:
    a, b = _squash_merged_with_newer_main_change(world)
    world.git.create_followup_branch(
        name="followup/pr-1-fixes",
        from_ref="origin/main",
        source_ref=b,
        since_ref=a,
        paths=["a.txt"],
    )
    assert sh("rev-parse", "--abbrev-ref", "HEAD", cwd=world.work) == "feat/x"
    assert sh("rev-parse", "HEAD", cwd=world.work) == b
    assert world.git.is_clean()


def test_followup_branch_can_be_pushed_without_touching_main(world: World) -> None:
    a, b = _squash_merged_with_newer_main_change(world)
    main_before = world.remote_sha("refs/heads/main")
    sha = world.git.create_followup_branch(
        name="followup/pr-1-fixes",
        from_ref="origin/main",
        source_ref=b,
        since_ref=a,
        paths=["a.txt"],
    )
    world.git.push("followup/pr-1-fixes")
    assert world.remote_sha("refs/heads/followup/pr-1-fixes") == sha
    assert world.remote_sha("refs/heads/main") == main_before


def test_followup_is_idempotent(world: World) -> None:
    a, b = _squash_merged_with_newer_main_change(world)
    kw = {
        "name": "followup/pr-1-fixes",
        "from_ref": "origin/main",
        "source_ref": b,
        "since_ref": a,
        "paths": ["a.txt"],
    }
    first = world.git.create_followup_branch(**kw)
    second = world.git.create_followup_branch(**kw)
    assert first == second
    assert sh("branch", "--list", "followup/pr-1-fixes", cwd=world.work).count("followup") == 1


def test_followup_conflict_raises_and_leaves_no_branch(world: World) -> None:
    world.feature()
    a = write_commit(world.work, "a.txt", "L1\nl2\nl3\nl4\nl5\nl6\n", "pr change")
    world.git.push("feat/x")
    world.main_advances(
        "a.txt", "L1\nMAIN2\nl3\nl4\nl5\nl6\n", "main changes the same line the fix touches"
    )
    b = write_commit(world.work, "a.txt", "L1\nF2\nl3\nl4\nl5\nl6\n", "fix from review")
    world.git.fetch()
    with pytest.raises(FollowupConflict) as ei:
        world.git.create_followup_branch(
            name="followup/pr-1-fixes",
            from_ref="origin/main",
            source_ref=b,
            since_ref=a,
            paths=["a.txt"],
        )
    assert "a.txt" in str(ei.value)
    assert sh("branch", "--list", "followup/pr-1-fixes", cwd=world.work) == ""
    assert sh("worktree", "list", cwd=world.work).count("\n") == 0, "不得留下半成品 worktree"


def test_followup_requires_origin_main_as_the_base(world: World) -> None:
    a, b = _squash_merged_with_newer_main_change(world)
    with pytest.raises(ValueError, match="origin/main"):
        world.git.create_followup_branch(
            name="followup/x", from_ref="feat/x", source_ref=b, since_ref=a, paths=["a.txt"]
        )
