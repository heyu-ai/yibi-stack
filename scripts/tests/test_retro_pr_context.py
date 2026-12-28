"""`pr_context.py`：以 REST 讀取 /pr-retro 需要的 PR 身分與 context。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest
from retro_fake_gh import FakeGh, make_pr

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "plugins/growth/skills/pr-retrospective/scripts/pr_context.py"
)


class Sandbox:
    """獨立的 HOME、git repo 與只含 fake gh／git 的 PATH。"""

    def __init__(self, root: Path) -> None:
        self.gh = FakeGh(root / "bin")
        git = shutil.which("git")
        assert git is not None
        (root / "bin/git").symlink_to(git)
        self.repo = root / "repo"
        self.repo.mkdir()
        (root / "home").mkdir()
        self.env = {
            "HOME": str(root / "home"),
            "PATH": str(root / "bin"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }

    def git(self, *args: str) -> None:
        subprocess.run(  # nosec B603 B607
            ["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True
        )

    def init(self, branch: str = "feat/x", **remotes: str) -> None:
        self.git("init", "-q", "-b", branch)
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "s",
            "--allow-empty",
        )
        for name, url in (remotes or {"origin": "https://github.com/acme/widget.git"}).items():
            self.git("remote", "add", name, url)

    def run(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # nosec B603
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )


@pytest.fixture
def box(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def _context(box: Sandbox, number: int = 42) -> subprocess.CompletedProcess[str]:
    return box.run("context", "--pr", str(number), "--repo", "acme/widget")


@pytest.mark.parametrize(
    "args",
    [
        ["pr", "view", "42"],
        ["repo", "view"],
        ["api", "graphql"],
        ["api", "rate_limit"],
        ["api", "repos/acme/widget/releases"],
        ["api", "repos/acme/widget/pulls", "-f", "head=a:b"],
    ],
)
def test_fake_gh_rejects_non_rest_calls(box: Sandbox, args: list[str]) -> None:
    """負向對照：fake gh 不擋的話，「沒有 GraphQL」的斷言沒有意義。


    spec: retro-pr-context-read#context-read-rest-only
    tc: RETCTX-EG-001
    """
    result = subprocess.run(  # nosec B603
        [str(box.gh.path), *args], capture_output=True, text=True, timeout=20, check=False
    )
    assert result.returncode != 0
    assert len(box.gh.violations()) == 1


def test_context_runs_as_shipped(box: Sandbox) -> None:
    """出貨版 context 能執行。

    spec: retro-pr-context-read#context-read-rest-only
    tc: RETCTX-SMK-001
    """
    box.gh.add(make_pr(42))
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["title"] == "Fix paging"
    assert box.gh.violations() == []


def test_context_fields_all_come_from_rest(box: Sandbox) -> None:
    """spec: retro-pr-context-read#context-read-rest-only
    tc: RETCTX-ST-001
    """
    box.gh.add(
        make_pr(
            42,
            commits=["feat: one", "fix: two"],
            files=["a.py", "b.py"],
            comments=[("chatgpt-codex-connector[bot]", "R1")],
        )
    )
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "url": "https://github.com/acme/widget/pull/42",
        "title": "Fix paging",
        "body": "說明",
        "state": "OPEN",
        "mergedAt": None,
        "labels": ["bug"],
        "additions": 12,
        "deletions": 3,
        "commits": ["feat: one", "fix: two"],
        "files": ["a.py", "b.py"],
        "reviewer_comments": ["R1"],
    }
    assert box.gh.violations() == []
    assert box.gh.requests()


@pytest.mark.parametrize("count", [100, 101, 250])
@pytest.mark.parametrize("field", ["commits", "files", "reviewer_comments"])
def test_context_reads_every_page(box: Sandbox, field: str, count: int) -> None:
    """spec: retro-pr-context-read#context-read-all-pages
    tc: RETCTX-ST-002
    """
    items = [f"item-{n}" for n in range(count)]
    kwargs: dict[str, object] = {}
    if field == "reviewer_comments":
        kwargs["comments"] = [("claude[bot]", text) for text in items]
    else:
        kwargs[field] = items
    box.gh.add(make_pr(42, **kwargs))  # type: ignore[arg-type]
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)[field] == items
    assert box.gh.violations() == []


@pytest.mark.parametrize(("key", "count"), [("commits", 251), ("changed_files", 3001)])
def test_context_refuses_lists_github_cannot_return_in_full(
    box: Sandbox, key: str, count: int
) -> None:
    """GitHub 清單端點有上限；讀不完整時要停止，不交出部分資料。"""
    pr = make_pr(42)
    pr["object"][key] = count
    box.gh.add(pr)
    result = _context(box)
    assert result.returncode == 1
    assert result.stdout == ""
    assert str(count) in result.stderr


def test_context_keeps_only_ai_reviewer_comments(box: Sandbox) -> None:
    """spec: retro-pr-context-read#reviewer-comments-filtered
    tc: RETCTX-DT-001
    """
    box.gh.add(
        make_pr(
            42,
            comments=[
                ("chatgpt-codex-connector[bot]", "R1"),
                ("claude[bot]", "R2"),
                ("octo-user", "X1"),
                ("dependabot[bot]", "X2"),
            ],
        )
    )
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["reviewer_comments"] == ["R1", "R2"]
    assert "X1" not in result.stdout and "X2" not in result.stdout


@pytest.mark.parametrize(
    ("state", "merged", "merged_at", "expected"),
    [
        ("closed", True, "2026-12-01T00:00:00Z", "MERGED"),
        ("closed", False, None, "CLOSED"),
        ("open", False, None, "OPEN"),
    ],
)
def test_context_state_mapping(
    box: Sandbox, state: str, merged: bool, merged_at: str | None, expected: str
) -> None:
    """spec: retro-pr-context-read#state-merged
    spec: retro-pr-context-read#state-closed-unmerged
    spec: retro-pr-context-read#state-open
    tc: RETCTX-CV-001
    """
    box.gh.add(make_pr(42, state=state, merged=merged, merged_at=merged_at))
    result = _context(box)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert (data["state"], data["mergedAt"]) == (expected, merged_at)


def test_context_any_failed_request_yields_no_output(box: Sandbox) -> None:
    """spec: retro-pr-context-read#context-request-fails
    tc: RETCTX-EG-002
    """
    box.gh.add(make_pr(42, commits=[f"c{n}" for n in range(101)]))
    baseline = _context(box)
    assert baseline.returncode == 0, baseline.stderr
    requests = box.gh.requests()
    for marker in ("/pulls/42", "/commits?", "page=2", "/files?", "/issues/42/comments?"):
        assert any(marker in path for path in requests), marker
    for path in requests:
        for failure in (500, "garbage"):
            box.gh.fail = {path: failure}
            box.gh.save()
            result = _context(box)
            assert result.returncode == 1, (path, failure)
            assert result.stdout == "", (path, failure)
            # 要指出失敗的是哪一項讀取
            assert path.split("?")[0] in result.stderr, (path, failure, result.stderr)


@pytest.mark.parametrize(
    "setup",
    [
        ["open"],
        ["open", "closed", "merged"],
        ["closed"],
        ["merged"],
    ],
)
def test_detect_selects_the_only_candidate(box: Sandbox, setup: list[str]) -> None:
    """spec: retro-pr-context-read#detect-single-candidate
    tc: RETCTX-DT-002
    """
    box.init()
    others = iter([40, 41])
    for kind in setup:
        primary = kind == "open" or len(setup) == 1
        box.gh.add(
            make_pr(
                42 if primary else next(others),
                state="open" if kind == "open" else "closed",
                merged=kind == "merged",
            )
        )
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=42\n"
    assert box.gh.violations() == []


@pytest.mark.parametrize(
    "setup",
    [
        [],
        [(42, "open"), (43, "open")],
        [(40, "closed"), (41, "closed")],
        [(42, "open"), (43, "open"), (40, "closed")],
    ],
)
def test_detect_stops_when_undecidable(box: Sandbox, setup: list[tuple[int, str]]) -> None:
    """spec: retro-pr-context-read#detect-undecidable-stops
    tc: RETCTX-DT-003
    """
    box.init()
    for number, state in setup:
        box.gh.add(make_pr(number, state=state))
    result = box.run("detect")
    assert result.returncode == 1
    assert "PR_NUMBER=" not in result.stdout
    assert "--pr <n>" in result.stderr


def test_detect_fork_layout_searches_target_for_fork_branch(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-fork-layout
    tc: RETCTX-ST-003
    """
    box.init(
        origin="git@github.com:octo-user/widget.git",
        upstream="https://github.com/acme/widget.git",
    )
    box.gh.repos["octo-user/widget"] = "octo-user/widget"
    box.gh.add(make_pr(42, head="octo-user:feat/x"))
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert "PR_NUMBER=42" in result.stdout
    searches = [c for c in box.gh.calls() if c.get("path") == "repos/acme/widget/pulls"]
    assert [c["query"]["head"] for c in searches] == ["octo-user:feat/x"]


def test_detect_uses_current_owner_after_transfer(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-renamed-owner
    tc: RETCTX-ST-005
    """
    box.init(origin="https://github.com/old-owner/widget.git")
    box.gh.repos["old-owner/widget"] = "acme/widget"
    box.gh.add(make_pr(42))
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert "PR_NUMBER=42" in result.stdout
    heads = [c["query"]["head"] for c in box.gh.calls() if c.get("query", {}).get("head")]
    assert heads == ["acme:feat/x"]


@pytest.mark.parametrize("via", ["--repo", "GH_REPO"])
def test_detect_honours_target_repo(box: Sandbox, via: str) -> None:
    box.init()
    box.gh.add(make_pr(7, repo="acme/other"), repo="acme/other")
    if via == "GH_REPO":
        box.env["GH_REPO"] = "acme/other"
        result = box.run("detect")
    else:
        result = box.run("detect", "--repo", "acme/other")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=7\n"


@pytest.mark.parametrize("failure", [502, "network"])
def test_detect_request_failure_is_not_reported_as_no_pr(box: Sandbox, failure: object) -> None:
    """spec: retro-pr-context-read#detect-request-fails
    tc: RETCTX-EG-003
    """
    box.init()
    box.gh.add(make_pr(42))
    assert box.run("detect").returncode == 0
    (search,) = [path for path in box.gh.requests() if "/pulls?" in path]
    box.gh.fail = {search: failure}
    box.gh.save()
    result = box.run("detect")
    assert result.returncode == 1
    assert "PR_NUMBER=" not in result.stdout
    assert "查詢失敗" in result.stderr and "找不到" not in result.stderr


def test_cwd_repo_uses_current_name_after_rename(box: Sandbox) -> None:
    """spec: retro-pr-context-read#cwd-repo-renamed
    tc: RETCTX-ST-004
    """
    box.init(origin="https://github.com/acme/old-widget.git")
    box.gh.repos["acme/old-widget"] = "acme/widget"
    box.gh.save()
    result = box.run("cwd-repo")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "acme/widget\n"


@pytest.mark.parametrize(
    "remotes",
    [
        {"origin": "https://github.com/acme/widget.git"},
        {"origin": "https://github.com/acme/widget"},
        {"origin": "git@github.com:acme/widget.git"},
        {"origin": "ssh://git@github.com/acme/widget.git"},
        {
            "origin": "git@github.com:octo-user/widget.git",
            "upstream": "https://github.com/acme/widget.git",
        },
    ],
)
def test_cwd_repo_parses_remote_urls(box: Sandbox, remotes: dict[str, str]) -> None:
    """spec: retro-pr-context-read#cwd-repo-renamed
    tc: RETCTX-CV-002
    """
    box.init(**remotes)
    box.gh.repos["octo-user/widget"] = "octo-user/widget"
    result = box.run("cwd-repo")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "acme/widget\n"


@pytest.mark.parametrize("case", ["not-git", "no-remote", "api-404"])
def test_cwd_repo_fails_loudly_when_unknown(box: Sandbox, tmp_path: Path, case: str) -> None:
    """spec: retro-pr-context-read#cwd-repo-unknown-or-different
    tc: RETCTX-EG-004
    """
    if case == "no-remote":
        box.git("init", "-q")
    elif case == "api-404":
        box.init(origin="https://github.com/acme/gone.git")
    result = box.run("cwd-repo")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "[FAIL]" in result.stderr


def test_identity_returns_the_pr_url(box: Sandbox) -> None:
    box.gh.add(make_pr(42))
    result = box.run("identity", "--pr", "42", "--repo", "acme/widget")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "https://github.com/acme/widget/pull/42\n"


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/acme/widget/pull/42",
        "https://example.com/acme/widget/pull/42",
        "https://github.com/acme/widget/issues/42",
        "https://github.com/acme/widget/pull/42/files",
        "https://github.com/acme/widget/pull/43",
        "",
        None,
    ],
)
def test_identity_rejects_invalid_or_mismatched_url(box: Sandbox, url: str | None) -> None:
    """spec: retro-pr-context-read#pr-url-invalid-stops
    tc: RETCTX-VL-002
    """
    if url is not None:
        box.gh.add(make_pr(42, url=url))
    result = box.run("identity", "--pr", "42", "--repo", "acme/widget")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "[FAIL]" in result.stderr
