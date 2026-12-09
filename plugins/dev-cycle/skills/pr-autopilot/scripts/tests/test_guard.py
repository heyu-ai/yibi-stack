"""指令分類與 GuardedShell：runner 的 subprocess 不經過 PreToolUse hook，守衛要自己做。"""

from __future__ import annotations

import pytest
from pr_autopilot.guard import (
    ApprovalRequired,
    ForbiddenCommand,
    GuardedShell,
    classify_command,
)
from pr_autopilot.ports import ShellResult


@pytest.mark.parametrize(
    ("command", "kinds"),
    [
        ("terraform apply", {"terraform_apply"}),
        ("terraform apply -target=module.x -auto-approve", {"terraform_apply"}),
        ("terraform destroy", {"terraform_apply"}),
        ("tofu apply", {"terraform_apply"}),
        ("uv run terraform apply", {"terraform_apply"}),
        ("env TF_LOG=debug terraform apply", {"terraform_apply"}),
        ("timeout 60 terraform apply", {"terraform_apply"}),
        ("bash -c 'cd infra && terraform apply'", {"terraform_apply"}),
        ("terraform plan", set()),
        ("terraform fmt -check", set()),
        ("alembic upgrade head", {"db_migration"}),
        ("alembic downgrade -1", {"db_migration"}),
        ("prisma migrate deploy", {"db_migration"}),
        ("flyway migrate", {"db_migration"}),
        ("python manage.py migrate", {"db_migration"}),
        ("alembic check", set()),
        ("prisma migrate diff", set()),
        ("flyway info", set()),
        ("gh pr merge 5 --squash --delete-branch", {"merge"}),
        ("gh pr merge 5", {"merge"}),
        ("gh pr view 5", set()),
        ("git branch -D feat/x", {"destructive_cleanup"}),
        ("git worktree remove .claude/worktrees/x", {"destructive_cleanup"}),
        ("git clean -fd", {"destructive_cleanup"}),
        ("git clean -nd", set()),
        ("rm -rf build", {"destructive_cleanup"}),
        ("bash commands/scripts/clean_wt.sh --apply --only feat/x", {"destructive_cleanup"}),
        ("bash commands/scripts/clean_wt.sh", set()),
        ("git push origin --delete feat/x", {"destructive_cleanup"}),
        ("git push origin :feat/x", {"destructive_cleanup"}),
        ("git status", set()),
        ("git push origin feat/x:feat/x", set()),
    ],
)
def test_classify_command(command: str, kinds: set[str]) -> None:
    assert set(classify_command(command)) == kinds


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin feat/x",
        "git push -f origin feat/x",
        "git push --force-with-lease origin feat/x",
        "git push origin main",
        "git push origin HEAD:main",
        "git push origin feat/x:main",
        "git reset --hard origin/main",
    ],
)
def test_forbidden_commands_are_never_approvable(command: str) -> None:
    assert classify_command(command) == frozenset({"forbidden"})


def test_classify_accepts_argv_lists() -> None:
    assert set(classify_command(["terraform", "apply"])) == {"terraform_apply"}


def test_unparseable_command_is_treated_as_forbidden() -> None:
    assert classify_command("echo 'unterminated") == frozenset({"forbidden"})


class Recorder:
    def __init__(self) -> None:
        self.ran: list[list[str]] = []

    def __call__(self, argv: list[str], **_: object) -> ShellResult:
        self.ran.append(argv)
        return ShellResult(returncode=0, stdout="ok", stderr="")


def test_guarded_shell_runs_safe_commands() -> None:
    rec = Recorder()
    shell = GuardedShell(run=rec, is_approved=lambda kind: False)
    assert shell.run(["git", "status"]).stdout == "ok"
    assert rec.ran == [["git", "status"]]


def test_guarded_shell_blocks_unapproved_kinds_before_running() -> None:
    rec = Recorder()
    shell = GuardedShell(run=rec, is_approved=lambda kind: False)
    with pytest.raises(ApprovalRequired) as ei:
        shell.run(["terraform", "apply"])
    assert ei.value.kinds == frozenset({"terraform_apply"})
    assert rec.ran == []


def test_guarded_shell_allows_approved_kind_only() -> None:
    rec = Recorder()
    shell = GuardedShell(run=rec, is_approved=lambda kind: kind == "db_migration")
    shell.run(["alembic", "upgrade", "head"])
    assert rec.ran == [["alembic", "upgrade", "head"]]
    with pytest.raises(ApprovalRequired):
        shell.run(["terraform", "apply"])


def test_guarded_shell_requires_every_kind_in_a_compound_command() -> None:
    rec = Recorder()
    shell = GuardedShell(run=rec, is_approved=lambda kind: kind == "db_migration")
    with pytest.raises(ApprovalRequired) as ei:
        shell.run(["bash", "-c", "alembic upgrade head && terraform apply"])
    assert ei.value.kinds == frozenset({"terraform_apply"})
    assert rec.ran == []


def test_guarded_shell_refuses_forbidden_even_if_everything_is_approved() -> None:
    rec = Recorder()
    shell = GuardedShell(run=rec, is_approved=lambda kind: True)
    with pytest.raises(ForbiddenCommand):
        shell.run(["git", "push", "--force", "origin", "feat/x"])
    assert rec.ran == []
