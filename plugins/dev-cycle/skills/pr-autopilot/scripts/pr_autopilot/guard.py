"""指令分類與 GuardedShell。

runner 啟動的 subprocess **不會經過 Claude Code 的 PreToolUse hook**（hook 只看 agent 自己的
Bash 指令字串）。因此 protect-push、rule 15 的不可逆操作清單等守衛，必須在這裡自己實作。

``classify_command`` 回傳需要的核准 kind：

- ``terraform_apply``／``db_migration``／``merge``／``destructive_cleanup``：有人類核准才可執行。
- ``forbidden``：永遠不可執行（強制推送、推到 base 分支、``reset --hard``、無法解析的指令）。

分類是「寧可多擋」：認得的危險形態擋下，認不得的指令照原樣放行（它們不在不可逆清單內）。
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence

from .ports import ShellResult

FORBIDDEN = "forbidden"
_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "|&"})
_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
_WRAPPERS_WITH_FLAGS = frozenset({"sudo", "nohup", "time", "command", "exec", "xargs", "nice"})
_UV_VALUE_FLAGS = frozenset({"--directory", "--with", "--python", "-p", "--project", "--package"})
_TERRAFORM = frozenset({"terraform", "tofu", "terragrunt"})
_MIGRATE_ARGS = {
    "alembic": {"upgrade", "downgrade"},
    "flyway": {"migrate", "clean", "repair"},
    "knex": {"migrate:latest", "migrate:rollback"},
}


def classify_command(
    command: str | Sequence[str], *, protected: Sequence[str] = ("main", "master")
) -> frozenset[str]:
    try:
        segments = _segments(command)
    except ValueError:
        return frozenset({FORBIDDEN})
    kinds: set[str] = set()
    for argv in segments:
        found = _classify_argv(argv, protected, depth=0)
        if FORBIDDEN in found:
            return frozenset({FORBIDDEN})
        kinds |= found
    return frozenset(kinds)


def _segments(command: str | Sequence[str]) -> list[list[str]]:
    if isinstance(command, str):
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    else:
        return [list(command)]
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _OPERATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _classify_argv(argv: list[str], protected: Sequence[str], *, depth: int) -> frozenset[str]:
    argv = _strip_wrappers(argv)
    if not argv:
        return frozenset()
    prog = argv[0].rsplit("/", 1)[-1]
    rest = argv[1:]

    if prog in _SHELLS:
        if "-c" in rest and rest.index("-c") + 1 < len(rest) and depth < 5:
            inner = rest[rest.index("-c") + 1]
            try:
                inner_segments = _segments(inner)
            except ValueError:
                return frozenset({FORBIDDEN})
            kinds: set[str] = set()
            for seg in inner_segments:
                found = _classify_argv(seg, protected, depth=depth + 1)
                if FORBIDDEN in found:
                    return frozenset({FORBIDDEN})
                kinds |= found
            return frozenset(kinds)
        if rest and rest[0].endswith("clean_wt.sh") and "--apply" in rest:
            return frozenset({"destructive_cleanup"})
        return frozenset()
    if prog in _TERRAFORM:
        return (
            frozenset({"terraform_apply"}) if _first_arg(rest) in {"apply", "destroy"} else _none()
        )
    if prog in _MIGRATE_ARGS:
        return frozenset({"db_migration"}) if _first_arg(rest) in _MIGRATE_ARGS[prog] else _none()
    if prog == "prisma":
        migrate = _first_arg(rest) == "migrate" and any(
            a in {"deploy", "reset", "dev"} for a in rest[1:]
        )
        push = _first_arg(rest) == "db" and "push" in rest
        return frozenset({"db_migration"}) if migrate or push else _none()
    if prog.startswith("python") and rest[:2] and rest[0].endswith("manage.py"):
        return frozenset({"db_migration"}) if "migrate" in rest[1:2] else _none()
    if prog in {"rails", "rake"} and any(a in {"db:migrate", "db:rollback"} for a in rest):
        return frozenset({"db_migration"})
    if prog == "gh":
        return frozenset({"merge"}) if rest[:2] == ["pr", "merge"] else _none()
    if prog == "rm":
        return frozenset({"destructive_cleanup"})
    if prog == "find" and ("-delete" in rest or "-exec" in rest and "rm" in rest):
        return frozenset({"destructive_cleanup"})
    if prog == "git":
        return _classify_git(rest, protected)
    return _none()


def _none() -> frozenset[str]:
    return frozenset()


def _first_arg(args: Sequence[str]) -> str:
    return next((a for a in args if not a.startswith("-")), "")


def _strip_wrappers(argv: list[str]) -> list[str]:
    """剝掉 env／sudo／timeout／uv run 等包裝，找出真正要執行的指令。"""
    argv = list(argv)
    while argv:
        head = argv[0].rsplit("/", 1)[-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[0]):
            argv = argv[1:]
        elif head == "env":
            argv = argv[1:]
            while argv and (argv[0].startswith("-") or "=" in argv[0]):
                argv = argv[1:]
        elif head == "timeout":
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[1:]
            argv = argv[1:] if argv and re.fullmatch(r"[0-9.]+[smhd]?", argv[0]) else argv
        elif head in _WRAPPERS_WITH_FLAGS:
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[1:]
        elif head == "uv" and argv[1:2] == ["run"]:
            argv = argv[2:]
            while argv and argv[0].startswith("-"):
                argv = argv[2:] if argv[0] in _UV_VALUE_FLAGS else argv[1:]
        else:
            break
    return argv


def _git_subcommand(args: Sequence[str]) -> tuple[str, list[str]]:
    """跳過 git 的全域選項（-C path、-c k=v 等），回傳 (子命令, 其餘參數)。"""
    i = 0
    while i < len(args):
        if args[i] in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}:
            i += 2
        elif args[i].startswith("-"):
            i += 1
        else:
            return args[i], list(args[i + 1 :])
    return "", []


def _classify_git(args: Sequence[str], protected: Sequence[str]) -> frozenset[str]:
    sub, rest = _git_subcommand(args)
    if sub == "push":
        return _classify_push(rest, protected)
    if sub == "reset":
        return frozenset({FORBIDDEN}) if "--hard" in rest else _none()
    if sub == "branch":
        deleting = any(
            a in {"-D", "-d", "--delete"} or re.fullmatch(r"-[a-zA-Z]*[dD]", a) for a in rest
        )
        return frozenset({"destructive_cleanup"}) if deleting else _none()
    if sub == "worktree":
        return (
            frozenset({"destructive_cleanup"})
            if _first_arg(rest) in {"remove", "prune"}
            else _none()
        )
    if sub == "clean":
        forced = any(a == "--force" or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) for a in rest)
        dry = any(a == "--dry-run" or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", a) for a in rest)
        return frozenset({"destructive_cleanup"}) if forced and not dry else _none()
    if sub == "stash":
        return (
            frozenset({"destructive_cleanup"}) if _first_arg(rest) in {"drop", "clear"} else _none()
        )
    if sub in {"filter-branch", "filter-repo"}:
        return frozenset({FORBIDDEN})
    return _none()


def _classify_push(args: Sequence[str], protected: Sequence[str]) -> frozenset[str]:
    flags = [a for a in args if a.startswith("-")]
    positional = [a for a in args if not a.startswith("-")]
    if any(
        f in {"--force", "-f", "--mirror", "--prune"} or f.startswith("--force-with-lease")
        for f in flags
    ):
        return frozenset({FORBIDDEN})
    refspecs = positional[1:]  # 第一個 positional 是 remote
    for spec in refspecs:
        if spec.startswith("+"):
            return frozenset({FORBIDDEN})
        dst = spec.split(":", 1)[1] if ":" in spec else spec
        if dst in protected or dst.removeprefix("refs/heads/") in protected:
            return frozenset({FORBIDDEN})
    deleting = any(f in {"--delete", "-d"} for f in flags) or any(
        s.startswith(":") for s in refspecs
    )
    return frozenset({"destructive_cleanup"}) if deleting else _none()


class ApprovalRequired(Exception):  # noqa: N818
    def __init__(self, kinds: frozenset[str]) -> None:
        super().__init__(f"需要人類核准：{', '.join(sorted(kinds))}")
        self.kinds = kinds


class ForbiddenCommand(Exception):  # noqa: N818
    def __init__(self, argv: Sequence[str]) -> None:
        super().__init__(f"禁止執行：{' '.join(argv)}")
        self.argv = list(argv)


class GuardedShell:
    """包住任何 ``run(argv, **kw) -> ShellResult``：先分類，沒核准就不執行。"""

    def __init__(
        self,
        *,
        run: Callable[..., ShellResult],
        is_approved: Callable[[str], bool],
    ) -> None:
        self._run = run
        self._is_approved = is_approved

    def run(self, argv: list[str], **kwargs: object) -> ShellResult:
        kinds = classify_command(argv)
        if FORBIDDEN in kinds:
            raise ForbiddenCommand(argv)
        missing = frozenset(k for k in kinds if not self._is_approved(k))
        if missing:
            raise ApprovalRequired(missing)
        return self._run(argv, **kwargs)
