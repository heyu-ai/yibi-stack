"""PR review 找出的缺陷：每個測試都先在修正前以斷言失敗。

git 相關的缺陷用 **真實 git**（暫存 repo＋bare remote）驗證：記憶體 fake 回傳固定清單、
只認 ``origin/main``，正是這些缺陷當初漏網的原因。
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path
from typing import Any

import pytest
from fakes import BRANCH, PR_NUMBER, REPO, FakeWorld, make_config
from harness import new_store
from pr_autopilot.adapters import GitCli, SubprocessShell
from pr_autopilot.phases import Phase
from pr_autopilot.ports import Ports
from pr_autopilot.runner import Runner, RunResult
from pr_autopilot.state import State, StateStore, Status
from test_adapters_git import World as GitWorld
from test_adapters_git import sh, write_commit

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")


class MirrorGit(GitCli):
    """真實 GitCli；push 成功後把遠端 head 反映到記憶體 GitHub（fake 的 PR 看得到）。"""

    def __init__(self, repo: GitWorld, world: FakeWorld, *, base: str = "main") -> None:
        super().__init__(SubprocessShell(), cwd=repo.work, base=base)
        self.world = world

    def push(self, branch: str) -> None:
        super().push(branch)
        sha = self.local_branch_sha(branch)
        assert sha is not None
        self.world.remote_branch[branch] = sha


def seed(store: StateStore, *, base: str = "main", **fields: Any) -> None:
    fields.setdefault("pr", PR_NUMBER)
    with store.lock():
        store.save(State.new(repo=REPO, branch=BRANCH, base=base, **fields))


def load(store: StateStore) -> State:
    state = store.load()
    assert state is not None
    return state


def run(store: StateStore, ports: Ports, **config: Any) -> RunResult:
    return Runner(store, ports, make_config(**config)).run()


# ------------------------------------------------------------ K1 infra gate 綁 PR head


def _at_merge_approval(tmp_path: Path, head: str) -> tuple[FakeWorld, StateStore]:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world._new_pr(BRANCH, head)
    seed(store, head_sha=head, reviewed_head=head, round=1, phase=Phase.MERGE_APPROVAL)
    return world, store


@needs_git
def test_infra_gate_diffs_the_pr_head_even_when_the_checkout_is_the_base(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    repo.feature(BRANCH)
    head = write_commit(repo.work, "main.tf", "x\n", "infra change")
    repo.git.push(BRANCH)
    sh("checkout", "main", cwd=repo.work)
    world, store = _at_merge_approval(tmp_path, head)

    run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    pause = load(store).pause
    assert pause is not None and pause["kind"] == "terraform_apply", pause


@needs_git
def test_infra_gate_blocks_when_the_pr_head_commit_cannot_be_read(tmp_path: Path) -> None:
    repo = GitWorld(tmp_path)
    world, store = _at_merge_approval(tmp_path, "f" * 40)

    result = run(store, dataclasses.replace(world.ports(), git=MirrorGit(repo, world)))

    assert (result.status, result.reason) == (Status.BLOCKED, "fatal_error")
