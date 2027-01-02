#!/usr/bin/env python3
"""推送前檢查：推上去之後 review_checkpoint.py 收不收得下新 HEAD。

由 preflight-pr-push.sh 呼叫。checkpoint 的 head 與 live PR head 不符時，helper 的動作
除了 post-fix 一律拒絕；post-fix 又只收特定邊界。在其他步驟推送會讓 checkpoint 沒有
合法出口，只能在流程外收尾，所以要在推送前擋下。

唯讀。exit 0 放行；exit 5 拒絕（stderr 寫下一步）。其他結束碼視為檢查本身失敗。
同一個 repo 的所有 worktree 都會查；另一個 clone 的 checkpoint 看不到。
停用：PR_CHECKPOINT_PUSH_GATE=0（人類決定放棄這份 checkpoint 時使用）。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from review_checkpoint import STEPS, human_certified, validate, voice_head

# pass 1 的這些步驟本來就會推送修正（Step 1.6 sweep、Step 1.7 red-first），之後重新 start。
RESTARTABLE = ("Step 1.5", "Step 1.6", "Step 1.7")


def git_output(cwd: Path, *args: str) -> str:
    """路徑與分支名是檔案系統的 bytes，不能用 locale 編碼解（Big5／SJIS 會炸）。"""
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError(f"git 失敗：{os.fsdecode(result.stderr).strip()}")
    return os.fsdecode(result.stdout).rstrip("\n")


def way_out(state: dict[str, Any]) -> str | None:
    """post-fix 收得下時回 None；否則回傳到達合法推送邊界的做法。

    放行條件必須與 review_checkpoint.py 的 post-fix 一致（由 CPG-ST-002／003 鎖住）。
    呼叫前須先確認 validate() 通過，否則這裡建議的指令 helper 也會拒絕。
    """
    step, blocking = state["next"], state.get("blocking")
    accepted = (
        step in ("Step 6", "Step 9", "Step 10")
        or (step == "Step 5c" and blocking is False)
        or (step == "Step 8" and human_certified(state))
    )
    has_ci = bool(state.get("ci_command"))
    if accepted and has_ci:
        return None
    # configure-ci 只收 Step 5～6；之後的步驟要先重建 Step 5 checkpoint。
    add_ci = "" if has_ci else "（缺 ci_command：在 Step 5a～6 執行 configure-ci --ci-command）"
    if step == "Step 7":
        if state["review_round"] == 2:
            return (
                "先讓人類看過目前 HEAD 的 diff 並執行 human-review（next 進 Step 8），"
                "再推送、post-fix"
            )
        return (
            "先執行 new-pass 重審。整個 pass 2 都要留在 detached HEAD，走到 Step 5c 或 6 "
            "才切回分支推送；中途切回，下一個 helper 動作就會失敗"
        )
    if step in ("Step 8", "Step 9", "Step 10") and not human_certified(state):
        return (
            "把要修的項目寫回 .pr-review/final.md 與 aggregation（blocking），重做 Step 5 "
            "checkpoint → 5a → 5b → 5c（blocking 非空再 advance 到 Step 6）之後推送" + add_ci
        )
    if step in ("Step 8", "Step 9", "Step 10"):
        return "人類認證的 HEAD 缺 ci_command，helper 無法補記；停下來交人類裁決"
    if step == "Step 6":
        return "先執行 configure-ci --ci-command（post-fix 需要 ci_command）"
    if step in ("Step 5a", "Step 5b"):
        return (
            '依序 advance 到 Step 5c（Step 5b → advance --next "Step 5c"），'
            "blocking 非空再到 Step 6，之後推送" + add_ci
        )
    if step == "Step 5c":
        if blocking is False:
            return "先執行 configure-ci --ci-command（post-fix 需要 ci_command）"
        return '本輪 blocking set 非空：先 advance --next "Step 6" 再推送' + add_ci
    return "先完成本輪 review 與 Step 5 checkpoint，到 Step 6 或 5c（並已 configure-ci）再推送"


def remedy_for(root: Path, state: dict[str, Any]) -> str | None:
    """None 表示放行。先用 validate() 判斷 helper 現在接不接受這份 checkpoint。"""
    try:
        checked = validate(root, state)["next"]
        if checked == state["next"] == "Step 7" and state["review_round"] == 2:
            # human-review 轉移後還會驗 final／aggregation；先模擬一次。
            record = {
                "from": state["reviewed_head"],
                "head": state["head"],
                "mob_head": voice_head(state),
                "reason": "probe",
            }
            probe = {
                **state,
                "next": "Step 8",
                "reviewed_head": state["head"],
                "blocking": False,
                "human_reviews": [*state.get("human_reviews", []), record],
            }
            try:
                validate(root, probe)
            except (OSError, ValueError):
                return (
                    "final／aggregation 證據已改變，human-review 會拒絕；"
                    "先還原 .pr-review/final.md 與 aggregation 來源的原始 bytes，"
                    "再 human-review"
                )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return f"先讓 resume 通過（{exc}）"
    if checked != state["next"]:
        return (
            "final／disputed 已失效：先重建 Step 5 checkpoint（checkpoint --input），"
            "再 advance 5b → 5c（blocking 非空到 Step 6）之後推送"
            + ("" if state.get("ci_command") else "；缺 ci_command 在 5a 執行 configure-ci")
        )
    return way_out(state)


def helper_recipe(root: Path, owner: Path, expected_head: str) -> str:
    """helper 要求 checkpoint 所在的 checkout HEAD 等於 PR head。"""
    head = shlex.quote(expected_head)
    if owner != root:
        return (
            f"checkpoint 在另一個 worktree：{owner}\n"
            "helper 指令要在那裡執行，且它必須停在 PR head：\n"
            f"  git -C {shlex.quote(str(owner))} switch --detach {head}\n"
            "  （在該 worktree 完成上面的步驟，再回本 worktree 推送；"
            "post-fix 前把它切到新 HEAD）"
        )
    branch = git_output(root, "symbolic-ref", "--short", "HEAD")
    return (
        "helper 要求本機停在 PR head，未推送的 commit 留在分支上：\n"
        f"  git switch --detach {head}\n"
        "  （完成上面的步驟，到可推送的 Step 之前都留在 detached）\n"
        f"  git switch {shlex.quote(branch)}"
    )


def reason_to_refuse(
    root: Path, owner: Path, state: dict[str, Any], expected_head: str
) -> str | None:
    if state["review_round"] == 1 and state["next"] in RESTARTABLE:
        return None
    remedy = remedy_for(owner, state)
    if remedy is None:
        return None
    recipe = "\n" + helper_recipe(root, owner, expected_head)
    if state.get("head") != expected_head:
        recipe = f"\ncheckpoint：{owner / '.pr-review/state.md'}"
        remedy = (
            "checkpoint 記錄的 head 已經和 PR head 不同（之前推送過或有外部推送），"
            "再推送也記錄不了；停下來交人類裁決"
        )
    return (
        f"checkpoint 停在 {state['next']}（pass {state['review_round']}），"
        f"這時推送會讓 post-fix 拒絕新 HEAD。\n下一步：{remedy}{recipe}"
    )


def read_checkpoint(path: Path, pr: int, *, current: bool) -> dict[str, Any] | None:
    """回傳本 PR 的有效 checkpoint。

    目前 worktree 的檔案讀不到時丟出例外（fail closed）；其他 worktree 的無法判斷屬於
    哪個 PR，只警告。
    """
    try:
        if not path.is_file():
            return None
        state = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        if current:
            raise
        print(f"[WARN] 讀不到其他 worktree 的 {path}，略過：{exc}", file=sys.stderr)
        return None
    except ValueError:
        if current:
            print(f"[WARN] {path} 不是 checkpoint JSON，略過推送檢查", file=sys.stderr)
        return None
    # 不是本 PR 的有效 checkpoint：helper 本來就不採用它，推送不會讓情況變糟。
    if not (
        isinstance(state, dict)
        and state.get("schema_version") == 1
        and state.get("pr") == pr
        and state.get("next") in STEPS
        and state.get("review_round") in (1, 2)
    ):
        return None
    return state


def governing(root: Path, pr: int, expected_head: str) -> list[tuple[Path, dict[str, Any]]]:
    """目前 worktree 有本 PR head 的 checkpoint 時由它單獨決定。

    沒有才看其他 worktree 中 head 相同者（head 不同的視為過期）；都沒有就回到目前 worktree。
    """
    mine = read_checkpoint(root / ".pr-review/state.md", pr, current=True)
    own = [(root, mine)] if mine is not None else []
    if mine is not None and mine.get("head") == expected_head:
        return own
    live = []
    for line in git_output(root, "worktree", "list", "--porcelain").split("\n"):
        if not line.startswith("worktree "):
            continue
        tree = Path(line.removeprefix("worktree ")).resolve()
        if tree == root:
            continue
        state = read_checkpoint(tree / ".pr-review/state.md", pr, current=False)
        if state is not None and state.get("head") == expected_head:
            live.append((tree, state))
    return live or own


def check(pr: int, expected_head: str) -> int:
    root = Path(git_output(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
    for owner, state in governing(root, pr, expected_head):
        reason = reason_to_refuse(root, owner, state, expected_head)
        if reason is not None:
            print(
                f"[STOP] {reason}\n"
                "人類決定放棄這份 checkpoint 時才停用檢查："
                "PR_CHECKPOINT_PUSH_GATE=0 bash preflight-pr-push.sh …（不得手改 state.md）",
                file=sys.stderr,
            )
            return 5
        if owner != root:
            print(
                f"[WARN] 本 PR 的 checkpoint 在 {owner}（{owner / '.pr-review/state.md'}）；"
                "推送後到那個 worktree 切到新 HEAD 再執行 post-fix",
                file=sys.stderr,
            )
    return 0


def main(argv: list[str]) -> int:
    if os.environ.get("PR_CHECKPOINT_PUSH_GATE") == "0":
        print("[WARN] PR_CHECKPOINT_PUSH_GATE=0：略過 checkpoint 推送檢查", file=sys.stderr)
        return 0
    try:
        return check(int(argv[0]), argv[1])
    except Exception as exc:  # 判斷不了就不放行，但要說得出是什麼壞了
        print(
            f"[FAIL] 無法判讀 checkpoint（.pr-review/state.md）：{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
