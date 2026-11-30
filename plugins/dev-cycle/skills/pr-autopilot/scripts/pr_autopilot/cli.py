"""CLI：``run`` 是 runner；``approve`` 等指令是人類的決定。

人類的決定包含 ``approve``、``accept-head``、``mark-unavailable``、``rule``。

輸出契約：stdout 最後一行是一個 JSON object；退出碼見 ``EXIT``。``approve`` 類指令是「人類說了算」
的入口，**不可加進 allow-list**（見 SKILL.md）。
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from . import approvals, resolve
from .adapters import (
    CleanWtCleaner,
    CommandReviewers,
    FileAgentWork,
    FileHandover,
    GhCli,
    GhMerger,
    GitCli,
    ManualMerger,
    MyceliumRetroStore,
    SubprocessShell,
    SystemClock,
)
from .config import Config
from .dry_run import ReadOnlyShell, fetch_recorded, simulate
from .guard import ApprovalRequired, ForbiddenCommand
from .ports import GhError, Ports
from .retry import RetryPolicy
from .runner import Runner
from .state import (
    LockedError,
    State,
    StateCorruptError,
    StateStore,
    default_state_dir,
    locate_state_file,
    state_file_name,
)

EXIT = {
    "done": 0,
    "waiting_human": 10,
    "waiting_agent": 11,
    "waiting_external": 12,
    "blocked": 13,
    "abandoned": 14,
    "paused_usage_limit": 75,
    "error": 2,
}

PortsFactory = Callable[[Config], Ports]
_VERSION_BUMPS = ("none", "patch", "minor", "major")


class CliError(Exception):
    def __init__(self, message: str, *, state_file: Path | None = None) -> None:
        super().__init__(message)
        self.state_file = state_file


# ----------------------------------------------------------------- 小工具


def parse_repo_slug(url: str) -> str:
    patterns = (
        r"^https?://[^/]+/([^/]+)/([^/]+?)(?:\.git)?/?$",
        r"^git@[^:]+:([^/]+)/([^/]+?)(?:\.git)?$",
        r"^ssh://[^/]+/([^/]+)/([^/]+?)(?:\.git)?/?$",
    )
    for pattern in patterns:
        match = re.match(pattern, url.strip())
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    raise ValueError(f"無法從 remote URL 解析 repo（owner/name）：{url!r}")


def _git(args: list[str], cwd: Path) -> str:
    result = SubprocessShell().run(["git", *args], cwd=str(cwd))
    if result.returncode != 0:
        raise CliError(f"git {args[0]} 失敗：{result.stderr.strip()}")
    return result.stdout.strip()


def resolve_git_common_dir(cwd: Path) -> Path:
    """git common dir（所有 worktree 共用，且不會隨 worktree 清理消失）。"""
    raw = _git(["rev-parse", "--git-common-dir"], cwd)
    return (Path(cwd) / raw).resolve()


def _emit(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def _summary(state: State, path: Path) -> dict[str, Any]:
    return {
        "state_file": str(path),
        "pr": state.pr,
        "branch": state.branch,
        "phase": state.phase.value,
        "status": state.status.value,
        "round": state.round,
        "head_sha": state.head_sha,
        "pause": state.pause,
        "approvals": sorted(state.approvals),
        "parent": state.parent,
        "followup": state.followup,
    }


# ----------------------------------------------------------- 參數與解析


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", help="owner/name；預設從 origin 的 URL 解析")
    parser.add_argument("--state-dir", help="狀態檔目錄；預設 <git-common-dir>/pr-autopilot/<repo>")
    parser.add_argument("--pr", type=int)
    parser.add_argument("--branch")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pr_autopilot", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="執行（或接續）autopilot，直到需要人類／agent／外部時間")
    _common(run)
    # 下列「會被存進 state」的設定預設為 None：只有使用者明確給了才覆蓋已存的值
    run.add_argument("--base")
    run.add_argument("--merge-mode", choices=("manual", "auto"))
    run.add_argument("--voices", help="逗號分隔；預設 claude,codex")
    run.add_argument("--reviewer-cmd", action="append", metavar="VOICE=COMMAND")
    run.add_argument("--pr-title")
    run.add_argument("--pr-body-file")
    run.add_argument("--required-check", action="append")
    run.add_argument("--deferred-label", action="append")
    # 下列是與執行環境相關的設定，不存進 state
    run.add_argument("--poll-interval", type=float, default=30.0)
    run.add_argument(
        "--poll-budget",
        type=float,
        default=90.0,
        help="單次 run 最多花多少秒輪詢；預設 90 秒，刻意低於 Bash 工具預設 120 秒的 timeout",
    )
    run.add_argument("--clean-wt-script", default="~/.claude/commands/scripts/clean_wt.sh")

    status = sub.add_parser("status", help="顯示狀態摘要")
    _common(status)

    approve = sub.add_parser("approve", help="人類核准 runner 目前請求的項目（不可 allow-list）")
    _common(approve)
    approve.add_argument("--kind", required=True, choices=approvals.KINDS)
    approve.add_argument("--statement", required=True, help="人類原話；不是 agent 的摘要")
    approve.add_argument("--extra", action="append", default=[], metavar="KEY=VALUE")

    accept = sub.add_parser("accept-head", help="人類接受新的遠端 head（解除 stale_head）")
    _common(accept)
    accept.add_argument("--statement", required=True)

    mark = sub.add_parser("mark-unavailable", help="人類宣告某個 reviewer 聲部不可用")
    _common(mark)
    mark.add_argument("--voice", required=True)
    mark.add_argument("--round", type=int, required=True)
    mark.add_argument("--reason", required=True)

    rule = sub.add_parser("rule", help="circuit breaker 裁決")
    _common(rule)
    rule.add_argument("--choice", required=True, choices=resolve.CIRCUIT_BREAKER_CHOICES)
    rule.add_argument("--statement", required=True)

    dry = sub.add_parser("dry-run", help="唯讀重播一個已 merge 的 PR，回報與實際歷史的差異")
    dry.add_argument("--repo")
    dry.add_argument("--pr", type=int, required=True)
    dry.add_argument("--work-dir", help="暫存目錄；預設為新的系統暫存目錄")
    dry.add_argument("--json", action="store_true", help="輸出 JSON 而不是 markdown")
    return p


def _resolve_repo(args: argparse.Namespace, cwd: Path) -> str:
    if args.repo:
        return str(args.repo)
    try:
        return parse_repo_slug(_git(["remote", "get-url", "origin"], cwd))
    except ValueError as exc:
        raise CliError(f"{exc}；請用 --repo 明確指定") from exc


def _resolve_state_dir(args: argparse.Namespace, repo: str, cwd: Path) -> Path:
    if args.state_dir:
        return Path(args.state_dir)
    return default_state_dir(git_common_dir=resolve_git_common_dir(cwd), repo=repo)


def _store_for(
    args: argparse.Namespace, state_dir: Path, *, create: bool, branch: str | None
) -> StateStore:
    found = locate_state_file(state_dir, pr=args.pr, branch=branch)
    if found is not None:
        return StateStore(found)
    if not create:
        want = f"PR {args.pr}" if args.pr is not None else f"branch {branch}"
        raise CliError(f"no state file for {want}")
    return StateStore(state_dir / state_file_name(pr=args.pr, branch=branch or "unknown"))


# ------------------------------------------------------------- 指令實作


def _cmd_run(
    args: argparse.Namespace, cwd: Path, ports_factory: PortsFactory | None, out: TextIO
) -> int:
    repo = _resolve_repo(args, cwd)
    state_dir = _resolve_state_dir(args, repo, cwd)
    branch = args.branch or _git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd)
    store = _store_for(args, state_dir, create=True, branch=branch)
    stored = store.load()
    settings = effective_run_config(
        _explicit_run_config(args), stored.run_config if stored is not None else None
    )
    config = Config(
        repo=repo,
        branch=branch,
        base=settings["base"],
        pr=args.pr,
        pr_title=settings["pr_title"],
        pr_body=settings["pr_body"],
        voices=tuple(settings["voices"]),
        required_checks=tuple(settings["required_checks"]),
        poll_interval_s=args.poll_interval,
        poll_budget_s=args.poll_budget,
        retry=RetryPolicy(),
        merge_mode=settings["merge_mode"],
        deferred_labels=tuple(settings["deferred_labels"]),
        resume_command=f"python3 {Path(__file__).resolve().parent.parent / 'autopilot.py'}",
    )
    ports = (
        ports_factory(config)
        if ports_factory is not None
        else _production_ports(config, settings, args, state_dir, cwd)
    )
    result = Runner(store, ports, config, run_config=settings).run()
    state = store.load()
    assert state is not None
    _emit(out, {**_summary(state, store.path), "reason": result.reason})
    return EXIT[result.status.value]


RUN_DEFAULTS: dict[str, Any] = {
    "base": "main",
    "merge_mode": "manual",
    "voices": ["claude", "codex"],
    "reviewer_cmds": {},
    "pr_title": "",
    "pr_body": "",
    "required_checks": [],
    "deferred_labels": [],
}


def effective_run_config(explicit: dict[str, Any], stored: dict[str, Any] | None) -> dict[str, Any]:
    """優先序：這次明確給的旗標 > 第一次 run 存下的設定 > 預設值。

    ``reviewer_cmds`` 以聲部為單位合併（只改某一個聲部的指令時，其他聲部沿用）。
    """
    merged: dict[str, Any] = {**RUN_DEFAULTS, **(stored or {}), **explicit}
    merged["reviewer_cmds"] = {
        **((stored or {}).get("reviewer_cmds") or {}),
        **(explicit.get("reviewer_cmds") or {}),
    }
    return merged


def parse_reviewer_cmds(items: list[str]) -> dict[str, list[str]]:
    commands: dict[str, list[str]] = {}
    for item in items:
        voice, sep, command = item.partition("=")
        if not sep or not voice or not command.strip():
            raise CliError(f"--reviewer-cmd 必須是 VOICE=COMMAND：{item!r}")
        commands[voice] = shlex.split(command)
    return commands


def _explicit_run_config(args: argparse.Namespace) -> dict[str, Any]:
    """只收「使用者這次明確給了」的設定；沒給的不得蓋掉已存的值。"""
    explicit: dict[str, Any] = {}
    for key in ("base", "merge_mode", "pr_title"):
        if getattr(args, key) is not None:
            explicit[key] = getattr(args, key)
    if args.voices is not None:
        explicit["voices"] = [v for v in args.voices.split(",") if v]
    if args.reviewer_cmd:
        explicit["reviewer_cmds"] = parse_reviewer_cmds(args.reviewer_cmd)
    if args.pr_body_file:
        explicit["pr_body"] = Path(args.pr_body_file).read_text(encoding="utf-8")
    if args.required_check:
        explicit["required_checks"] = list(args.required_check)
    if args.deferred_label:
        explicit["deferred_labels"] = list(args.deferred_label)
    return explicit


def _origin_owner(cwd: Path) -> str | None:
    """我們實際推送的 remote（origin）的 owner：PR 的 head repository 必須是它，
    否則 fork 的同名分支會被誤認成我們的 PR。讀不到（None）時 find_pr_by_head 不認領任何 PR。"""
    try:
        return parse_repo_slug(_git(["remote", "get-url", "origin"], cwd)).split("/")[0]
    except (CliError, ValueError):
        return None


def _production_ports(
    config: Config,
    settings: dict[str, Any],
    args: argparse.Namespace,
    state_dir: Path,
    cwd: Path,
) -> Ports:
    commands: dict[str, list[str]] = settings["reviewer_cmds"]
    missing = [v for v in config.voices if v not in commands]
    if missing:
        raise CliError(f"這些聲部沒有設定 --reviewer-cmd：{', '.join(missing)}")
    shell = SubprocessShell()
    slug = config.repo.replace("/", "__")
    return Ports(
        github=GhCli(
            shell,
            repo=config.repo,
            cwd=cwd,
            head_owner=_origin_owner(cwd),
            base=config.base,
        ),
        git=GitCli(shell, cwd=cwd, base=config.base),
        reviewers=CommandReviewers(state_dir / "jobs", commands),
        agent=FileAgentWork(state_dir / "agent-work" / slug),
        retro=MyceliumRetroStore(shell, project=config.repo.split("/")[-1]),
        cleaner=CleanWtCleaner(
            shell, Path(args.clean_wt_script).expanduser(), base=config.base, cwd=cwd
        ),
        merger=GhMerger(shell, repo=config.repo) if config.merge_mode == "auto" else ManualMerger(),
        clock=SystemClock(),
        handover=FileHandover(state_dir, shell=shell),
    )


def _load(args: argparse.Namespace, cwd: Path) -> tuple[StateStore, State]:
    repo = _resolve_repo(args, cwd)
    store = _store_for(args, _resolve_state_dir(args, repo, cwd), create=False, branch=args.branch)
    state = store.load()
    if state is None:
        raise CliError(f"no state file：{store.path}", state_file=store.path)
    return store, state


def _cmd_status(args: argparse.Namespace, cwd: Path, out: TextIO) -> int:
    store, state = _load(args, cwd)
    _emit(out, _summary(state, store.path))
    return 0


def _parse_extras(items: list[str]) -> dict[str, str]:
    extras: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key.strip() or not value.strip():
            raise CliError(f"--extra 必須是 key=value：{item!r}")
        extras[key.strip()] = value.strip()
    if "version_bump" in extras and extras["version_bump"] not in _VERSION_BUMPS:
        raise CliError(f"version_bump 必須是 {', '.join(_VERSION_BUMPS)} 之一")
    return extras


def _cmd_approve(args: argparse.Namespace, cwd: Path, out: TextIO) -> int:
    extras = _parse_extras(args.extra)
    store, _ = _load(args, cwd)
    with store.lock():
        state = store.load()
        assert state is not None
        pause = state.pause or {}
        if pause.get("reason") != "approval_required" or pause.get("kind") != args.kind:
            asked = pause.get("kind") if pause.get("reason") == "approval_required" else None
            raise CliError(
                f"目前請求的核准是 {asked or '（沒有）'}，不是 {args.kind}；"
                "只核准 runner 請求的項目",
                state_file=store.path,
            )
        try:
            new = approvals.grant(
                state,
                args.kind,
                statement=args.statement,
                payload=pause.get("request"),
                extras=extras or None,
                now=time.time(),
            )
        except ValueError as exc:
            raise CliError(str(exc), state_file=store.path) from exc
        store.save(new)
    _emit(out, {**_summary(new, store.path), "granted": args.kind})
    return 0


def _cmd_accept_head(
    args: argparse.Namespace, cwd: Path, ports_factory: PortsFactory | None, out: TextIO
) -> int:
    store, state = _load(args, cwd)
    if (state.pause or {}).get("reason") != "stale_head" or state.pr is None:
        raise CliError("目前不是 stale_head 狀態，不需要 accept-head", state_file=store.path)
    config = Config(repo=state.repo, branch=state.branch, base=state.base, pr=state.pr)
    ports = ports_factory(config) if ports_factory else _gh_only_ports(config, cwd)
    live = ports.github.view_pr(state.pr)
    with store.lock():
        current = store.load()
        assert current is not None
        new = resolve.accept_remote_head(
            current, live_head=live.head_sha, statement=args.statement, now=time.time()
        )
        store.save(new)
    _emit(out, {**_summary(new, store.path), "accepted_head": live.head_sha})
    return 0


def _gh_only_ports(config: Config, cwd: Path) -> Ports:
    shell = SubprocessShell()
    gh = GhCli(shell, repo=config.repo, cwd=cwd)
    return Ports(
        github=gh,
        git=GitCli(shell, cwd=cwd, base=config.base),
        reviewers=None,  # type: ignore[arg-type]
        agent=None,  # type: ignore[arg-type]
        retro=None,  # type: ignore[arg-type]
        cleaner=None,  # type: ignore[arg-type]
        merger=ManualMerger(),
        clock=SystemClock(),
        handover=None,  # type: ignore[arg-type]
    )


def _cmd_resolve(args: argparse.Namespace, cwd: Path, out: TextIO) -> int:
    store, _ = _load(args, cwd)
    with store.lock():
        state = store.load()
        assert state is not None
        try:
            if args.command == "mark-unavailable":
                new = resolve.mark_unavailable(
                    state, voice=args.voice, round=args.round, reason=args.reason, now=time.time()
                )
            else:
                new = resolve.rule_circuit_breaker(
                    state, choice=args.choice, statement=args.statement, now=time.time()
                )
        except ValueError as exc:
            raise CliError(str(exc), state_file=store.path) from exc
        store.save(new)
    _emit(out, _summary(new, store.path))
    return 0


def _cmd_dry_run(args: argparse.Namespace, cwd: Path, out: TextIO) -> int:
    import tempfile

    repo = _resolve_repo(args, cwd)
    shell = ReadOnlyShell(SubprocessShell())
    recorded = fetch_recorded(shell, pr=args.pr, repo=repo)
    work = (
        Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="pr-autopilot-dry-"))
    )
    report = simulate(recorded, work_dir=work)
    if args.json:
        _emit(
            out,
            {
                "pr": report.pr,
                "route": report.route,
                "planned": report.planned,
                "assumed_approvals": report.assumed_approvals,
                "stopped": report.stopped,
                "differences": [d.__dict__ for d in report.differences],
            },
        )
    else:
        out.write(report.render())
    return 0


# ------------------------------------------------------------------ main


def main(
    argv: list[str] | None = None,
    *,
    ports_factory: PortsFactory | None = None,
    out: TextIO | None = None,
    cwd: Path | None = None,
) -> int:
    out = out or sys.stdout
    cwd = cwd or Path.cwd()
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args, cwd, ports_factory, out)
        if args.command == "status":
            return _cmd_status(args, cwd, out)
        if args.command == "approve":
            return _cmd_approve(args, cwd, out)
        if args.command == "accept-head":
            return _cmd_accept_head(args, cwd, ports_factory, out)
        if args.command in ("mark-unavailable", "rule"):
            return _cmd_resolve(args, cwd, out)
        return _cmd_dry_run(args, cwd, out)
    except CliError as exc:
        payload: dict[str, Any] = {"error": str(exc)}
        if exc.state_file is not None:
            payload["state_file"] = str(exc.state_file)
        _emit(out, payload)
        return EXIT["error"]
    except LockedError as exc:
        _emit(out, {"error": f"state is locked（lock）：{exc}"})
        return EXIT["error"]
    except (StateCorruptError, GhError, ApprovalRequired, ForbiddenCommand, ValueError) as exc:
        _emit(out, {"error": f"{type(exc).__name__}: {exc}"})
        return EXIT["error"]
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # 輸出契約：任何失敗 stdout 都要有一行 JSON；traceback 留在 stderr
        traceback.print_exc(file=sys.stderr)
        _emit(out, {"error": f"{type(exc).__name__}: {exc}"})
        return EXIT["error"]
