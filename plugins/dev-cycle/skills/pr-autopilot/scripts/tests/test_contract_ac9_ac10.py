"""AC-9（清理核准要列出實際會移除的東西）與 AC-10（不認領 CLOSED 或 owner 不明的 PR）。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fakes import BRANCH, FakeWorld, make_config
from harness import drive, new_store, run_once
from pr_autopilot import approvals
from pr_autopilot.adapters import CleanWtCleaner, GhCli, SubprocessShell
from pr_autopilot.phases import Phase
from pr_autopilot.ports import CleanupError, GhError, ShellResult
from pr_autopilot.state import Status

# ------------------------------------------------------------------ AC-10


class _Listing:
    def __init__(self, prs: list[dict[str, object]]) -> None:
        self.stdout = json.dumps(prs)

    def run(self, argv: list[str], **_: object) -> ShellResult:
        assert argv[:3] == ["gh", "pr", "list"]
        return ShellResult(0, self.stdout, "")


def _pr(number: int, state: str, owner: str | None = "acme") -> dict[str, object]:
    data: dict[str, object] = {
        "number": number,
        "state": state,
        "headRefOid": "a" * 40,
        "headRefName": "feat/x",
        "baseRefName": "main",
    }
    if owner is not None:
        data["headRepositoryOwner"] = {"login": owner}
    return data


def _find(prs: list[dict[str, object]], head_owner: str | None) -> object:
    gh = GhCli(_Listing(prs), repo="acme/widgets", head_owner=head_owner, base="main")  # type: ignore[arg-type]
    return gh.find_pr_by_head("feat/x")


def test_a_closed_pr_is_never_claimed() -> None:
    assert _find([_pr(7, "CLOSED")], "acme") is None


def test_a_newer_closed_pr_does_not_shadow_the_merged_one() -> None:
    got = _find([_pr(9, "CLOSED"), _pr(5, "MERGED")], "acme")
    assert got is not None and got.number == 5  # type: ignore[attr-defined]


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
def test_unknown_head_owner_claims_nothing_and_says_so(state: str) -> None:
    with pytest.raises(GhError, match="owner"):
        _find([_pr(9, state, "mallory")], None)


def test_unknown_head_owner_with_no_candidate_is_just_no_pr() -> None:
    assert _find([], None) is None
    assert _find([_pr(9, "CLOSED")], None) is None


def test_preflight_does_not_adopt_a_closed_pr_of_the_branch(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=0)
    store, config = new_store(tmp_path), make_config()
    drive(world, store, config, stop_on=lambda _: getattr(store.load(), "pr", None) is not None)
    s = store.load()
    assert s is not None and s.pr is not None
    closed = s.pr
    world.pr["state"] = "CLOSED"

    other = new_store(tmp_path / "second")
    run_once(world, other, config)
    again = other.load()
    assert again is not None and again.pr != closed


# ------------------------------------------------------------------ AC-9：runner


def _scenario(tmp_path: Path) -> FakeWorld:
    world = FakeWorld(tmp_path, commits=0)
    world.cleanup_safe = {BRANCH}
    world.cleanup_worktrees = {BRANCH: [("/wt/feat", [".env", "notes/secret.txt"])]}
    return world


def _until_request(world: FakeWorld, store, config) -> None:  # type: ignore[no-untyped-def]
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.CLEANED and r.status is Status.WAITING_HUMAN,
    )


def _approve(store, payload) -> None:  # type: ignore[no-untyped-def]
    with store.lock():
        s = store.load()
        assert s is not None
        store.save(
            approvals.grant(s, "destructive_cleanup", statement="ok", payload=payload, now=1.0)
        )


def test_cleanup_request_lists_worktrees_and_ignored_files(tmp_path: Path) -> None:
    world, store, config = _scenario(tmp_path), new_store(tmp_path), make_config()
    _until_request(world, store, config)
    s = store.load()
    assert s is not None and s.pause is not None
    assert s.pause["request"] == {
        "branches": [BRANCH],
        "worktrees": [{"path": "/wt/feat", "ignored": [".env", "notes/secret.txt"]}],
    }
    for text in (BRANCH, "/wt/feat", ".env", "notes/secret.txt"):
        assert text in s.pause["detail"]


def test_unchanged_inventory_is_cleaned_after_approval(tmp_path: Path) -> None:
    world, store, config = _scenario(tmp_path), new_store(tmp_path), make_config()
    _until_request(world, store, config)
    _approve(store, store.load().pause["request"])  # type: ignore[union-attr,index]
    run_once(world, store, config)
    assert world.counts["cleanup_delete"] == 1


@pytest.mark.parametrize(
    "changed",
    [
        [("/wt/feat", [".env", "notes/secret.txt", "new.db"])],
        [("/wt/feat", [".env"])],
        [("/wt/other", [".env", "notes/secret.txt"])],
        [],
    ],
)
def test_changed_inventory_voids_the_approval(
    tmp_path: Path, changed: list[tuple[str, list[str]]]
) -> None:
    world, store, config = _scenario(tmp_path), new_store(tmp_path), make_config()
    _until_request(world, store, config)
    _approve(store, store.load().pause["request"])  # type: ignore[union-attr,index]
    world.cleanup_worktrees = {BRANCH: changed}
    run_once(world, store, config)
    s = store.load()
    assert world.counts["cleanup_delete"] == 0
    assert s is not None and s.status is Status.WAITING_HUMAN


def test_unreadable_inventory_blocks_cleanup(tmp_path: Path) -> None:
    world, store, config = _scenario(tmp_path), new_store(tmp_path), make_config()
    _until_request(world, store, config)
    _approve(store, store.load().pause["request"])  # type: ignore[union-attr,index]
    world.fault("cleaner.inventory", CleanupError("讀不到清單"), times=99)
    run_once(world, store, config)
    s = store.load()
    assert world.counts["cleanup_delete"] == 0
    assert s is not None and s.status is Status.BLOCKED


# ------------------------------------------------------------------ AC-9：真實 git


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=30,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / ".gitignore").write_text(".env\ncache/\nwt/\n", encoding="utf-8")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "worktree", "add", "-q", "-b", "feat/x", str(root / "wt" / "x"))
    return root


def _cleaner(repo: Path) -> CleanWtCleaner:
    return CleanWtCleaner(SubprocessShell(), repo / "clean_wt.sh", cwd=repo)


def test_inventory_lists_every_ignored_file_not_just_directories(repo: Path) -> None:
    wt = repo / "wt" / "x"
    (wt / ".env").write_text("A=1", encoding="utf-8")
    (wt / "cache" / "deep").mkdir(parents=True)
    (wt / "cache" / "deep" / "data.db").write_text("x", encoding="utf-8")

    got = _cleaner(repo).inventory("feat/x")

    assert [Path(w.path).resolve() for w in got] == [wt.resolve()]
    assert got[0].ignored == (".env", "cache/deep/data.db")


def test_inventory_of_a_branch_without_worktree_is_empty(repo: Path) -> None:
    _git(repo, "branch", "feat/y")
    assert _cleaner(repo).inventory("feat/y") == ()


def test_inventory_of_a_missing_worktree_directory_is_an_error(repo: Path) -> None:
    shutil.move(str(repo / "wt" / "x"), str(repo / "wt" / "moved"))
    with pytest.raises(CleanupError, match="路徑不存在"):
        _cleaner(repo).inventory("feat/x")


def test_inventory_refuses_a_worktree_that_lost_its_git_link(repo: Path) -> None:
    """`.git` 不見時 git 會往上走到主 repo，回傳空清單；那不是「沒有 ignored 檔案」。"""
    (repo / "wt" / "x" / ".git").unlink()
    (repo / "wt" / "x" / ".env").write_text("A=1", encoding="utf-8")
    with pytest.raises(CleanupError):
        _cleaner(repo).inventory("feat/x")


def test_inventory_failure_of_git_is_an_error_not_an_empty_list(tmp_path: Path) -> None:
    class _Broken:
        def run(self, argv: list[str], **_: object) -> ShellResult:
            return ShellResult(128, "", "fatal: boom")

    with pytest.raises(CleanupError, match="boom"):
        CleanWtCleaner(_Broken(), tmp_path / "clean_wt.sh").inventory("feat/x")  # type: ignore[arg-type]
