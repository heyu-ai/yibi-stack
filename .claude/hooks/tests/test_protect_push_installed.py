"""出貨版 protect-push hook：推送目標分支的 PR 已結束時要擋下。

事故：
- heyu-ai/yibi-mvp#2330：PR 已 squash merge、遠端分支已刪，`git push origin local:remote` 把分支重建回來。
- heyu-ai/yibi-firmware#289：`push.default=upstream` 下，追蹤 origin/main 的分支裸 `git push` 直推 main。

全部用暫存 repo 與假的 `gh`，不碰真的 remote、PR 或使用者的 git 設定。

Probed.（以暫存 bare repo 用真的 git 確認各推送寫法實際改到哪個分支。）
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SKILL = _REPO / "plugins" / "harness" / "skills" / "protect-push"
HOOK = _SKILL / "protect-push.sh"

_FAKE_GH = """#!/usr/bin/env bash
common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
repo=$(basename "$(dirname "$common")")
branch=""
args="$*"
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--head" ]; then branch="$2"; fi
  if [ "$1" = "--repo" ] || [ "$1" = "-R" ]; then repo=$(basename "$2"); fi
  shift
done
echo "$repo $args" >>"$FAKE_GH_DIR/calls"
if [ "${FAKE_GH_FAIL:-0}" = 1 ]; then echo "gh: network unreachable" >&2; exit 1; fi
if [ "${FAKE_GH_GARBAGE:-0}" = 1 ]; then echo "not json"; exit 0; fi
file="$FAKE_GH_DIR/$repo/$(printf '%s' "$branch" | tr / _).json"
if [ -f "$file" ]; then cat "$file"; else echo "[]"; fi
"""


_FAKE_SSH = """#!/bin/sh
if [ "$1" = "-G" ]; then
  case "$2" in *gitlab*) echo "hostname gitlab.com" ;; *) echo "hostname github.com" ;; esac
  exit 0
fi
cmd=${2%% *}
path=${2#* ?}
path=${path%?}
exec "$cmd" "$FAKE_SSH_ROOT/$(basename "$path")"
"""


class World:
    """一組暫存 repo、假 `gh` 與乾淨的 git 環境。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.gh_dir = root / "gh"
        self.gh_dir.mkdir()
        binary = root / "bin"
        binary.mkdir()
        (binary / "gh").write_text(_FAKE_GH)
        (binary / "gh").chmod(0o755)
        (binary / "ssh").write_text(_FAKE_SSH)
        (binary / "ssh").chmod(0o755)
        home = root / "home"
        home.mkdir()
        skip = ("GIT_", "PROTECT_PUSH_", "GH_")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(skip)}
        self.env |= {
            "HOME": str(home),
            "PATH": f"{binary}:{os.environ['PATH']}",
            "FAKE_GH_DIR": str(self.gh_dir),
            "FAKE_SSH_ROOT": str(root),
            "GIT_SSH_COMMAND": str(binary / "ssh"),
            "GIT_SSH_VARIANT": "simple",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }

    def git(self, repo: Path, *args: str) -> str:
        assert repo.is_relative_to(self.root), repo
        ident = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), *ident, *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def repo(self, name: str, branch: str = "main") -> Path:
        """建立 bare origin 與 clone；clone 停在 `branch`。"""
        bare = self.root / f"{name}.git"
        clone = self.root / name
        for args in (
            ["init", "-q", "--bare", "-b", "main", str(bare)],
            ["clone", "-q", str(bare), str(clone)],
        ):
            subprocess.run(["git", *args], env=self.env, check=True, capture_output=True)  # nosec
        self.git(clone, "remote", "set-url", "origin", f"git@github.com:me/{name}.git")
        self.git(clone, "checkout", "-q", "-b", "main")
        self.git(clone, "commit", "-q", "--allow-empty", "-m", "init")
        self.git(clone, "push", "-q", "origin", "main:main")
        if branch != "main":
            self.git(clone, "checkout", "-q", "-b", branch)
        return clone

    def pr(self, repo: Path, branch: str, *states: str, owner: str | None = None) -> None:
        directory = self.gh_dir / repo.name
        directory.mkdir(exist_ok=True)
        prs = [{"number": 40 + i, "state": s} for i, s in enumerate(states)]
        if owner:
            for pr in prs:
                pr["headRepositoryOwner"] = {"login": owner}
        (directory / f"{branch.replace('/', '_')}.json").write_text(json.dumps(prs))

    def calls(self) -> list[tuple[str, str]]:
        """假 `gh` 收到的查詢：(在哪個 repo 查, 查哪個分支)。"""
        log = self.gh_dir / "calls"
        if not log.exists():
            return []
        result = []
        for line in log.read_text().splitlines():
            words = line.split()
            result.append((words[0], words[words.index("--head") + 1]))
        return result

    def hook(
        self,
        command: str,
        cwd: Path,
        *,
        hook: Path = HOOK,
        shell: str = "bash",
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)},
            ensure_ascii=False,
        )
        return subprocess.run(  # nosec B603
            [shell, str(hook)],
            input=payload,
            cwd=cwd,
            env=self.env | (env or {}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


def _upstream_main_worktree(world: World) -> tuple[Path, Path]:
    """firmware#289 的形狀：`git worktree add -b` 自動追蹤 origin/main。"""
    clone = world.repo("fw", "session-branch")
    world.git(clone, "config", "push.default", "upstream")
    worktree = world.root / "fw-wt"
    world.git(
        clone, "worktree", "add", "-q", "--track", "-b", "wt-fix", str(worktree), "origin/main"
    )
    world.git(worktree, "commit", "-q", "--allow-empty", "-m", "fix")
    return clone, worktree


# ── 事故重現 ─────────────────────────────────────────────────────────


def test_incident_mvp_2330_push_recreates_merged_branch(world: World) -> None:
    repo = world.repo("mvp", "story-lab-0174-finish")
    world.pr(repo, "story-lab-0174-apply", "MERGED")
    result = world.hook("git push origin story-lab-0174-finish:story-lab-0174-apply", repo)
    assert result.returncode == 2, result.stderr
    assert "story-lab-0174-apply" in result.stderr
    assert result.stdout == ""


def test_incident_fw_289_bare_push_lands_on_main(world: World) -> None:
    _, worktree = _upstream_main_worktree(world)
    bare = world.root / "fw.git"
    assert world.git(worktree, "remote", "get-url", "origin").endswith("/fw.git")
    before = world.git(bare, "rev-parse", "main")
    result = world.hook("git push", worktree)
    assert result.returncode == 2, result.stderr
    # 證明 fixture 重現了事故：沒被擋下的話，這個指令真的會改到 bare repo 的 main
    world.git(worktree, "push", "-q")
    assert world.git(bare, "rev-parse", "main") != before


def test_fw_289_variant_cd_into_worktree(world: World) -> None:
    clone, worktree = _upstream_main_worktree(world)
    result = world.hook(f"cd {worktree} && git push", clone)
    assert result.returncode == 2, result.stderr


def test_bare_push_checks_upstream_branch_not_local_name(world: World) -> None:
    """`push.default=upstream`：本機 wt-x 追蹤 origin/fix-x，裸 push 落在 fix-x。"""
    repo = world.repo("stack", "fix-x")
    world.git(repo, "commit", "-q", "--allow-empty", "-m", "a")
    world.git(repo, "push", "-q", "origin", "fix-x:fix-x")
    world.git(repo, "config", "push.default", "upstream")
    world.git(repo, "checkout", "-q", "-b", "wt-x", "--track", "origin/fix-x")
    world.pr(repo, "fix-x", "MERGED")
    result = world.hook("git push", repo)
    assert result.returncode == 2, result.stderr
    assert "fix-x" in result.stderr


# ── 應攔截的變體 ─────────────────────────────────────────────────────


def _two_repos(world: World) -> tuple[Path, Path]:
    """session 在 A、推送在 B。`fix` 在 A 已 merged、在 B 是 open；`done` 只在 B merged。"""
    a = world.repo("aaa", "session-branch")
    b = world.repo("bbb", "work")
    world.pr(a, "fix", "MERGED")
    world.pr(b, "fix", "OPEN")
    world.pr(b, "done", "MERGED")
    return a, b


@pytest.mark.parametrize(
    "command",
    [
        "git push origin done",
        "git push origin +done",
        "git push origin HEAD:refs/heads/done",
        "git push -u origin work:done",
        "git push origin work:done 2>&1 | tail -3",
        "git fetch origin && git push origin work:done",
        "git -C {b} push origin done",
        "git -c push.default=simple push origin done",
        "git push --force-with-lease origin done",
        "git push --tags origin done",
        "OUT=1 command git push origin done",
        "BR=done; git push origin work:$BR",
    ],
)
def test_blocks_finished_branch(world: World, command: str) -> None:
    b = world.repo("bbb", "work")
    world.pr(b, "done", "MERGED")
    result = world.hook(command.format(b=b), b)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "BLOCKED: 分支 'done' 的 PR 已結束" in result.stderr


def test_blocks_closed_pr(world: World) -> None:
    repo = world.repo("bbb", "done")
    world.pr(repo, "done", "CLOSED")
    assert world.hook("git push", repo).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "git -C {b} push origin done",
        'WT={b} && git -C "$WT" push origin done',
        "cd {b} && git push origin done",
        "(cd {b} && git push origin done)",
        "cd {b}\ngit push origin done",
    ],
)
def test_queries_the_repo_being_pushed(world: World, command: str) -> None:
    """yibi-stack#577／#677 的另一面：跨 repo push 要查目標 repo，不是 session 的。

    session repo 停在非 main 分支，讓既有的分支檢查不介入。
    """
    a, b = _two_repos(world)
    result = world.hook(command.format(b=b), a)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert world.calls() == [("bbb", "done")]
    assert result.stdout == ""


def test_linked_worktree_and_subdirectory(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    world.git(repo, "worktree", "add", "-q", "-b", "done", str(world.root / "linked"))
    (world.root / "linked" / "sub").mkdir()
    assert world.hook("git push", world.root / "linked" / "sub").returncode == 2
    assert world.calls() == [("bbb", "done")]


def test_session_outside_any_repo(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    outside = world.root / "outside"
    outside.mkdir()
    assert world.hook(f"git -C {repo} push origin done", outside).returncode == 2


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
@pytest.mark.parametrize("shell", ["bash", "/bin/bash"])
def test_locales_and_system_bash(world: World, shell: str, locale: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    env = {"LC_ALL": locale}
    result = world.hook("echo 推送 && git push origin done", repo, shell=shell, env=env)
    assert result.returncode == 2, result.stderr
    assert "PR 已結束" in result.stderr


def test_other_fork_owner_is_ignored(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.git(repo, "remote", "set-url", "origin", "git@github.com:me/bbb.git")
    world.pr(repo, "patch-1", "MERGED", owner="someone-else")
    assert world.hook("git push origin work:patch-1", repo).returncode == 0
    world.pr(repo, "patch-1", "MERGED", owner="Me")
    assert world.hook("git push origin work:patch-1", repo).returncode == 2


# ── 不得被擋 ─────────────────────────────────────────────────────────

# (指令, 應查詢的分支；None 代表完全不該呼叫 gh)。`done` 一律是 MERGED。
_ALLOWED = [
    ("git push origin open-br", "open-br"),
    ("git push -u origin brand-new", "brand-new"),
    ("git push origin reused", "reused"),
    ("git push", "work"),
    ("git push origin HEAD", "work"),
    # yibi-stack#582：本機分支名與 PR head 不同，以遠端名判定
    ("git push origin done:open-br", "open-br"),
    ("git push origin open-br > /dev/null 2>&1", "open-br"),
    ("git push --dry-run origin done", None),
    ("git push -n origin done", None),
    ("git push origin :done", None),
    ("git push origin --delete done", None),
    ("git push --tags", None),
    ("git push origin v1.0", None),
    ("git push origin tag v1.0", None),
    ("git push origin work:dev", None),
    ("git stash push -m done", None),
    ("git status && git log --oneline", None),
    ("git commit -m 'git push origin done'", None),
    ('git commit -m "first\ngit push origin done"', None),
    ('echo "git push origin done"', None),
    ("# git push origin done", None),
    ("cat > notes.md <<'EOF'\ngit push origin done\nEOF", None),
    ("rg 'git push' docs", None),
    ("PROTECT_PUSH_SKIP_PR_STATE=1 git push origin done", None),
    ("export PROTECT_PUSH_SKIP_PR_STATE=1; git push origin done", None),
]


@pytest.mark.parametrize(("command", "queried"), _ALLOWED)
def test_allowed(world: World, command: str, queried: str | None) -> None:
    repo = world.repo("bbb", "work")
    world.git(repo, "tag", "v1.0")
    world.pr(repo, "done", "MERGED")
    world.pr(repo, "open-br", "OPEN")
    world.pr(repo, "reused", "MERGED", "OPEN")
    for name in ("v1.0", "dev", "tag"):
        world.pr(repo, name, "MERGED")
    result = world.hook(command, repo)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert world.calls() == ([("bbb", queried)] if queried else [])


@pytest.mark.parametrize(
    "command",
    [
        "git -C {b} push origin fix",
        "cd {b} && git push origin fix:fix",
        # yibi-stack#677：subshell cd
        "(cd {b} && git push origin fix:fix)",
        "(cd {b}) ; git -C {b} push origin work:fix",
    ],
)
def test_no_false_block_from_session_repo(world: World, command: str) -> None:
    """session repo 的同名分支已 merged，不能拿來判定別的 repo。"""
    a, b = _two_repos(world)
    result = world.hook(command.format(b=b), a)
    assert result.returncode == 0, result.stderr
    assert {repo for repo, _ in world.calls()} == {"bbb"}


def test_subshell_cd_does_not_leak(world: World) -> None:
    a, b = _two_repos(world)
    result = world.hook(f"(cd {b} && git status); git push origin fix", a)
    assert result.returncode == 2
    assert world.calls() == [("aaa", "fix")]


@pytest.mark.parametrize(
    "variable", ["PROTECT_PUSH_SKIP_PR_STATE", "PROTECT_PUSH_LONG_LIVED_BRANCHES"]
)
def test_environment_opt_out(world: World, variable: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "release", "MERGED")
    assert world.hook("git push origin release", repo).returncode == 2
    value = "1" if variable == "PROTECT_PUSH_SKIP_PR_STATE" else "release"
    assert world.hook("git push origin release", repo, env={variable: value}).returncode == 0


def test_gh_repo_env_does_not_redirect_query(world: World) -> None:
    repo = world.repo("bbb", "work")
    gh = world.root / "bin" / "gh"
    gh.write_text(
        '#!/bin/sh\n[ -z "$GH_REPO" ] || exit 9\necho \'[{"number":1,"state":"MERGED"}]\'\n'
    )
    result = world.hook("git push origin done", repo, env={"GH_REPO": "other/repo"})
    assert result.returncode == 2, result.stdout


# ── 檢查做不了：放行，但要讓模型知道 ─────────────────────────────────


@pytest.mark.parametrize(
    ("command", "env"),
    [
        ("git push origin done", {"FAKE_GH_FAIL": "1"}),
        ("git push origin done", {"FAKE_GH_GARBAGE": "1"}),
        ("git push origin $UNSET_BRANCH", {}),
        ("cd $(mktemp -d) && git push origin done", {}),
        ("git push origin 'done", {}),
    ],
)
def test_fail_open_with_notice(world: World, command: str, env: dict[str, str]) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook(command, repo, env=env)
    assert result.returncode == 0, result.stderr
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "PR 狀態檢查沒有完成" in context


# ── 分支檢查不得比改動前寬鬆 ─────────────────────────────────────────
#
# 新增的 PR 狀態檢查只能多擋。session 停在追蹤 origin/main 的 worktree 時，原有檢查看 session
# 目錄就會擋；指令寫法再怎麼繞，都不能讓它改看別的目錄或放行。

_MOVES_MAIN = [
    "false && cd {b}; git push",
    "true || cd {b}; git push",
    "if false; then cd {b}; fi; git push",
    "cd {b} && git push origin work:x1 && bash -c 'git -C {wt} push'",
    "cd {b} && git push origin work:x2 && bash -lc 'git -C {wt} push'",
    "git push origin wt-fix:x3 && G=git && $G push",
    "git push origin wt-fix:x4 && echo $(echo $(git push))",
    "git push origin wt-fix:x5 && cat <<EOF\n$(git push)\nEOF",
    "git push origin --push-opt a:b",
    "git push origin wt-fix:heads/main",
    "git push origin HEAD:{{main,x}}",
    "git push origin {{wt-fix:fix,wt-fix:main}}",
    "git push origin HEAD:m{{a,}}in",
    "D=main; git push origin wt-fix:heads/$D",
]


@pytest.mark.parametrize("command", _MOVES_MAIN)
def test_branch_check_cannot_be_bypassed(world: World, command: str) -> None:
    """每個指令先在暫存 bare repo 實際執行，證明它真的會改到 main。"""
    _, worktree = _upstream_main_worktree(world)
    bare = world.root / "fw.git"
    world.git(bare, "config", "receive.advertisePushOptions", "true")
    other = world.repo("bbb", "work")
    command = command.format(b=other, wt=worktree)
    result = world.hook(command, worktree)
    before = world.git(bare, "rev-parse", "main")
    subprocess.run(["bash", "-c", command], cwd=worktree, env=world.env, capture_output=True)  # nosec
    assert world.git(bare, "rev-parse", "main") != before, "fixture 沒有重現：main 沒被改到"
    assert result.returncode == 2, (result.stdout, result.stderr)


@pytest.mark.parametrize(
    "command",
    [
        # 以下改動前就會擋（原有檢查不看 refspec），本次刻意維持
        "git push origin wt-fix:fix/x",
        "git push -u origin wt-fix:wt-fix",
        "cd {wt} && git push origin HEAD:fix/x",
        "bash scripts/preflight.sh 1 && git push origin wt-fix:fix/x",
        "git push origin wt-fix",
        "git push origin wt-fix:main",
    ],
)
def test_upstream_main_branch_stays_blocked(world: World, command: str) -> None:
    _, worktree = _upstream_main_worktree(world)
    assert world.hook(command.format(wt=worktree), worktree).returncode == 2


def test_block_message_remedy_works(world: World) -> None:
    """攔截訊息給的兩步指令照做之後要能推。"""
    _, worktree = _upstream_main_worktree(world)
    blocked = world.hook("git push", worktree)
    assert "git branch --unset-upstream wt-fix" in blocked.stderr
    world.git(worktree, "branch", "--unset-upstream", "wt-fix")
    result = world.hook("git push -u origin wt-fix:wt-fix", worktree)
    assert result.returncode == 0, result.stderr


@pytest.mark.xfail(strict=True, reason="yibi-stack#677：原有分支檢查看 session 目錄，本次未改")
def test_issue_677_session_on_main(world: World) -> None:
    a = world.repo("aaa")
    b = world.repo("bbb", "work")
    assert world.hook(f"(cd {b} && git push origin work:work)", a).returncode == 0


# ── PR 狀態檢查：目錄或參數不確定時，不猜 ────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "false && cd {b}; git push origin fix",
        "true || cd {b}; git push origin fix",
        "cd {b} || true; git push origin fix",
        "if false; then cd {b}; fi; git push origin fix",
        "for x in; do cd {b}; done; git push origin fix",
        "f() {{ cd {b}; }}; git push origin fix",
        "eval cd {b}; git push origin fix",
        "true && cd {b} || git push origin fix",
        "true && cd {b} && true; git push origin fix",
    ],
)
def test_uncertain_cd_is_not_guessed(world: World, command: str) -> None:
    """`fix` 在 session repo 是 merged、在 {b} 是 open：目錄不確定時兩邊都不查。"""
    a, b = _two_repos(world)
    result = world.hook(command.format(b=b), a)
    assert result.returncode == 0, result.stderr
    assert world.calls() == []
    assert "PR 狀態檢查沒有完成" in json.loads(result.stdout)["systemMessage"]


@pytest.mark.parametrize(
    "command",
    [
        "git fetch && cd {b} && git push origin done",
        "cd {b} && git status && git push origin done",
        "true && (cd {b}; git push origin done)",
        "cd {b}; if true; then git push origin done; fi",
    ],
)
def test_certain_cd_is_followed(world: World, command: str) -> None:
    a, b = _two_repos(world)
    result = world.hook(command.format(b=b), a)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert world.calls() == [("bbb", "done")]


@pytest.mark.parametrize(
    ("command", "blocked", "queried"),
    [
        ("git push --recurse-submodules check origin work:done", True, ["done"]),
        ("git push --recurse-submodules=check origin work:done", True, ["done"]),
        ("git push --no-verify --force-with-lease origin done", True, ["done"]),
        ("git push -- origin done", True, ["done"]),
        ("git push --dry origin done", False, []),
        ("git push origin --push-opt done", False, []),
    ],
)
def test_long_options(world: World, command: str, blocked: bool, queried: list[str]) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook(command, repo)
    assert result.returncode == (2 if blocked else 0), (result.stdout, result.stderr)
    assert [branch for _, branch in world.calls()] == queried


@pytest.mark.parametrize("message", ["don't repeat", "1) first step", "fix (partial"])
def test_commit_heredoc_then_push(world: World, message: str) -> None:
    """Claude 預設的 commit 後接 push 寫法：heredoc 內的引號與括號不能讓檢查失效。"""
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    command = (
        f"git commit --allow-empty -m \"$(cat <<'EOF'\n{message}\nEOF\n)\""
        " && git push origin work:done"
    )
    result = world.hook(command, repo)
    assert result.returncode == 2, (result.stdout, result.stderr)


def test_heads_prefix_does_not_dodge_pr_check(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    assert world.hook("git push origin work:heads/done", repo).returncode == 2


# ── 目前分支：同一指令內切換時追蹤新名稱 ─────────────────────────────


def _on_branches(world: World, current: str) -> Path:
    """`done` 的 PR 已合併、`feat` 沒有 PR；停在 `current`。"""
    repo = world.repo("bbb", "done")
    world.pr(repo, "done", "MERGED")
    world.git(repo, "branch", "feat")
    world.git(repo, "branch", "work")
    world.git(repo, "checkout", "-q", current)
    (repo / "f.txt").write_text("1\n")
    return repo


@pytest.mark.parametrize(
    "command",
    [
        "git checkout -b fix2 && git push -u origin HEAD",
        "git switch -c fix2 origin/main && git push -u origin HEAD",
        "git fetch origin && git checkout -b fix2 origin/main && git push",
        "git checkout feat && git push",
        "git branch -m fix2 && git push -u origin HEAD",
    ],
)
def test_leaving_merged_branch_in_same_command(world: World, command: str) -> None:
    """攔截訊息教的補救流程（開新分支再推）不能被擋。"""
    result = world.hook(command, _on_branches(world, "done"))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "command",
    [
        "git checkout done && git push",
        "git switch done && git push origin HEAD",
        "git checkout -q done && git add -A && git push -u origin @",
    ],
)
def test_switching_to_merged_branch_in_same_command(world: World, command: str) -> None:
    result = world.hook(command, _on_branches(world, "work"))
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "分支 'done'" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "git checkout -- . && git push",
        "git add -A && git commit -qm x && git push",
        "git -C {other} checkout -b x && git push",
    ],
)
def test_commands_that_keep_the_branch(world: World, command: str) -> None:
    repo = _on_branches(world, "done")
    other = world.repo("ccc", "work")
    assert world.hook(command.format(other=other), repo).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "git checkout -b fix2; git push",
        "git checkout -b fix2 || true && git push",
        "git checkout - && git push",
        "git co feat && git push",
        "gh pr checkout 5 && git push",
        "if true; then git checkout feat; fi && git push",
    ],
)
def test_unknown_branch_is_not_guessed(world: World, command: str) -> None:
    result = world.hook(command, _on_branches(world, "done"))
    assert result.returncode == 0, result.stderr
    assert world.calls() == []
    assert "additionalContext" in json.loads(result.stdout)["hookSpecificOutput"]


# ── 帶選項的 wrapper ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "env -u GITHUB_TOKEN git push origin done",
        "env -u GITHUB_TOKEN -u GH_TOKEN FOO=1 git push -u origin HEAD:done",
        "env -i PATH=$PATH git push origin done",
        "env -C . git push origin done",
        "nice -n 10 git push origin done",
        "timeout -s KILL 10 git push origin done",
        "timeout --signal=KILL -k 5 10s git push origin done",
        "exec git push origin done",
        "noglob git push origin done",
        "sudo -u me git push origin done",
        "stdbuf -o L git push origin done",
        "time -p git push origin done",
    ],
)
def test_wrappers(world: World, command: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook(command, repo)
    assert result.returncode == 2, (result.stdout, result.stderr)


@pytest.mark.parametrize(
    "command",
    [
        "caffeinate -i git push origin done",
        "xargs git push origin done",
        "bash -c 'git push origin done'",
        "eval 'git push origin done'",
        "env -S 'git push origin done'",
    ],
)
def test_unrecognised_wrapper_is_reported(world: World, command: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook(command, repo)
    assert result.returncode == 0, result.stderr
    assert "additionalContext" in json.loads(result.stdout)["hookSpecificOutput"]


# ── gh 要查推送目的地的 repo ─────────────────────────────────────────


def _remote(world: World, repo: Path, name: str, url: str) -> None:
    world.git(repo, "remote", "add", name, url)


def test_other_remote_is_not_judged_by_origin(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    _remote(world, repo, "mirror", "git@github.com:me/other.git")
    for command in (
        "git push mirror done",
        "git push git@github.com:zzz/other.git done",
    ):
        result = world.hook(command, repo)
        assert result.returncode == 0, (command, result.stderr)
    assert {r for r, _ in world.calls()} == {"other"}


@pytest.mark.parametrize(
    "url", ["{root}/backup.git", "git@gitlab.com:me/bbb.git", "git@my-gitlab:me/bbb.git"]
)
def test_destination_gh_cannot_query_is_reported(world: World, url: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    _remote(world, repo, "backup", url.format(root=world.root))
    result = world.hook("git push backup done", repo)
    assert result.returncode == 0, result.stderr
    assert world.calls() == []
    assert "additionalContext" in json.loads(result.stdout)["hookSpecificOutput"]


@pytest.mark.parametrize("url", ["git@github.com-work:me/bbb.git", "ssh://git@gh/me/bbb.git"])
def test_ssh_alias_keeps_owner_filter(world: World, url: str) -> None:
    repo = world.repo("bbb", "work")
    world.git(repo, "remote", "set-url", "origin", url)
    world.pr(repo, "patch-1", "CLOSED", owner="stranger")
    assert world.hook("git push origin work:patch-1", repo).returncode == 0
    world.pr(repo, "patch-1", "MERGED", owner="me")
    assert world.hook("git push origin work:patch-1", repo).returncode == 2


def test_fork_workflow_checks_upstream_repo(world: World) -> None:
    """PR 開在 upstream、head 在自己的 fork。"""
    repo = world.repo("bbb", "work")
    _remote(world, repo, "upstream", "git@github.com:base/proj.git")
    world.pr(world.root / "proj", "done", "MERGED", owner="me")
    result = world.hook("git push origin work:done", repo)
    assert result.returncode == 2, (result.stdout, result.stderr)


# ── 去重、-c 覆寫、upstream 對應 ─────────────────────────────────────


def test_same_branch_on_two_destinations_is_checked_twice(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    _remote(world, repo, "mirror", "git@github.com:me/other.git")
    result = world.hook("git push mirror done && git push origin done", repo)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert [r for r, _ in world.calls()] == ["other", "bbb"]


def _tracking_fix_x(world: World) -> Path:
    """`wt-x` 追蹤 origin/fix-x，`fix-x` 的 PR 已合併；push.default 未設定。"""
    repo = world.repo("stack", "fix-x")
    world.git(repo, "commit", "-q", "--allow-empty", "-m", "a")
    world.git(repo, "push", "-q", "origin", "fix-x:fix-x")
    world.git(repo, "checkout", "-q", "-b", "wt-x", "--track", "origin/fix-x")
    world.git(repo, "commit", "-q", "--allow-empty", "-m", "b")
    world.pr(repo, "fix-x", "MERGED")
    return repo


@pytest.mark.parametrize(
    "command",
    [
        "git -c push.default=upstream push",
        "git -c push.default=upstream push origin wt-x",
        "git -c push.default=upstream -c branch.wt-x.merge=refs/heads/fix-x push origin wt-x",
        "P=upstream; git -c push.default=$P push",
    ],
)
def test_dash_c_overrides_are_applied(world: World, command: str) -> None:
    result = world.hook(command, _tracking_fix_x(world))
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "分支 'fix-x'" in result.stderr


def test_dash_c_remote_url_changes_the_repo_queried(world: World) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook("git -c remote.x.url=git@github.com:me/other.git push x done", repo)
    assert result.returncode == 0, result.stderr
    assert [r for r, _ in world.calls()] == ["other"]
    result = world.hook("git -c remote.x.url=git@github.com:me/bbb.git push x done", repo)
    assert result.returncode == 2, (result.stdout, result.stderr)


def test_every_push_url_is_checked(world: World) -> None:
    """一個 remote 有多個 url 時 git 會逐一推送。"""
    repo = world.repo("bbb", "work")
    world.pr(world.root / "other", "done", "MERGED")
    for url in ("git@github.com:me/bbb.git", "git@github.com:me/other.git"):
        world.git(repo, "config", "--add", "remote.multi.url", url)
    result = world.hook("git push multi done", repo)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert [r for r, _ in world.calls()] == ["bbb", "other"]


@pytest.mark.parametrize(
    "command",
    [
        "git --config-env=push.default=PD push origin done",
        "git --config-env remote.origin.url=URL push origin done",
        "git -c push.default=$UNSET push origin done",
        "git -c $UNSET push origin done",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=push.default git push origin done",
        "GIT_DIR=/tmp/x git push origin done",
    ],
)
def test_overrides_we_cannot_model_are_reported(world: World, command: str) -> None:
    repo = world.repo("bbb", "work")
    world.pr(repo, "done", "MERGED")
    result = world.hook(command, repo)
    assert result.returncode == 0, result.stderr
    assert world.calls() == []
    assert "additionalContext" in json.loads(result.stdout)["hookSpecificOutput"]


@pytest.mark.parametrize(
    "command",
    ["git push other wt-x", "git push git@github.com:me/stack.git wt-x"],
)
def test_upstream_mapping_ignores_remote_name(world: World, command: str) -> None:
    """git 對無 :dst 的 refspec 一律對應到 upstream，不看推的是哪個 remote。"""
    repo = _tracking_fix_x(world)
    world.git(repo, "config", "push.default", "upstream")
    _remote(world, repo, "other", "git@github.com:me/stack.git")
    result = world.hook(command, repo)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "分支 'fix-x'" in result.stderr
    before = world.git(world.root / "stack.git", "rev-parse", "fix-x")
    subprocess.run(["bash", "-c", command], cwd=repo, env=world.env, check=True)  # nosec
    assert world.git(world.root / "stack.git", "rev-parse", "fix-x") != before


# ── 安裝後的配置 ─────────────────────────────────────────────────────


def test_installed_layout(world: World) -> None:
    """在暫存 repo 跑安裝器（HOME 也是暫存的），安裝出來的 hook 要擋得住事故。"""
    repo = world.repo("target", "work")
    world.pr(repo, "done", "MERGED")
    install = subprocess.run(  # nosec B603 B607
        ["bash", str(_SKILL / "scripts" / "install-hook.sh"), str(repo)],
        env=world.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    installed = repo / ".claude" / "hooks" / "protect-push.sh"
    assert (installed.parent / "push_pr_state.py").is_file()
    assert world.hook("git push origin done", repo, hook=installed).returncode == 2

    (installed.parent / "push_pr_state.py").unlink()
    result = world.hook("git push origin done", repo, hook=installed)
    assert result.returncode == 0
    notice = json.loads(result.stdout)
    assert "missing" in notice["systemMessage"]
    assert "missing" in notice["hookSpecificOutput"]["additionalContext"]
