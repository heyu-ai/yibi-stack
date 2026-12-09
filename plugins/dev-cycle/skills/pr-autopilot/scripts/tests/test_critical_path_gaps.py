"""關鍵路徑的邊界鎖定：每一條都對應「改壞一行 production code 而測試仍全綠」的缺口。"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
from pathlib import Path

import pytest
from fakes import BRANCH, REPO, FakeWorld, make_config
from harness import drive, new_store
from pr_autopilot import cli, resolve
from pr_autopilot.adapters import CleanWtCleaner, FileAgentWork, GhCli, SubprocessShell
from pr_autopilot.config import Config
from pr_autopilot.phases import Phase
from pr_autopilot.ports import (
    AgentResultError,
    FollowupConflict,
    GhError,
    ShellResult,
)
from pr_autopilot.runner import Runner, classify_paths
from pr_autopilot.state import Status
from test_adapters_git import World as GitWorld
from test_adapters_git import sh, write_commit

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")

# ------------------------------------------------------------ AC-1：審查中的 accept-head


def test_accept_head_during_review_discards_that_round_and_reviews_the_new_head(
    tmp_path: Path,
) -> None:
    world, store, config = FakeWorld(tmp_path, commits=0), new_store(tmp_path), make_config()
    moved: list[str] = []

    def push_by_someone_else(w: FakeWorld) -> None:
        moved.append(w.external_push())
        w.local_head = moved[0]

    world.on("reviewers.poll", push_by_someone_else, nth=1)
    drive(world, store, config, stop_on=lambda r: r.status is Status.BLOCKED)
    state = store.load()
    assert state is not None and state.phase is Phase.REVIEW_ROUND_N
    old_head = state.head_sha

    new = resolve.accept_remote_head(state, live_head=moved[0], statement="看過", now=1.0)

    assert (new.phase, new.round, new.reviewed_head) == (Phase.CI_REGISTERED, 0, None)
    assert "1" not in new.reviewers and "1" not in new.findings and not new.skip_review
    with store.lock():
        store.save(new)
    drive(world, store, config, stop_on=lambda r: r.phase is Phase.FIXES_PUSHED)
    after = store.load()
    assert after is not None and after.round == 1
    assert {job.rsplit("-", 1)[-1] for job in world.job_heads} == {old_head, moved[0]}
    assert all(job["id"].endswith(moved[0]) for job in after.reviewers["1"].values())
    assert moved[0] in world.pr["comments"][-1]["body"]


# ------------------------------------------------------------ AC-6：分類規則逐條


@pytest.mark.parametrize(
    ("path", "kinds"),
    [
        ("main.tf", ["terraform_apply"]),
        ("env/prod.tfvars", ["terraform_apply"]),
        ("main.tf.json", ["terraform_apply"]),
        ("env/prod.tfvars.json", ["terraform_apply"]),
        ("INFRA/Main.TF", ["terraform_apply"]),
        ("backend/alembic/versions/001.py", ["db_migration"]),
        ("app/migrations/0002.py", ["db_migration"]),
        ("migrations/0001.sql", ["db_migration"]),
        ("prisma/migrations_lock.toml", ["db_migration"]),
        ("docs/migrations.md", []),
        ("src/tf.py", []),
        ("terraform.tfstate.md", []),
    ],
)
def test_each_infra_rule_on_its_own(path: str, kinds: list[str]) -> None:
    assert classify_paths([path]) == kinds


# ------------------------------------------------------------ AC-5：CI 派修上限的預設值


def test_the_default_ci_fix_limit_is_three(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=0), new_store(tmp_path)
    world.ci_default = [[("lint", "fail")]]

    drive(world, store, make_config(), stop_on=lambda r: r.status is Status.BLOCKED, max_runs=300)

    state = store.load()
    assert state is not None and (state.pause or {})["reason"] == "ci_fix_limit"
    assert world.counts["agent_submit:ci_fix"] == 3


# ------------------------------------------------------------ AC-10：production 接線


def _production_github(tmp_path: Path, base: str, cwd: Path) -> GhCli:
    config = Config(repo=REPO, branch=BRANCH, base=base, voices=())
    args = argparse.Namespace(clean_wt_script=str(tmp_path / "clean_wt.sh"))
    ports = cli._production_ports(
        config, {**cli.RUN_DEFAULTS, "voices": []}, args, tmp_path / "state", cwd
    )
    assert isinstance(ports.github, GhCli)
    return ports.github


@needs_git
def test_production_ports_claim_only_prs_from_the_origin_owner_and_base(tmp_path: Path) -> None:
    sh("init", "-b", "main", str(tmp_path / "repo"), cwd=tmp_path)
    repo = tmp_path / "repo"
    sh("remote", "add", "origin", "git@github.com:acme/widgets.git", cwd=repo)

    gh = _production_github(tmp_path, "develop", repo)

    assert (gh.head_owner, gh.base) == ("acme", "develop")


class _Listing:
    def __init__(self, prs: list[dict[str, object]]) -> None:
        self.prs = prs

    def run(self, argv: list[str], **_: object) -> ShellResult:
        assert argv[:3] == ["gh", "pr", "list"], argv
        return ShellResult(0, json.dumps(self.prs), "")


def test_preflight_with_the_real_gh_adapter_does_not_adopt_a_closed_pr(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    closed = {
        "number": 7,
        "state": "CLOSED",
        "headRefOid": "a" * 40,
        "headRefName": BRANCH,
        "baseRefName": "main",
        "headRepositoryOwner": {"login": "acme"},
    }
    gh = GhCli(_Listing([closed]), repo=REPO, head_owner="acme", base="main")

    result = Runner(store, dataclasses.replace(world.ports(), github=gh), make_config()).run()

    state = store.load()
    assert state is not None and state.pr is None
    assert (result.phase, result.reason) == (Phase.PUSH, "approval_required")


# ------------------------------------------------------------ AC-9：inventory 不受 GIT_* 影響


@needs_git
def test_inventory_ignores_inherited_git_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    repo, decoy = tmp_path / "repo", tmp_path / "decoy"
    for root in (repo, decoy):
        sh("init", "-b", "main", str(root), cwd=tmp_path)
        write_commit(root, ".gitignore", ".env\nwt/\n", "init")
    sh("worktree", "add", "-b", "feat/x", str(repo / "wt"), cwd=repo)
    (repo / "wt" / ".env").write_text("A=1", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))

    got = CleanWtCleaner(SubprocessShell(), repo / "clean_wt.sh", cwd=repo).inventory("feat/x")

    assert [w.ignored for w in got] == [(".env",)]


# ------------------------------------------------------------ AC-3：follow-up 搬移標記


@needs_git
@pytest.mark.parametrize("message", ["別人的 commit", "搬移 {since}..{other} 的修復差異"])
def test_a_same_named_branch_without_this_followups_marker_is_not_adopted(
    tmp_path: Path, message: str
) -> None:
    world = GitWorld(tmp_path)
    world.feature()
    since = write_commit(world.work, "a.txt", "since\n", "pr")
    source = write_commit(world.work, "a.txt", "source\n", "fix")
    sh("checkout", "-b", "followup/pr-101-fixes", "origin/main", cwd=world.work)
    write_commit(world.work, "b.txt", "b\n", message.format(since=since[:12], other="0" * 12))

    with pytest.raises(FollowupConflict, match="同名"):
        world.git.followup_branch_sha(
            name="followup/pr-101-fixes",
            from_ref="origin/main",
            source_ref=source,
            since_ref=since,
        )


# ------------------------------------------------------------ AC-4：型別不符


@pytest.mark.parametrize(
    "data",
    [
        {"ok": "yes", "payload": {}},
        {"ok": 1, "payload": {}},
        {"ok": True, "payload": []},
        {"ok": True},
        [],
    ],
)
def test_agent_results_with_wrong_types_are_rejected(tmp_path: Path, data: object) -> None:
    work = FileAgentWork(tmp_path)
    stem = work._stem("k")
    stem.with_name(stem.name + ".result.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(AgentResultError):
        work.collect("k")


class _Reply:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout

    def run(self, argv: list[str], **_: object) -> ShellResult:
        return ShellResult(0, self.stdout, "")


def test_a_non_object_where_gh_returns_a_user_is_a_gh_error() -> None:
    """``user`` 是字串時內部會丟 AttributeError；要轉成 GhError 才會停在 blocked。"""
    gh = GhCli(_Reply('[{"id": 1, "body": "x", "user": "someone"}]'), repo=REPO)

    with pytest.raises(GhError, match="格式"):
        gh.list_comments(1)


def test_a_gh_format_error_blocks_the_run(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    ports = dataclasses.replace(world.ports(), github=GhCli(_Reply("{}"), repo=REPO))

    result = Runner(store, ports, make_config()).run()

    assert (result.status, result.reason) == (Status.BLOCKED, "fatal_error")
