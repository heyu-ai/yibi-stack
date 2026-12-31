"""`pr_context.py`：以 REST 讀取 /pr-retro 需要的 PR 身分與 context。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from retro_fake_gh import AUTHOR, FakeGh, commit_sha, make_pr, read_violations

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
            # 固定 git 診斷為英文，避免系統語言影響斷言。
            "LC_ALL": "C",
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


@pytest.fixture(autouse=True)
def _no_gh_violations(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[None]:
    """失敗路徑也要檢查：被 fake gh 擋下的呼叫同樣只會讓指令 exit 1。"""
    yield
    if request.node.originalname != "test_fake_gh_rejects_non_rest_calls":
        assert read_violations(tmp_path / "bin") == []


def _commit(index: int, headline: str, body: str = "body") -> dict[str, str]:
    return {
        "sha": commit_sha(index),
        "headline": headline,
        "body": body,
        "authoredDate": AUTHOR["date"],
        "author": AUTHOR["name"],
    }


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
        "commits": [_commit(0, "feat: one"), _commit(1, "fix: two")],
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
    got = json.loads(result.stdout)[field]
    if field == "commits":
        got = [commit["headline"] for commit in got]
    assert got == items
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
    box.gh.repos["acme/other"] = "acme/other"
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
    box.gh.save()
    result = box.run("cwd-repo")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "acme/widget\n"


@pytest.mark.parametrize("case", ["not-git", "no-remote", "api-404"])
def test_cwd_repo_fails_loudly_when_unknown(box: Sandbox, case: str) -> None:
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
        "no-such-pr",
    ],
)
def test_identity_rejects_invalid_or_mismatched_url(box: Sandbox, url: str | None) -> None:
    """spec: retro-pr-context-read#pr-url-invalid-stops
    tc: RETCTX-VL-002
    """
    if url != "no-such-pr":
        box.gh.add(make_pr(42, url=url))
    result = box.run("identity", "--pr", "42", "--repo", "acme/widget")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "[FAIL]" in result.stderr


def test_context_commit_entries_keep_sha_body_and_full_headline(box: Sandbox) -> None:
    """spec: retro-pr-context-read#context-commit-details
    tc: RETCTX-CV-003
    """
    headline = "feat: " + "長" * 300
    box.gh.add(make_pr(42, commits=[f"{headline}\r\n\r\n第一行\r\n第二行\r\n"]))
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["commits"] == [_commit(0, headline, "第一行\n第二行")]
    assert AUTHOR["email"] not in result.stdout


def test_context_output_is_split_into_lines(box: Sandbox) -> None:
    """spec: retro-pr-context-read#context-output-segmentable
    tc: RETCTX-CV-004
    """
    box.gh.add(make_pr(42, files=[f"f{n}.py" for n in range(50)]))
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith('{\n  "url"')
    assert max(len(line) for line in result.stdout.splitlines()) < 200


def test_context_tolerates_null_body_and_user(box: Sandbox) -> None:
    """spec: retro-pr-context-read#reviewer-comments-filtered
    tc: RETCTX-DT-006
    """
    box.gh.add(
        make_pr(42, body=None, comments=[(None, "ghost"), ("claude[bot]", None)]),
    )
    result = _context(box)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert (data["body"], data["reviewer_comments"]) == ("", [""])


@pytest.mark.parametrize("repo", ["../widget", "acme/..", "./widget", "acme/.", "a/b/c", "acme"])
def test_repo_argument_rejects_path_segments(box: Sandbox, repo: str) -> None:
    """spec: retro-pr-context-read#repo-name-invalid
    tc: RETCTX-VL-004
    """
    result = box.run("context", "--pr", "42", "--repo", repo)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "owner/name" in result.stderr
    assert box.gh.requests() == []


def test_full_name_with_dot_segment_is_rejected(box: Sandbox) -> None:
    """spec: retro-pr-context-read#repo-name-invalid
    tc: RETCTX-VL-004
    """
    box.init()
    box.gh.repos["acme/widget"] = "acme/.."
    box.gh.save()
    result = box.run("cwd-repo")
    assert result.returncode == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/acme/widget.git",
        "https://github.com.example.invalid/acme/widget.git",
        "git@github.com-work:acme/widget.git",
    ],
)
def test_non_github_remote_stops_and_points_to_overrides(box: Sandbox, url: str) -> None:
    """spec: retro-pr-context-read#remote-unrecognised-hint
    tc: RETCTX-EG-006
    """
    box.init(origin=url)
    result = box.run("cwd-repo")
    assert result.returncode == 1
    assert result.stdout == ""
    for hint in ("--repo owner/name", "--pr <n>", "GH_REPO"):
        assert hint in result.stderr, result.stderr
    assert box.gh.requests() == []


@pytest.mark.parametrize("command", ["detect", "cwd-repo"])
def test_git_failure_reports_git_reason(box: Sandbox, command: str) -> None:
    result = box.run(command)
    assert result.returncode == 1
    assert "not a git repository" in result.stderr


def test_detect_encodes_branch_name_in_query(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-single-candidate
    tc: RETCTX-CV-005
    """
    box.init(branch="feat/a&b#1")
    box.gh.add(make_pr(42, head="acme:feat/a&b#1"))
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=42\n"


def test_detect_detached_head_stops(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-undecidable-stops
    tc: RETCTX-EG-007
    """
    box.init()
    box.git("checkout", "-q", "--detach")
    box.gh.add(make_pr(42))
    result = box.run("detect")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "不在任何分支" in result.stderr and "--pr <n>" in result.stderr


@pytest.mark.parametrize(
    "config",
    [
        {"merge": "refs/heads/feat/x", "remote": "origin"},
        {"merge": "refs/heads/review-work", "remote": "upstream"},
        {"merge": "refs/pull/43/head", "remote": "origin"},
        {"pushRemote": "fork"},
        {"pushDefault": "fork"},
        {"pushDefault": "origin", "pushRemote": "fork"},
        {"remote": "fork"},
        {"remote": "upstream"},
        {"merge": "refs/heads/main", "remote": "fork"},
        {"merge": "refs/heads/main", "remote": "origin", "pushRemote": "fork"},
    ],
)
def test_detect_stops_when_tracking_points_elsewhere(box: Sandbox, config: dict[str, str]) -> None:
    """spec: retro-pr-context-read#detect-tracking-mismatch-stops
    tc: RETCTX-DT-007
    """
    box.init(branch="review-work")
    for key, value in config.items():
        section = "remote" if key == "pushDefault" else "branch.review-work"
        box.git("config", f"{section}.{key}", value)
    box.gh.add(make_pr(42, head="acme:review-work"))
    box.gh.add(make_pr(43, head="acme:feat/x"))
    result = box.run("detect")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "--pr <n>" in result.stderr


@pytest.mark.parametrize(
    ("default", "config"),
    [
        ("main", {"merge": "refs/heads/review-work", "remote": "origin"}),
        ("main", {"merge": "refs/heads/main", "remote": "origin"}),
        ("main", {"merge": "refs/heads/main", "remote": "upstream"}),
        ("develop", {"merge": "refs/heads/develop", "remote": "origin"}),
        ("main", {"pushRemote": "origin"}),
        ("main", {"pushDefault": "fork", "pushRemote": "origin"}),
        ("main", {"remote": "origin"}),
        ("main", {"remote": "fork", "pushRemote": "origin"}),
        ("main", {"merge": "refs/heads/main", "remote": "."}),
    ],
)
def test_detect_uses_local_name_when_tracking_agrees(
    box: Sandbox, default: str, config: dict[str, str]
) -> None:
    """spec: retro-pr-context-read#detect-tracking-default-branch
    tc: RETCTX-DT-008
    """
    box.init(branch="review-work")
    for key, value in config.items():
        section = "remote" if key == "pushDefault" else "branch.review-work"
        box.git("config", f"{section}.{key}", value)
    box.gh.default_branches["acme/widget"] = default
    box.gh.add(make_pr(42, head="acme:review-work"))
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=42\n"


@pytest.mark.parametrize(("state", "expected"), [("closed", None), ("open", "PR_NUMBER=42\n")])
def test_detect_on_default_branch_needs_an_open_pr(
    box: Sandbox, state: str, expected: str | None
) -> None:
    """spec: retro-pr-context-read#detect-default-branch-history
    tc: RETCTX-DT-009
    """
    box.init(branch="develop")
    box.gh.default_branches["acme/widget"] = "develop"
    box.gh.add(make_pr(42, head="acme:develop", state=state))
    result = box.run("detect")
    if expected is None:
        assert result.returncode == 1
        assert result.stdout == ""
        assert "--pr <n>" in result.stderr
    else:
        assert result.stdout == expected, result.stderr


def test_detect_default_branch_lookup_failure_stops(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-request-fails
    tc: RETCTX-EG-003
    """
    box.init(origin="https://github.com/octo-user/widget.git")
    box.gh.repos["octo-user/widget"] = "octo-user/widget"
    box.env["GH_REPO"] = "acme/widget"
    box.gh.add(make_pr(42, head="octo-user:feat/x"))
    assert box.run("detect").returncode == 0
    box.gh.fail = {"repos/acme/widget": 502}
    box.gh.save()
    result = box.run("detect")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "查詢失敗" in result.stderr


_FORK = {
    "origin": "https://github.com/octo-user/widget.git",
    "upstream": "https://github.com/acme/widget.git",
}


@pytest.mark.parametrize(
    ("resolved", "expected"),
    [
        ({"origin": "base"}, "octo-user/widget"),
        ({"upstream": "base"}, "acme/widget"),
        ({"upstream": "acme/other"}, "acme/other"),
        ({"my.fork": "base"}, "octo-user/widget"),
        ({"origin": "base", "upstream": "octo-user/widget"}, "octo-user/widget"),
    ],
)
def test_cwd_repo_honours_gh_default_repo(
    box: Sandbox, resolved: dict[str, str], expected: str
) -> None:
    """spec: retro-pr-context-read#cwd-repo-gh-default
    tc: RETCTX-DT-010
    """
    box.init(**_FORK)
    box.git("remote", "add", "my.fork", _FORK["origin"])
    for name in ("octo-user/widget", "acme/other"):
        box.gh.repos[name] = name
    box.gh.save()
    for remote, value in resolved.items():
        box.git("config", f"remote.{remote}.gh-resolved", value)
    result = box.run("cwd-repo")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{expected}\n"


def test_cwd_repo_stops_on_conflicting_gh_default_repos(box: Sandbox) -> None:
    """spec: retro-pr-context-read#cwd-repo-gh-default-conflict
    tc: RETCTX-DT-011
    """
    box.init(**_FORK)
    box.gh.repos["octo-user/widget"] = "octo-user/widget"
    box.gh.save()
    for remote in _FORK:
        box.git("config", f"remote.{remote}.gh-resolved", "base")
    result = box.run("cwd-repo")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "--repo" in result.stderr


def test_detect_accepts_a_slash_branch_tracking_the_same_name(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-tracking-default-branch
    tc: RETCTX-DT-013
    """
    box.init(branch="feat/x")
    box.git("config", "branch.feat/x.remote", "origin")
    box.git("config", "branch.feat/x.merge", "refs/heads/feat/x")
    box.gh.add(make_pr(42))
    result = box.run("detect")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=42\n"


def test_detect_stops_on_the_fork_default_branch(box: Sandbox) -> None:
    """spec: retro-pr-context-read#detect-default-branch-history
    tc: RETCTX-EG-008
    """
    box.init(
        branch="master",
        origin="https://github.com/octo-user/widget.git",
        upstream="https://github.com/acme/widget.git",
    )
    box.gh.repos["octo-user/widget"] = "octo-user/widget"
    box.gh.default_branches["octo-user/widget"] = "master"
    box.gh.add(make_pr(42, head="octo-user:master", state="closed", merged=True))
    result = box.run("detect")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "--pr <n>" in result.stderr


def test_unresolvable_gh_default_repo_stops(box: Sandbox) -> None:
    """spec: retro-pr-context-read#cwd-repo-gh-default
    tc: RETCTX-EG-009
    """
    box.init()
    box.git("config", "remote.origin.gh-resolved", "acme/missing")
    result = box.run("cwd-repo")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "無法解析" in result.stderr


@pytest.mark.parametrize("command", ["detect", "cwd-repo"])
def test_git_config_failure_is_not_read_as_unset(box: Sandbox, command: str) -> None:
    """spec: retro-pr-context-read#detect-request-fails
    tc: RETCTX-EG-010
    """
    box.init()
    box.gh.add(make_pr(42))
    git = box.gh.path.parent / "git"
    real = git.resolve()
    git.unlink()
    git.write_text(
        f'#!/bin/sh\nif [ "$1" = config ]; then echo broken >&2; exit 2; fi\nexec "{real}" "$@"\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    result = box.run(command)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "git config 讀取失敗" in result.stderr


def test_detect_stops_without_a_default_branch(box: Sandbox) -> None:
    box.init()
    box.gh.default_branches["acme/widget"] = None  # type: ignore[assignment]
    box.gh.add(make_pr(42))
    result = box.run("detect")
    assert result.returncode == 1
    assert "default_branch" in result.stderr


def test_context_accepts_a_commit_without_author(box: Sandbox) -> None:
    pr = make_pr(42)
    pr["commits"][0]["commit"]["author"] = None
    box.gh.add(pr)
    result = _context(box)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["commits"][0]["author"] is None


@pytest.mark.parametrize("gh_repo", [None, "acme/widget"])
def test_unreadable_origin_hint_is_actionable(box: Sandbox, gh_repo: str | None) -> None:
    """提示裡的做法要真的有用：detect 一定要解析 origin，只設 GH_REPO 沒有用。"""
    box.init(origin="git@github-work:acme/widget.git")
    if gh_repo:
        box.env["GH_REPO"] = gh_repo
    result = box.run("detect")
    assert result.returncode == 1
    assert "請給 --pr <n>" in result.stderr
