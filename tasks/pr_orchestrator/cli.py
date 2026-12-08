"""CLI 入口：PR Orchestrator。"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import click
from pydantic import ValidationError

from . import log as olog
from .config import (
    archive_state,
    find_latest_state,
    load_config,
    load_state_file,
    migrate_flat_state_files,
    persist_state,
    state_path,
)
from .models import OrchestratorState, PRState

if TYPE_CHECKING:
    from .detector import ReviewSnapshot


# Shared by local Fast preflight and canonical-source install advice.
FAST_SHIP_PROTOCOL = "fast-ship-receipt-v1"


def _resolve_repo_slug(repo_root: Path | None = None) -> str:
    """Resolve the canonical repo; retain the host in Enterprise state keys."""
    repo = os.environ.get("GH_REPO", "").strip()
    if repo:
        if repo.count("/") == 1 and (host := os.environ.get("GH_HOST", "").strip()):
            repo = f"{host}/{repo}"
        return repo.removeprefix("github.com/")
    try:
        r = subprocess.run(  # nosec B603 B607
            [
                "gh",
                "repo",
                "view",
                "--json",
                "nameWithOwner,url",
                "-q",
                '(.url | split("/")[2]) as $host | if $host == "github.com" then '
                r'.nameWithOwner else "\($host)/\(.nameWithOwner)" end',
            ],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=repo_root,
        )
        if r.returncode == 0:
            return r.stdout.strip()
        print(
            f"[WARN] 無法取得 repo slug（gh 返回 {r.returncode}，將使用 'unknown'）："
            f"{r.stderr.strip()}",
            file=sys.stderr,
        )
    except (subprocess.SubprocessError, OSError) as e:
        print(f"[WARN] 無法取得 repo slug（將使用 'unknown'）：{e}", file=sys.stderr)
    return ""


def _load_state(repo: str, pr_number: int) -> OrchestratorState:
    """讀取並驗證 state 檔；失敗時拋出 RuntimeError。"""
    try:
        state = OrchestratorState.model_validate(load_state_file(repo, pr_number))
    except ValidationError as e:
        p = state_path(repo, pr_number)
        raise RuntimeError(f"PR #{pr_number} state 檔損壞，請檢查 {p} 後重新執行 detect") from e
    if state.pr_number != pr_number:
        raise RuntimeError(f"PR #{pr_number} state 檔的 PR 編號不符")
    return state


def _require_repo(repo_root: Path | None = None) -> str:
    repo = _resolve_repo_slug(repo_root=repo_root).strip()
    if not repo:
        click.echo(
            "[FAIL] 無法解析 repo slug（GH_REPO 未設定且 gh repo view 失敗），"
            "無法安全隔離 state。請設定 GH_REPO=<owner>/<repo> 或確認 gh 已登入",
            err=True,
        )
        raise SystemExit(1)
    return repo


def _fail(message: str) -> NoReturn:
    click.echo(f"[FAIL] {message}", err=True)
    raise SystemExit(1)


def _record_transition(state: OrchestratorState) -> None:
    persist_state(state)
    last = state.transitions[-1]
    olog.append(state.repo, state.pr_number, last.from_state, last.to_state, last.reason)


def _apply_merge_receipt(state: OrchestratorState, live: ReviewSnapshot) -> OrchestratorState:
    if (
        live.state != "MERGED"
        or live.merge_commit is None
        or live.head != state.ship_head_sha
        or live.head != state.reviewed_head_sha
    ):
        raise ValueError(
            "無法記錄 MERGED：需要 GitHub 合併結果，且 HEAD 須等於已審及 ship 核可的 SHA"
        )
    return state.model_copy(
        update={"artifacts": state.artifacts.model_copy(update={"merge_commit": live.merge_commit})}
    )


@click.group()
def cli() -> None:
    """PR Lifecycle Orchestrator — 自動化 PR 審查、CI 修復、retro 與清理。"""


@cli.command()
@click.option("--pr", "pr_number", default=None, type=int, help="PR 號碼（留空時自動偵測）")
@click.option("--branch", default=None, help="分支名稱（留空時從 git 讀取）")
@click.option(
    "--repo-root",
    "repo_root_str",
    default=None,
    help="目標 repo 的 checkout 路徑（留空用 cwd）。"
    "在 `uv run --directory <skill_repo>` 下必須指定，否則 git/gh 會誤判成 skill repo。",
)
def detect(pr_number: int | None, branch: str | None, repo_root_str: str | None) -> None:
    """偵測目前分支的 open PR，建立初始 state file。"""
    from .detector import current_branch, pr_by_number, pr_for_branch

    repo_root = Path(repo_root_str) if repo_root_str else None
    if repo_root is not None and not repo_root.is_dir():
        click.echo(f"[FAIL] --repo-root 不是目錄：{repo_root}", err=True)
        raise SystemExit(1)

    # 只有在需要靠分支反查 PR 時才偵測分支；有 --pr 時分支用不到，
    # 略過可避免目標 repo 處於 detached HEAD 時無謂地 exit(1)。
    if branch is None and pr_number is None:
        try:
            branch = current_branch(cwd=repo_root)
        except RuntimeError as e:
            click.echo(f"[FAIL] {e}", err=True)
            raise SystemExit(1) from None

    repo = _require_repo(repo_root=repo_root)
    if pr_number is not None:
        try:
            pr_info = pr_by_number(pr_number, cwd=repo_root, repo=repo)
        except RuntimeError as e:
            click.echo(f"[FAIL] {e}", err=True)
            raise SystemExit(1) from None
    else:
        # pr_number is None → 上方 guard 必已解出 branch；防禦性收斂供型別檢查與保險。
        if branch is None:
            click.echo("[FAIL] 無法決定分支（請提供 --branch 或 --pr）", err=True)
            raise SystemExit(1)
        try:
            pr_info = pr_for_branch(branch, cwd=repo_root, repo=repo)
        except RuntimeError as e:
            click.echo(f"[FAIL] {e}", err=True)
            raise SystemExit(1) from None

    migrate_flat_state_files()
    existing = state_path(repo, pr_info.number)
    if existing.is_file():
        try:
            state = _load_state(repo, pr_info.number)
        except RuntimeError as e:
            click.echo(f"[FAIL] {e}", err=True)
            raise SystemExit(1) from None
        click.echo(f"PR #{pr_info.number} 已有 state：{state.current_state}（跳過初始化）")
        return

    state = OrchestratorState(
        pr_number=pr_info.number,
        branch=pr_info.head_ref_name,
        head_sha=pr_info.head_ref_oid,
        base_branch=pr_info.base_ref_name,
        repo=repo,
    )
    persist_state(state)
    olog.append(repo, pr_info.number, "INIT", PRState.DETECTED, "initial detection")
    click.echo(f"[ok] PR #{pr_info.number} state 已建立：{state_path(repo, pr_info.number)}")


@cli.command(name="write-manifest")
@click.option("--pr", "pr_number", required=True, type=int)
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def write_manifest(pr_number: int, repo_root_str: str | None) -> None:
    """為 REVIEWING 狀態寫出 spawn-manifest.md，並更新 artifacts.spawn_manifest。"""
    from .dispatcher import write_review_manifest

    repo = _require_repo(Path(repo_root_str) if repo_root_str else None)
    try:
        state = _load_state(repo, pr_number)
    except RuntimeError as e:
        click.echo(f"[FAIL] {e}", err=True)
        raise SystemExit(1) from None

    try:
        manifest_p = write_review_manifest(state)
    except OSError as e:
        click.echo(f"[FAIL] manifest 寫出失敗：{e}", err=True)
        raise SystemExit(1) from None

    state = state.model_copy(
        update={"artifacts": state.artifacts.model_copy(update={"spawn_manifest": str(manifest_p)})}
    )
    try:
        persist_state(state)
    except RuntimeError as e:
        click.echo(f"[FAIL] State 更新失敗：{e}", err=True)
        raise SystemExit(1) from None
    click.echo(f"[ok] spawn-manifest 已寫出：{manifest_p}")


@cli.command(name="auto-fix")
@click.option("--pr", "pr_number", required=True, type=int)
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def auto_fix_cmd(pr_number: int, repo_root_str: str | None) -> None:
    """執行 auto-fix 迴圈（CI 失敗偵測 → fixer → commit/push）。"""
    import os
    from pathlib import Path as _Path

    from .auto_fix import run as run_auto_fix

    repo_root = _Path(repo_root_str) if repo_root_str else _Path(os.getcwd())
    repo = _require_repo(repo_root=repo_root)
    try:
        state = _load_state(repo, pr_number)
    except RuntimeError as e:
        click.echo(f"[FAIL] {e}", err=True)
        raise SystemExit(1) from None

    try:
        cfg = load_config()
    except RuntimeError as e:
        click.echo(f"[FAIL] Config 讀取失敗：{e}", err=True)
        raise SystemExit(1) from None

    try:
        state = run_auto_fix(state, cfg, repo_root)
    except RuntimeError as e:
        click.echo(f"[FAIL] auto-fix 執行失敗（未預期錯誤）：{e}", err=True)
        raise SystemExit(1) from None
    click.echo(f"[ok] auto-fix 完成，當前狀態：{state.current_state}")


@cli.command()
@click.option("--pr", "pr_number", required=True, type=int)
@click.option("--to", "to_state", required=True, type=click.Choice([s.value for s in PRState]))
@click.option("--reason", default="", help="transition 原因說明")
@click.option("--review-head", help="Step 3.0 實際受審的完整 SHA；REVIEW_DONE 必填")
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def transition(
    pr_number: int,
    to_state: str,
    reason: str,
    review_head: str | None,
    repo_root_str: str | None,
) -> None:
    """手動觸發 state transition（供 skill 在動作完成後呼叫）。

    transitioning to CLEANED 同時觸發 state 歸檔至 ~/.claude/pr_orchestrator/<repo>/
    """
    from .detector import live_review_snapshot
    from .service import transition as svc_transition

    repo_root = Path(repo_root_str) if repo_root_str else None
    repo = _require_repo(repo_root)
    to = PRState(to_state)
    try:
        state = svc_transition(_load_state(repo, pr_number), to, reason=reason)
        if to == PRState.REVIEW_DONE:
            if not review_head or review_head != state.head_sha:
                raise ValueError("REVIEW_DONE 需要與本輪基準相同的 Step 3.0 --review-head")
            live_head = live_review_snapshot(repo, pr_number, cwd=repo_root).open_head()
            if review_head != live_head:
                raise ValueError(f"審查期間遠端 HEAD 已變更：{review_head}..{live_head}；請重跑")
            state = state.model_copy(update={"reviewed_head_sha": review_head})
        elif to == PRState.DETECTED:
            live_head = live_review_snapshot(repo, pr_number, cwd=repo_root).open_head()
            state = state.model_copy(
                update={
                    "head_sha": live_head,
                    "reviewed_head_sha": None,
                    "ship_head_sha": None,
                    "blockers": [],
                    "artifacts": state.artifacts.model_copy(update={"spawn_manifest": None}),
                }
            )
        elif to == PRState.MERGED:
            state = _apply_merge_receipt(
                state, live_review_snapshot(repo, pr_number, cwd=repo_root)
            )
        _record_transition(state)
    except (RuntimeError, ValueError) as e:
        _fail(str(e))
    click.echo(f"[ok] PR #{pr_number}: {state.transitions[-1].from_state} -> {to}")

    if to == PRState.CLEANED:
        archive_state(state)


@cli.command(epilog=f"Protocol: {FAST_SHIP_PROTOCOL}")
@click.option("--pr", "pr_number", required=True, type=int)
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def ship_check(pr_number: int, repo_root_str: str | None) -> None:
    """確認可合併的 PR 仍在已審 SHA 且該 SHA 的 CI 為綠，輸出該 SHA。"""
    from .detector import live_review_snapshot
    from .service import add_blocker
    from .service import transition as svc_transition

    repo_root = Path(repo_root_str) if repo_root_str else None
    repo = _require_repo(repo_root)
    try:
        state = _load_state(repo, pr_number)
        if state.current_state != PRState.MERGEABLE:
            raise ValueError(f"ship-check 需要 MERGEABLE，目前為 {state.current_state}")
        reviewed = state.reviewed_head_sha
        if reviewed is None:
            reason = "缺少已審 SHA；舊 state 的 detect HEAD 不算審查證據"
        else:
            live = live_review_snapshot(repo, pr_number, cwd=repo_root, reviewed_head=reviewed)
            live_head = live.open_head()
            if live_head == reviewed:
                if not live.ci_passed:
                    raise ValueError(f"已審 HEAD {reviewed} 的 CI 未全綠或缺少結果")
                if state.ship_head_sha != reviewed:
                    persist_state(state.model_copy(update={"ship_head_sha": reviewed}))
                click.echo(reviewed)
                return
            reason = f"head moved after review: {reviewed}..{live_head}"
        state = add_blocker(state, reason, "回到 DETECTED，對新 HEAD 重做 review 與 CI")
        _record_transition(svc_transition(state, PRState.BLOCKED, reason=reason))
    except (RuntimeError, ValueError) as e:
        _fail(str(e))
    _fail(f"{reason}；已轉 BLOCKED，請重跑 review 與 CI")


@cli.command()
@click.option("--pr", "pr_number", default=None, type=int)
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def status(pr_number: int | None, repo_root_str: str | None) -> None:
    """顯示 PR state 資訊。"""
    from .detector import repo_selector

    repo = _require_repo(Path(repo_root_str) if repo_root_str else None)
    if pr_number is None:
        pr_number = find_latest_state(repo)
        if pr_number is None:
            click.echo("找不到任何 active state 檔。")
            raise SystemExit(1)

    try:
        state = _load_state(repo, pr_number)
    except RuntimeError as e:
        click.echo(f"[FAIL] {e}", err=True)
        raise SystemExit(1) from None

    data = state.model_dump()
    data["repo_selector"] = repo_selector(state.repo)
    click.echo(json.dumps(data, indent=2, ensure_ascii=False))


@cli.command()
@click.option("--pr", "pr_number", default=None, type=int, help="PR 號碼（留空抓最新）")
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def resume(pr_number: int | None, repo_root_str: str | None) -> None:
    """讀取 state；若手動合併已完成，先確認並記錄同一 ship HEAD。"""
    from .detector import live_review_snapshot
    from .service import transition as svc_transition

    repo_root = Path(repo_root_str) if repo_root_str else None
    repo = _require_repo(repo_root)
    if pr_number is None:
        pr_number = find_latest_state(repo)
        if pr_number is None:
            click.echo("[FAIL] 找不到任何 active state 檔，請先執行 detect", err=True)
            raise SystemExit(1)

    try:
        state = _load_state(repo, pr_number)
        if state.current_state == PRState.MERGEABLE:
            live = live_review_snapshot(repo, pr_number, cwd=repo_root)
            if live.state == "MERGED":
                state = _apply_merge_receipt(
                    svc_transition(state, PRState.MERGED, reason="verified remote manual merge"),
                    live,
                )
                _record_transition(state)
            else:
                live.open_head()
    except (RuntimeError, ValueError) as e:
        _fail(str(e))

    click.echo(f"PR #{pr_number} 當前狀態：{state.current_state}")
    click.echo(f"最後 transition：{state.last_transition_at}")
    if state.blockers:
        click.echo("\nBlockers：")
        for b in state.blockers:
            click.echo(f"  - {b.reason}")
            if b.suggested_action:
                click.echo(f"    建議動作：{b.suggested_action}")

    # Routing hint to help the skill know what to do next
    next_cmd = _next_command_hint(state)
    if next_cmd:
        click.echo(f"\n下一步：{next_cmd}")


def _next_command_hint(state: OrchestratorState) -> str:
    """根據 current_state 回傳 skill 應執行的下一個 CLI 指令提示。"""
    pr = state.pr_number
    mapping = {
        PRState.DETECTED: "先執行 Step 3.0 snapshot preflight，再進 REVIEWING",
        PRState.REVIEWING: (
            "(先依 Step 3.0 核對本輪 SHA，dispatch 後無 finding 才帶 --review-head "
            "transition --to REVIEW_DONE，否則 transition --to BLOCKED)"
        ),
        PRState.REVIEW_DONE: f"transition --pr {pr} --to CI_WAIT",
        PRState.CI_WAIT: f"(等待 CI) → 失敗時 transition --pr {pr} --to AUTO_FIX",
        PRState.AUTO_FIX: f"auto-fix --pr {pr}",
        PRState.CI_PASS: f"transition --pr {pr} --to MERGEABLE",
        PRState.CONFLICT: f"（手動解 conflict 後）transition --pr {pr} --to BLOCKED",
        PRState.MERGEABLE: (f"先執行 ship-check --pr {pr}；只可合併該命令核可的 SHA"),
        PRState.MERGED: f"transition --pr {pr} --to RETRO_DONE  (完成 /pr-retro 後)",
        PRState.RETRO_DONE: f"transition --pr {pr} --to CLEANED",
        PRState.BLOCKED: f"（排除 blocker 後）transition --pr {pr} --to DETECTED",
        PRState.CLEANED: "（已完成）",
        PRState.FAILED: "（terminal — 需人工調查）",
    }
    return mapping.get(state.current_state, "")


@cli.command()
@click.option("--pr", "pr_number", default=None, type=int)
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def log_view(pr_number: int | None, repo_root_str: str | None) -> None:
    """顯示 transition log。"""
    repo = _require_repo(Path(repo_root_str) if repo_root_str else None)
    if pr_number is None:
        pr_number = find_latest_state(repo)
        if pr_number is None:
            click.echo("[FAIL] 找不到任何 active state 檔", err=True)
            raise SystemExit(1)

    entries = olog.read(repo, pr_number)
    if not entries:
        click.echo(f"PR #{pr_number} 尚無 log。")
        return

    for e in entries:
        ts = e["ts"]
        frm = e.get("from", "?")
        to = e.get("to", "?")
        reason = e.get("reason", "")
        click.echo(f"{ts}  {frm:14} -> {to:14}  {reason}")


@cli.command()
@click.option("--pr", "pr_number", required=True, type=int)
@click.option("--dry-run", is_flag=True, help="只列出要刪除的檔案，不實際刪除")
@click.option("--repo-root", "repo_root_str", default=None, help="repo 根目錄（留空用 cwd）")
def gc(pr_number: int, dry_run: bool, repo_root_str: str | None) -> None:
    """清理已完成 PR 的 .runtime 暫存資料。"""
    from .dispatcher import manifest_path

    repo = _require_repo(Path(repo_root_str) if repo_root_str else None)
    migrate_flat_state_files()
    p = state_path(repo, pr_number)
    if not p.is_file():
        click.echo(f"PR #{pr_number} 無 active state，略過。")
        return

    try:
        state = _load_state(repo, pr_number)
    except RuntimeError as e:
        click.echo(f"[FAIL] {e}", err=True)
        raise SystemExit(1) from None

    if state.current_state not in {PRState.CLEANED, PRState.FAILED}:
        click.echo(f"PR #{pr_number} 狀態為 {state.current_state}，尚未完成，略過。")
        return

    manifest = manifest_path(repo, pr_number).parent
    # Collect files under manifest dir, plus the state file and log
    manifest_files = sorted(manifest.rglob("*"), reverse=True) if manifest.is_dir() else []
    targets = [p, olog.log_path(repo, pr_number)] + list(manifest_files)

    for t in targets:
        if t.is_file():
            if dry_run:
                click.echo(f"[dry-run] 刪除：{t}")
            else:
                t.unlink()

    # Remove manifest directory after all files inside are deleted
    if not dry_run and manifest.is_dir():
        import contextlib

        with contextlib.suppress(OSError):
            manifest.rmdir()

    if not dry_run:
        click.echo(f"PR #{pr_number} runtime 資料已清除。")
