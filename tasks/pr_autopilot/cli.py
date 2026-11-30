"""CLI 入口：PR Autopilot（可中斷、可 resume 的 PR 生命週期 runner）。

run／resume 的 exit code：0 完成；10 等待外部事件（稍後重跑）；11 需要人類處置；
75 usage limit 已暫停並寫 handover；1 錯誤。
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import click
from pydantic import ValidationError

from .._paths import RUNTIME_DIR
from .errors import PermanentError
from .models import Finding, Status

if TYPE_CHECKING:
    from .runner import Autopilot

EXIT_WAITING = 10
EXIT_NEEDS_HUMAN = 11
EXIT_PAUSED = 75
_EXIT = {
    Status.DONE: 0,
    Status.ACTIVE: 0,
    Status.WAITING: EXIT_WAITING,
    Status.NEEDS_HUMAN: EXIT_NEEDS_HUMAN,
    Status.PAUSED: EXIT_PAUSED,
}


def _resolve_repo(repo_root: Path) -> str:
    repo = os.environ.get("GH_REPO", "").strip()
    if repo:
        return repo
    try:
        r = subprocess.run(  # nosec B603 B607
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            capture_output=True,
            text=True,
            timeout=15,
            cwd=repo_root,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise click.ClickException(f"無法解析 repo slug：{e}") from e
    if r.returncode != 0 or not r.stdout.strip():
        raise click.ClickException(
            "無法解析 repo slug：請設定 GH_REPO=<owner>/<repo> 或確認 gh 已登入"
        )
    return r.stdout.strip()


class _Ctx:
    def __init__(self, repo_root: Path, state_root: Path | None) -> None:
        self.repo_root = repo_root.resolve()
        self.state_root = state_root or RUNTIME_DIR / "pr_autopilot"
        self.repo = _resolve_repo(self.repo_root)

    def job_root(self) -> Path:
        return self.state_root / "jobs" / self.repo.replace("/", "-")

    def autopilot(self) -> Autopilot:
        from .gh_gateway import GhGateway
        from .runner import Autopilot
        from .store import StateStore

        gw = GhGateway(self.repo, self.repo_root, self.job_root())
        return Autopilot(gw, StateStore(self.state_root / "state"), repo=self.repo)


def _common(fn: Callable[..., None]) -> Callable[..., None]:
    """所有子命令共用的 repo／state 路徑選項。"""
    fn = click.option(
        "--state-root",
        "state_root",
        default=None,
        type=click.Path(file_okay=False, path_type=Path),
        help="state／job 根目錄（預設 .runtime/pr_autopilot）",
    )(fn)
    return click.option(
        "--repo-root",
        "repo_root",
        default=".",
        type=click.Path(file_okay=False, path_type=Path),
        help="目標 repo 的主 checkout 路徑（clean-wt 必須從主 repo 執行，不可是 worktree）",
    )(fn)


@click.group()
def cli() -> None:
    """PR Autopilot：可中斷、可 resume 的 PR 生命週期 runner。"""


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@click.option("--adopt", is_flag=True, help="PR 已有工作：略過 IMPLEMENT")
@click.option("--voices", default="", help="可用 reviewer（逗號分隔，來自 detect_voices）")
@_common
def start(pr: int, adopt: bool, voices: str, repo_root: Path, state_root: Path | None) -> None:
    """建立 PR 的 autopilot state（已存在則不動）。"""
    ap = _Ctx(repo_root, state_root).autopilot()
    st = ap.init(pr, adopt=adopt, reviewers=[v for v in voices.split(",") if v])
    click.echo(f"[OK] PR #{pr} state：phase={st.phase.value} status={st.status.value}")


def _run(pr: int, repo_root: Path, state_root: Path | None) -> None:
    res = _Ctx(repo_root, state_root).autopilot().run(pr)
    out = {"phase": res.phase.value, "status": res.status.value, "reason": res.reason}
    click.echo(json.dumps(out, ensure_ascii=False))
    raise SystemExit(_EXIT[res.status])


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@_common
def run(pr: int, repo_root: Path, state_root: Path | None) -> None:
    """推進到下一個等待點（重跑安全）。"""
    _run(pr, repo_root, state_root)


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@_common
def resume(pr: int, repo_root: Path, state_root: Path | None) -> None:
    """從暫停／中斷處繼續（等同 run；runner 會先對遠端 reconcile）。"""
    _run(pr, repo_root, state_root)


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@_common
def status(pr: int, repo_root: Path, state_root: Path | None) -> None:
    """顯示 state（phase、round、approvals、effects）。"""
    from .store import StateStore

    c = _Ctx(repo_root, state_root)
    click.echo(StateStore(c.state_root / "state").load(c.repo, pr).model_dump_json(indent=2))


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@click.option("--gate", required=True, help="merge｜terraform_apply｜db_migration｜cleanup")
@click.option(
    "--command", "command", default="", help="opaque_command 必填：綁定的確切指令（單次有效）"
)
@click.option("--yes", is_flag=True, help="略過互動確認（只有人類本人可用；agent 不得代為傳入）")
@_common
def approve(
    pr: int, gate: str, command: str, yes: bool, repo_root: Path, state_root: Path | None
) -> None:
    """人類核准一個 gate；核准綁定目前 head SHA（cleanup 綁項目清單、opaque_command 綁指令）。"""
    if not yes:
        if not sys.stdin.isatty():
            raise click.ClickException(
                "核准需要人類在 TTY 確認；非互動環境請由人類本人加 --yes 執行"
            )
        click.confirm(f"確定核准 PR #{pr} 的 gate「{gate}」？", abort=True)
    try:
        a = _Ctx(repo_root, state_root).autopilot().approve(pr, gate, command=command)
    except PermanentError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"[OK] 已核准 {gate}（head={a.head_sha[:8]}）")


@cli.command(name="waive-reviewer")
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@click.option("--voice", required=True, help="reviewer 名稱")
@_common
def waive_reviewer(pr: int, voice: str, repo_root: Path, state_root: Path | None) -> None:
    """人類決定放棄等待某個遺失結果的 reviewer。"""
    _Ctx(repo_root, state_root).autopilot().waive_reviewer(pr, voice)
    click.echo(f"[OK] 已 waive reviewer：{voice}")


@cli.command(name="accept-head")
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@_common
def accept_head(pr: int, repo_root: Path, state_root: Path | None) -> None:
    """人類確認接受遠端目前的 head（stale_head 後）；核准作廢並重走 CI。"""
    st = _Ctx(repo_root, state_root).autopilot().accept_head(pr)
    click.echo(f"[OK] head={st.head_sha[:8]}，回到 {st.phase.value}")


@cli.command()
@click.option("--pr", "pr", required=True, type=int, help="PR 號碼")
@click.option("--command", "command", required=True, help="要檢查的 shell 指令")
@_common
def authorize(pr: int, command: str, repo_root: Path, state_root: Path | None) -> None:
    """檢查指令是否需要人類核准（terraform apply／db migration）。exit 3 = 需要核准。"""
    from .errors import ApprovalRequired

    try:
        _Ctx(repo_root, state_root).autopilot().authorize_command(pr, command)
    except ApprovalRequired as e:
        click.echo(f"[BLOCK] {e}", err=True)
        raise SystemExit(3) from None
    click.echo("[OK] 允許")


@cli.command(name="report-job")
@click.option("--key", required=True, help="job key（INSTRUCTIONS.md 內有完整指令）")
@click.option("--status", "job_status", required=True, type=click.Choice(["done", "failed"]))
@click.option(
    "--findings-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="findings JSON 陣列",
)
@click.option("--new-head", default="", help="fix／implement 完成後的本機 HEAD")
@click.option("--usage-limit", is_flag=True, help="工作因 usage limit 中止")
@_common
def report_job(
    key: str,
    job_status: str,
    findings_file: Path | None,
    new_head: str,
    usage_limit: bool,
    repo_root: Path,
    state_root: Path | None,
) -> None:
    """agent／人完成 job 後回報結果（寫 result.json；runner 下次 tick 讀取）。"""
    from .gh_gateway import check_sha, job_dirname

    try:
        check_sha(new_head, "--new-head")
    except PermanentError as e:
        raise click.ClickException(str(e)) from e
    d = _Ctx(repo_root, state_root).job_root() / job_dirname(key)
    if not (d / "spec.json").is_file():
        raise click.ClickException(f"找不到已派發的 job：{key}")
    findings = json.loads(findings_file.read_text(encoding="utf-8")) if findings_file else []
    try:
        for f in findings:
            Finding.model_validate(f)  # 壞資料不可落地：之後每個 tick 都會讀到它
    except ValidationError as e:
        raise click.ClickException(f"findings 格式不符：{e}") from e
    payload = {
        "status": job_status,
        "findings": findings,
        "new_head": new_head,
        "usage_limit": usage_limit,
    }
    tmp = d / "result.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "result.json")
    click.echo(f"[OK] job {key} 已回報：{job_status}")


@cli.command(name="dry-run")
@click.option("--pr", "pr", required=True, type=int, help="已 merge 的 PR 號碼")
@click.option("--json", "as_json", is_flag=True, help="輸出 JSON")
@_common
def dry_run(pr: int, as_json: bool, repo_root: Path, state_root: Path | None) -> None:
    """唯讀：用已 merge PR 的歷史重播 runner，並與實際發生的事比對。"""
    from .replay import collect_facts, run_replay

    c = _Ctx(repo_root, state_root)
    try:
        facts = collect_facts(c.repo, pr, c.repo_root)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e
    rep = run_replay(facts)
    if as_json:
        click.echo(rep.model_dump_json(indent=2))
        return
    click.echo(f"# Dry-run：PR #{pr}\n")
    click.echo("## 模擬時間線\n")
    for t, phase, st, reason in rep.timeline:
        click.echo(f"- {t} {phase} [{st}] {reason}")
    click.echo(f"\n最終：{rep.final_phase}（{rep.final_status}）{rep.stalled}\n")
    click.echo("## 與實際比對\n")
    for d in rep.differences:
        click.echo(f"- **{d.verdict}** {d.topic}：實際＝{d.actual}；模擬＝{d.simulated}")
