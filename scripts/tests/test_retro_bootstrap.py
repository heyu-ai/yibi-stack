"""執行出貨的 bootstrap 命令，驗證載入目錄、獨立 shell 與必要 CLI。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from retro_fake_gh import FakeGh, make_pr, read_violations

SKILL = Path(__file__).resolve().parents[2] / "plugins/growth/skills/pr-retrospective"


@pytest.fixture(autouse=True)
def _no_gh_violations(tmp_path: Path) -> Iterator[None]:
    """失敗路徑也要檢查：被 fake gh 擋下的呼叫同樣只會讓指令 exit 1。"""
    yield
    assert read_violations(tmp_path / "bin") == []


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607
        ["git", *args],
        cwd=repo,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"},
        capture_output=True,
        check=True,
        timeout=20,
    )


@pytest.fixture
def caller_worktree(tmp_path: Path) -> Path:
    main = tmp_path / "caller repository"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(
        main,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--allow-empty",
        "-qm",
        "seed",
    )
    _git(main, "remote", "add", "origin", "https://github.com/heyu-ai/local-project.git")
    worktree = tmp_path / "caller worktree"
    _git(main, "worktree", "add", "-q", "-b", "feature", str(worktree))
    nested = worktree / "nested"
    nested.mkdir()
    return nested


def _environment(tmp_path: Path, *, mycelium: bool = True) -> dict[str, str]:
    home = tmp_path / "home"
    registry = home / ".claude/plugins/installed_plugins.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"plugins": {"growth@yibi-stack": [{"installPath": "/stale/cache"}]}})
    )
    binaries = tmp_path / "bin"
    binaries.mkdir()
    # 只提供前置條件的存在性；bootstrap 不應實際執行這些工具。
    for name in ("jq", "gh", *(("mycelium",) if mycelium else ())):
        path = binaries / name
        path.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        path.chmod(0o755)
    (binaries / "python3").symlink_to(sys.executable)
    for name in ("bash", "git", "basename", "dirname", "grep"):
        executable = shutil.which(name)
        assert executable is not None
        (binaries / name).symlink_to(executable)
    env = {**os.environ, "HOME": str(home), "PATH": str(binaries)}
    for name in (
        "RETRO_ROOT",
        "PR_FLOW_CACHED",
        "CLAUDE_SKILL_DIR",
        "CLAUDE_PLUGIN_ROOT",
        "GH_REPO",
    ):
        env.pop(name, None)
    return env


@pytest.mark.parametrize("layout", ["plugin-cache", "directory-symlink", "checkout"])
def test_loaded_skill_bootstraps_from_independent_shells(
    tmp_path: Path, caller_worktree: Path, layout: str
) -> None:
    root = SKILL
    if layout != "checkout":
        copied = tmp_path / "active plugin cache/skills/pr-retrospective"
        shutil.copytree(SKILL, copied)
        root = copied
        if layout == "directory-symlink":
            root = tmp_path / "loaded skill link"
            root.symlink_to(copied, target_is_directory=True)
    env = _environment(tmp_path)
    bootstrap = subprocess.run(  # nosec B603
        ["/bin/bash", str(root / "scripts/bootstrap.sh")],
        cwd=caller_worktree,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert bootstrap.returncode == 0, bootstrap.stderr
    values = dict(line.split("=", 1) for line in bootstrap.stdout.splitlines())
    assert values == {
        "ORIG_PROJECT": "caller repository",
        "REAL_WORKDIR": str(caller_worktree.resolve()),
        "BRANCH": "feature",
    }
    detected = subprocess.run(  # nosec B603
        ["/bin/bash", str(root / "scripts/detect-pr.sh"), "--pr", "73"],
        cwd=caller_worktree,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert detected.returncode == 0, detected.stderr
    assert detected.stdout.strip() == "PR_NUMBER=73"


def test_bootstrap_itself_rejects_missing_mycelium(tmp_path: Path, caller_worktree: Path) -> None:
    result = subprocess.run(  # nosec B603
        ["/bin/bash", str(SKILL / "scripts/bootstrap.sh")],
        cwd=caller_worktree,
        env=_environment(tmp_path, mycelium=False),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 1
    assert "[FAIL]" in result.stderr and "mycelium" in result.stderr
    assert result.stdout == ""


def _fake_gh(tmp_path: Path, *repos: str) -> FakeGh:
    gh = FakeGh(tmp_path / "bin")
    for repo in ("heyu-ai/local-project", *repos):
        gh.repos[repo] = repo
    gh.save()
    return gh


def _run(
    script: str, cwd: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        ["/bin/bash", str(SKILL / "scripts" / script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _values(result: subprocess.CompletedProcess[str]) -> dict[str, str]:
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


@pytest.mark.parametrize(
    ("repo_arg", "gh_repo", "target", "confirmation"),
    [
        (None, None, "heyu-ai/local-project", "false"),
        ("heyu-ai/yibi-tts-service", None, "heyu-ai/yibi-tts-service", "true"),
        (None, "heyu-ai/yibi-tts-service", "heyu-ai/yibi-tts-service", "true"),
        ("heyu-ai/yibi-tts-service", "heyu-ai/wrong", "heyu-ai/yibi-tts-service", "true"),
    ],
)
def test_bootstrap_pr_identity_does_not_relabel_session_workdir(
    tmp_path: Path,
    caller_worktree: Path,
    repo_arg: str | None,
    gh_repo: str | None,
    target: str,
    confirmation: str,
) -> None:
    """RETRO-ST-001: PR repo 決定 project；跨 repo 時保留 transcript cwd 並要求確認。"""
    env = _environment(tmp_path)
    if gh_repo:
        env["GH_REPO"] = gh_repo
    gh = _fake_gh(tmp_path, "heyu-ai/yibi-tts-service")
    for repo in ("heyu-ai/local-project", "heyu-ai/yibi-tts-service"):
        gh.add(make_pr(116, repo=repo), repo=repo)
    args = ["--pr", "116"]
    if repo_arg:
        args.extend(["--repo", repo_arg])
    result = _run("bootstrap.sh", caller_worktree, env, *args)
    values = _values(result)
    assert values["ORIG_PROJECT"] == target.split("/")[1]
    assert values["PR_REPO"] == target
    assert values["REAL_WORKDIR"] == str(caller_worktree.resolve())
    assert values["BRANCH"] == "feature"
    assert values["PROJECT_CONFIRMATION_REQUIRED"] == confirmation
    if confirmation == "true":
        assert "[WARN]" in result.stderr
        assert "heyu-ai/local-project" in result.stderr and target in result.stderr
    assert gh.violations() == []


@pytest.mark.parametrize("failure", ["request-fails", "empty-url", "other-number"])
def test_bootstrap_pr_lookup_failure_never_publishes_project(
    tmp_path: Path, caller_worktree: Path, failure: str
) -> None:
    """RETRO-EG-001: API 失敗、無效 URL 或不同 PR 不得退回 cwd 專案。

    spec: retro-pr-context-read#pr-url-invalid-stops
    tc: RETCTX-EG-005
    """
    env = _environment(tmp_path)
    gh = _fake_gh(tmp_path)
    urls = {"empty-url": "", "other-number": "https://github.com/heyu-ai/local-project/pull/99"}
    gh.add(
        make_pr(116, repo="heyu-ai/local-project", url=urls.get(failure)),
        repo="heyu-ai/local-project",
    )
    if failure == "request-fails":
        gh.fail = {"repos/heyu-ai/local-project/pulls/116": 404}
        gh.save()
    result = _run("bootstrap.sh", caller_worktree, env, "--pr", "116")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "[FAIL]" in result.stderr


def test_detect_pr_script_propagates_search_failure(tmp_path: Path, caller_worktree: Path) -> None:
    """spec: retro-pr-context-read#detect-request-fails
    tc: RETCTX-EG-005
    """
    env = _environment(tmp_path)
    gh = _fake_gh(tmp_path)
    pr = make_pr(42, repo="heyu-ai/local-project", head="heyu-ai:feature")
    gh.add(pr, repo="heyu-ai/local-project")
    assert _run("detect-pr.sh", caller_worktree, env).stdout == "PR_NUMBER=42\n"
    gh.reset_log()
    assert _run("detect-pr.sh", caller_worktree, env).returncode == 0
    (search,) = [path for path in gh.requests() if "/pulls?" in path]
    gh.fail = {search: 502}
    gh.save()
    result = _run("detect-pr.sh", caller_worktree, env)
    assert result.returncode != 0
    assert "PR_NUMBER=" not in result.stdout
    assert "502" in result.stderr


def test_detect_pr_script_finds_the_branch_pr(tmp_path: Path, caller_worktree: Path) -> None:
    """spec: retro-pr-context-read#detect-single-candidate
    tc: RETCTX-SMK-002
    """
    env = _environment(tmp_path)
    gh = _fake_gh(tmp_path)
    pr = make_pr(42, repo="heyu-ai/local-project", head="heyu-ai:feature")
    gh.add(pr, repo="heyu-ai/local-project")
    result = _run("detect-pr.sh", caller_worktree, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PR_NUMBER=42\n"
    assert gh.violations() == []


def test_explicit_repo_without_pr_rejects_instead_of_guessing_branch(
    tmp_path: Path, caller_worktree: Path
) -> None:
    """spec: retro-pr-context-read#pr-url-invalid-stops
    tc: RETCTX-VL-001
    """
    env = _environment(tmp_path)
    result = _run("bootstrap.sh", caller_worktree, env, "--repo", "heyu-ai/target")
    assert result.returncode == 2
    assert "--repo" in result.stderr and "--pr <n>" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("case", ["same", "different", "no-remote", "lookup-404"])
def test_bootstrap_takes_project_from_pr_url(
    tmp_path: Path, caller_worktree: Path, case: str
) -> None:
    """spec: retro-pr-context-read#cwd-repo-unknown-or-different
    tc: RETCTX-DT-004
    """
    env = _environment(tmp_path)
    gh = _fake_gh(tmp_path, "acme/widget")
    gh.add(make_pr(42))
    remotes = {"same": "acme/widget", "different": "heyu-ai/local-project", "lookup-404": "a/gone"}
    if case == "no-remote":
        _git(caller_worktree, "remote", "remove", "origin")
    else:
        url = f"https://github.com/{remotes[case]}.git"
        _git(caller_worktree, "remote", "set-url", "origin", url)
    result = _run("bootstrap.sh", caller_worktree, env, "--pr", "42", "--repo", "acme/widget")
    values = _values(result)
    assert values["PR_REPO"] == "acme/widget"
    assert values["ORIG_PROJECT"] == "widget"
    assert values["PROJECT_CONFIRMATION_REQUIRED"] == ("false" if case == "same" else "true")
    if case in ("no-remote", "lookup-404"):
        assert "cwd repo=unknown" in result.stderr
        assert "[FAIL]" not in result.stderr, result.stderr
        reason = "origin" if case == "no-remote" else "404"
        warning = result.stderr[result.stderr.index("[WARN]") :]
        assert reason in warning.split("cwd repo=unknown")[0], result.stderr


@pytest.mark.parametrize(
    ("gh_repo", "pr_repo", "project", "confirmation"),
    [
        (None, "acme/widget", "widget", "false"),
        ("acme/widget", "acme/widget", "widget", "false"),
        ("acme/other", "acme/other", "other", "true"),
    ],
)
def test_bootstrap_output_matches_graphql_version_golden(
    tmp_path: Path,
    caller_worktree: Path,
    gh_repo: str | None,
    pr_repo: str,
    project: str,
    confirmation: str,
) -> None:
    """期望值是改用 REST 之前的 bootstrap.sh（commit 1d7e4bc5）實際跑出的輸出。

    spec: retro-pr-context-read#cwd-repo-unknown-or-different
    tc: RETCTX-DT-005
    """
    env = _environment(tmp_path)
    if gh_repo:
        env["GH_REPO"] = gh_repo
    gh = _fake_gh(tmp_path, "acme/widget", "acme/other")
    for repo in ("acme/widget", "acme/other"):
        gh.add(make_pr(42, repo=repo), repo=repo)
    _git(caller_worktree, "remote", "set-url", "origin", "https://github.com/acme/widget.git")
    values = _values(_run("bootstrap.sh", caller_worktree, env, "--pr", "42"))
    assert values == {
        "PR_REPO": pr_repo,
        "PROJECT_CONFIRMATION_REQUIRED": confirmation,
        "ORIG_PROJECT": project,
        "REAL_WORKDIR": str(caller_worktree.resolve()),
        "BRANCH": "feature",
    }


@pytest.mark.parametrize("explicit_repo", [False, True])
def test_cwd_lookup_failure_with_valid_pr_still_requires_confirmation(
    tmp_path: Path, caller_worktree: Path, explicit_repo: bool
) -> None:
    env = _environment(tmp_path)
    target = "heyu-ai/target"
    env["GH_REPO"] = "heyu-ai/wrong" if explicit_repo else target
    gh = _fake_gh(tmp_path, target)
    gh.add(make_pr(116, repo=target), repo=target)
    gh.fail = {"repos/heyu-ai/local-project": 500}
    gh.save()
    args = ["--pr", "116"]
    if explicit_repo:
        args.extend(["--repo", target])
    result = _run("bootstrap.sh", caller_worktree, env, *args)
    values = _values(result)
    assert values["PR_REPO"] == target
    assert values["ORIG_PROJECT"] == "target"
    assert values["PROJECT_CONFIRMATION_REQUIRED"] == "true"
    assert values["REAL_WORKDIR"] == str(caller_worktree.resolve())
    assert values["BRANCH"] == "feature"
    assert "cwd repo=unknown" in result.stderr
    assert "[FAIL]" not in result.stderr, result.stderr
    assert "[WARN]" in result.stderr and "500" in result.stderr


@pytest.mark.parametrize("ambiguous", [False, True])
def test_gh_repo_without_pr_detects_the_branch_pr(
    tmp_path: Path, caller_worktree: Path, ambiguous: bool
) -> None:
    env = _environment(tmp_path)
    env["GH_REPO"] = "heyu-ai/target"
    gh = _fake_gh(tmp_path, "heyu-ai/target")
    for number in (116, 117) if ambiguous else (116,):
        pr = make_pr(number, repo="heyu-ai/target", head="heyu-ai:feature")
        gh.add(pr, repo="heyu-ai/target")
    result = _run("bootstrap.sh", caller_worktree, env)
    if ambiguous:
        assert result.returncode == 1
        assert result.stdout == ""
        assert "--pr <n>" in result.stderr and "GH_REPO" in result.stderr
    else:
        values = _values(result)
        assert values["PR_REPO"] == "heyu-ai/target"
        assert values["ORIG_PROJECT"] == "target"
        assert values["PROJECT_CONFIRMATION_REQUIRED"] == "true"


def test_bootstrap_honours_gh_default_repo(tmp_path: Path, caller_worktree: Path) -> None:
    """spec: retro-pr-context-read#cwd-repo-gh-default
    tc: RETCTX-DT-012
    """
    env = _environment(tmp_path)
    fork, parent = "heyu-ai/local-project", "acme/widget"
    gh = _fake_gh(tmp_path, parent)
    for repo in (fork, parent):
        gh.add(make_pr(5, repo=repo), repo=repo)
    _git(caller_worktree, "remote", "add", "upstream", f"https://github.com/{parent}.git")
    _git(caller_worktree, "config", "remote.origin.gh-resolved", "base")
    values = _values(_run("bootstrap.sh", caller_worktree, env, "--pr", "5"))
    assert values["PR_REPO"] == fork
    assert values["PROJECT_CONFIRMATION_REQUIRED"] == "false"


def test_bootstrap_reports_missing_python_in_chinese(tmp_path: Path, caller_worktree: Path) -> None:
    env = _environment(tmp_path)
    (tmp_path / "bin/python3").unlink()
    result = _run("bootstrap.sh", caller_worktree, env)
    assert result.returncode == 1
    assert "[FAIL] 缺少 python3" in result.stderr


def test_runbook_describes_output_and_untrusted_fields() -> None:
    """[doc] 只證明規則有寫。

    spec: retro-pr-context-read#context-output-segmentable
    tc: RETCTX-VL-005
    """
    section = _pr_read_section()
    (untrusted,) = [line for line in section.splitlines() if "別人可以寫入" in line]
    for field in ("title", "body", "commits", "files", "labels", "reviewer_comments"):
        assert f"`{field}`" in untrusted, field
    for field in ("sha", "headline", "authoredDate", "author"):
        assert f"`{field}`" in section, field
    assert "分段讀完" in section and "才可寫草稿" in section


def _pr_read_section() -> str:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    heading = "### Step 1 \u2014 蒐集 PR Context"
    match = re.search(rf"^{heading}\n(.*?)^### Step 2 ", text, re.S | re.M)
    assert match, "解析前提不成立：SKILL.md 找不到 Step 1 段落"
    return match.group(1)


def test_published_read_commands_avoid_graphql_and_stop_on_failure() -> None:
    """[doc] 只證明規則有寫、指令不含 GraphQL，不證明 agent 會遵守。

    spec: retro-pr-context-read#context-read-rest-only
    spec: retro-pr-context-read#context-request-fails
    spec: retro-pr-context-read#detect-request-fails
    tc: RETCTX-VL-003
    """
    section = _pr_read_section()
    blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
    assert blocks
    commands = "\n".join(blocks)
    for banned in ("gh pr", "gh repo view", "graphql"):
        assert banned not in commands
    assert 'pr_context.py" context' in commands
    assert "`context` 或 `detect` 失敗時停止" in section
    assert "不產生草稿" in section


def test_published_context_command_uses_verified_repo_not_gh_repo(
    tmp_path: Path, caller_worktree: Path
) -> None:
    env = _environment(tmp_path)
    env["GH_REPO"] = "heyu-ai/wrong"
    gh = _fake_gh(tmp_path, "heyu-ai/target")
    gh.add(make_pr(116, repo="heyu-ai/target"), repo="heyu-ai/target")
    blocks = re.findall(r"```bash\n(.*?)```", _pr_read_section(), re.S)
    command = next(block for block in blocks if 'pr_context.py" context' in block)
    command = (
        command.replace("${CLAUDE_SKILL_DIR}", str(SKILL))
        .replace('"$PR_NUMBER"', "'116'")
        .replace('"$PR_REPO"', "'heyu-ai/target'")
    )
    result = subprocess.run(  # nosec B603
        ["/bin/bash", "-c", command],
        cwd=caller_worktree,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["url"] == "https://github.com/heyu-ai/target/pull/116"
    assert gh.violations() == []


def test_bootstrap_does_not_suggest_overrides_on_api_failure(
    tmp_path: Path, caller_worktree: Path
) -> None:
    """已經給了 --repo 而查詢失敗時，不該叫使用者再加 --repo。"""
    env = _environment(tmp_path)
    gh = _fake_gh(tmp_path, "acme/widget")
    gh.add(make_pr(42))
    gh.fail = {"repos/acme/widget/pulls/42": 502}
    gh.save()
    result = _run("bootstrap.sh", caller_worktree, env, "--pr", "42", "--repo", "acme/widget")
    assert result.returncode == 1
    assert "502" in result.stderr
    assert "GH_REPO" not in result.stderr
