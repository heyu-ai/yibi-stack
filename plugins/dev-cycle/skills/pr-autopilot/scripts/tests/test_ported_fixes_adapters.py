"""比對時重現的缺陷（adapter 層）：follow-up 分支的中斷恢復用真實 git；gh 解析用固定輸出。"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pr_autopilot.adapters import FileAgentWork, FollowupConflict, GhCli, GitCli, SubprocessShell
from pr_autopilot.ports import AgentResultError, GhError, ShellResult
from test_adapters_git import World, sh, write_commit

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")

NAME = "followup/pr-101-fixes"


class Killed(BaseException):
    pass


class DyingShell:
    """在第一個符合 ``when`` 的 git 指令之後「行程死亡」：之後任何指令（含清理）都不再執行。"""

    def __init__(self, when: str) -> None:
        self.real = SubprocessShell()
        self.when = when
        self.dead = False

    def run(self, argv: Sequence[str], **kwargs: Any) -> ShellResult:
        if self.dead:
            raise Killed()
        result = self.real.run(argv, **kwargs)
        if self.when in " ".join(argv):
            self.dead = True
            raise Killed()
        return result


def make_source(world: World) -> tuple[str, str]:
    world.feature()
    since = write_commit(world.work, "a.txt", "L1\nl2\nl3\nl4\nl5\nl6\n", "pr content")
    source = write_commit(world.work, "a.txt", "L1\nl2\nl3\nl4\nl5\nFIX\n", "review fix")
    world.git.fetch()
    return since, source


def create(git: GitCli, since: str, source: str) -> str:
    return git.create_followup_branch(
        name=NAME, from_ref="origin/main", source_ref=source, since_ref=since, paths=["a.txt"]
    )


@pytest.mark.parametrize("step", ["worktree add", "apply --3way", "commit -m"])
def test_followup_resumes_after_being_killed_mid_way(tmp_path: Path, step: str) -> None:
    world = World(tmp_path)
    since, source = make_source(world)
    dying = GitCli(DyingShell(step), cwd=world.work, base="main")
    with pytest.raises(Killed):
        create(dying, since, source)

    # 重啟：probe 不得把半成品當完成
    found = world.git.followup_branch_sha(
        name=NAME, from_ref="origin/main", source_ref=source, since_ref=since
    )
    sha = found or create(world.git, since, source)

    assert sh("rev-list", "--count", f"origin/main..{NAME}", cwd=world.work) == "1"
    assert sh("rev-parse", NAME, cwd=world.work) == sha
    assert "FIX" in sh("show", f"{NAME}:a.txt", cwd=world.work)


def test_unregistered_leftover_worktree_directory_is_replaced(tmp_path: Path) -> None:
    """``worktree add`` 做到一半被殺：目錄存在但 git 未登記，``worktree remove`` 清不掉。"""
    world = World(tmp_path)
    since, source = make_source(world)
    leftover = world.work / ".git" / "pr-autopilot" / "worktrees" / "followup-pr-101-fixes"
    leftover.mkdir(parents=True)
    (leftover / "partial.txt").write_text("half", encoding="utf-8")

    sha = create(world.git, since, source)

    assert sh("rev-parse", NAME, cwd=world.work) == sha


def test_preexisting_branch_with_same_name_is_not_adopted(tmp_path: Path) -> None:
    world = World(tmp_path)
    since, source = make_source(world)
    sh("branch", NAME, "origin/main", cwd=world.work)
    with pytest.raises(FollowupConflict, match="同名"):
        world.git.followup_branch_sha(
            name=NAME, from_ref="origin/main", source_ref=source, since_ref=since
        )
    with pytest.raises(FollowupConflict, match="同名"):
        create(world.git, since, source)


class Canned:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout

    def run(self, argv: Sequence[str], **kwargs: Any) -> ShellResult:
        return ShellResult(returncode=0, stdout=self.stdout, stderr="")


@pytest.mark.parametrize(
    ("method", "args", "stdout"),
    [
        ("list_comments", (1,), '[{"body": "x"}'),
        ("list_comments", (1,), "<html>502</html>"),
        ("list_comments", (1,), '{"message": "Not Found"}'),
        ("list_comments", (1,), '["x"]'),
        ("view_pr", (1,), '{"number": null}'),
        ("view_pr", (1,), "[]"),
    ],
)
def test_malformed_gh_output_is_a_typed_error(
    tmp_path: Path, method: str, args: tuple[int, ...], stdout: str
) -> None:
    gh = GhCli(Canned(stdout), repo="acme/widgets", cwd=tmp_path)
    with pytest.raises(GhError):
        getattr(gh, method)(*args)


def test_bad_agent_result_file_is_a_typed_error(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    stem = work._stem("aggregate:1:c1")
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.with_name(stem.name + ".result.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(AgentResultError):
        work.collect("aggregate:1:c1")
