"""gh CLI wrappers：PR 偵測、CI 狀態、merge 狀態查詢。"""

from __future__ import annotations

import json
import re as _re
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import CIFailure, PRInfo


def _gh(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(  # nosec B603 B607
        ["gh", *args],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=cwd,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh 指令失敗：{result.stderr.strip()}")
    return result.stdout.strip()


_REVIEW_SNAPSHOT_QUERY = """
query($owner: String!, $name: String!, $pr: Int!, $includeCI: Boolean!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      number state headRefOid mergeCommit { oid }
      commits(last: 1) @include(if: $includeCI) {
        nodes { commit { oid statusCheckRollup { state } } }
      }
    }
  }
}
"""


def repo_selector(repo: str) -> str:
    """Make even the historical github.com state key explicit to gh."""
    return f"github.com/{repo}" if repo.count("/") == 1 else repo


@dataclass(frozen=True)
class ReviewSnapshot:
    head: str
    state: str
    merge_commit: str | None
    ci_passed: bool

    def open_head(self) -> str:
        if self.state != "OPEN":
            raise ValueError(f"PR 狀態為 {self.state}，不接受非 OPEN 的 PR")
        return self.head


def _sha(value: object) -> str | None:
    if isinstance(value, str) and _re.fullmatch(r"[0-9a-f]{40}", value):
        return value
    return None


def _ci_on_head(pr: dict[str, Any], head: str) -> bool:
    try:
        (node,) = pr["commits"]["nodes"]
        commit = node["commit"]
        return bool(commit["oid"] == head and commit["statusCheckRollup"]["state"] == "SUCCESS")
    except (KeyError, TypeError, ValueError):
        return False


def live_review_snapshot(
    repo: str, pr_number: int, *, cwd: Path | None = None, reviewed_head: str | None = None
) -> ReviewSnapshot:
    """Read canonical PR identity before considering CI for the reviewed commit."""
    host, owner, name = repo_selector(repo).split("/", 2)
    args = [
        "api",
        "graphql",
        "--hostname",
        host,
        "-f",
        f"query={_REVIEW_SNAPSHOT_QUERY}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"pr={pr_number}",
        "-F",
        f"includeCI={str(reviewed_head is not None).lower()}",
    ]
    try:
        response = json.loads(_gh(args, cwd=cwd))
        if response.get("errors"):
            raise ValueError("GitHub 回報 GraphQL errors")
        pr = response["data"]["repository"]["pullRequest"]
        number = pr["number"]
        head = _sha(pr["headRefOid"])
        state = pr["state"]
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or number != pr_number
            or head is None
            or state not in ("OPEN", "CLOSED", "MERGED")
        ):
            raise ValueError("PR 身分、狀態或 HEAD 無效")
        merge = pr.get("mergeCommit")
        merge_commit = _sha(merge.get("oid")) if isinstance(merge, dict) else None
        return ReviewSnapshot(
            head,
            state,
            merge_commit,
            state == "OPEN" and head == reviewed_head and _ci_on_head(pr, head),
        )
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as e:
        raise RuntimeError(f"無法驗證 PR #{pr_number} 的遠端 HEAD／CI：{e}") from e


def pr_for_branch(branch: str, cwd: Path | None = None, *, repo: str | None = None) -> PRInfo:
    """回傳目前分支對應的 PR；沒有 PR 或有多筆時 raise RuntimeError。

    `cwd` 指向目標 repo 的 checkout；在 `uv run --directory <skill_repo>` 之下
    子行程 cwd 是 skill repo，必須明確傳入目標 repo 路徑，gh 才會解析到正確的 repo。
    """
    raw = _gh(
        [
            "pr",
            "list",
            "--head",
            branch,
            "--json",
            "number,headRefName,headRefOid,baseRefName,mergeable,mergeStateStatus,author",
            "--limit",
            "5",
            *(("--repo", repo_selector(repo)) if repo else ()),
        ],
        cwd=cwd,
    )
    items = json.loads(raw or "[]")
    if not items:
        raise RuntimeError(f"分支 '{branch}' 沒有對應的 open PR")
    if len(items) > 1:
        nums = [str(i["number"]) for i in items]
        raise RuntimeError(
            f"分支 '{branch}' 對應多個 PR：{', '.join(nums)}；請用 --pr <n> 明確指定"
        )
    item = items[0]
    return PRInfo(
        number=item["number"],
        head_ref_name=item["headRefName"],
        head_ref_oid=item["headRefOid"],
        base_ref_name=item["baseRefName"],
        mergeable=item.get("mergeable", "UNKNOWN"),
        merge_state_status=item.get("mergeStateStatus", "UNKNOWN"),
        author_login=item.get("author", {}).get("login", ""),
    )


def pr_by_number(pr_number: int, cwd: Path | None = None, *, repo: str | None = None) -> PRInfo:
    """以 PR 號碼取得 PRInfo。

    `cwd` 指向目標 repo 的 checkout（見 `pr_for_branch` 說明）。
    """
    raw = _gh(
        [
            "pr",
            "view",
            str(pr_number),
            "--json",
            "number,headRefName,headRefOid,baseRefName,mergeable,mergeStateStatus,author",
            *(("--repo", repo_selector(repo)) if repo else ()),
        ],
        cwd=cwd,
    )
    item = json.loads(raw)
    return PRInfo(
        number=item["number"],
        head_ref_name=item["headRefName"],
        head_ref_oid=item["headRefOid"],
        base_ref_name=item["baseRefName"],
        mergeable=item.get("mergeable", "UNKNOWN"),
        merge_state_status=item.get("mergeStateStatus", "UNKNOWN"),
        author_login=item.get("author", {}).get("login", ""),
    )


def current_branch(cwd: Path | None = None) -> str:
    """讀取目前分支。

    `cwd` 指向目標 repo 的 checkout。`git branch --show-current` 只認 cwd 底下的
    checkout，且不吃 `GH_REPO`（那是 gh 的遠端 slug，不是本地路徑）；在
    `uv run --directory <skill_repo>` 之下子行程 cwd 是 skill repo，若不明確傳入
    目標 repo 路徑，會誤讀成 skill repo 的分支。
    """
    result = subprocess.run(  # nosec B603 B607
        ["git", "branch", "--show-current"],
        capture_output=True,
        text=True,
        timeout=10,
        cwd=cwd,
    )
    branch = result.stdout.strip()
    if result.returncode != 0 or not branch:
        msg = result.stderr.strip() or "detached HEAD？"
        raise RuntimeError(f"無法取得目前分支：{msg}")
    return branch


def current_user(cwd: Path | None = None) -> str:
    raw = _gh(["api", "user", "-q", ".login"], cwd=cwd)
    return raw.strip()


def pr_diff_files(pr_number: int, cwd: Path | None = None) -> list[str]:
    """取得 PR diff 涉及的所有檔案路徑（`gh pr diff --name-only`）。

    `cwd` 指向目標 repo 的 checkout（見 `pr_for_branch` 說明）。
    """
    raw = _gh(["pr", "diff", str(pr_number), "--name-only"], cwd=cwd)
    return [line for line in raw.splitlines() if line.strip()]


def fetch_failed_check_logs(pr_number: int, cwd: Path | None = None) -> list[CIFailure]:
    """取得每個失敗 check run 的 log 文字。

    使用 gh pr checks --json name,state,link，從 link URL 提取 workflow run ID，
    再透過 gh run view <run_id> --log-failed 取得失敗 log。
    同一 run 中的多個失敗 job 只擷取一次 log（避免重複）。

    `cwd` 指向目標 repo 的 checkout（見 `pr_for_branch` 說明）。
    """
    raw = _gh(
        [
            "pr",
            "checks",
            str(pr_number),
            "--json",
            "name,state,link",
        ],
        cwd=cwd,
    )
    checks = json.loads(raw or "[]")
    failures: list[CIFailure] = []
    seen_run_ids: set[str] = set()
    for c in checks:
        if c.get("state", "").upper() not in {"FAILURE", "TIMED_OUT"}:
            continue
        link = c.get("link", "")
        # Extract workflow run ID from URL: .../actions/runs/<run_id>/...
        m = _re.search(r"/actions/runs/(\d+)", link)
        if not m:
            continue
        run_id = m.group(1)
        if run_id in seen_run_ids:
            continue
        seen_run_ids.add(run_id)
        try:
            log_text = _gh(["run", "view", run_id, "--log-failed"], cwd=cwd)
        except RuntimeError as e:
            log_text = f"[LOG_FETCH_ERROR: {e}]"
        failures.append(
            CIFailure(
                run_id=run_id,
                job_name=c.get("name", run_id),
                log_text=log_text,
            )
        )
    return failures


def is_conflicting(pr_number: int) -> bool:
    info = pr_by_number(pr_number)
    return info.mergeable == "CONFLICTING"


def all_checks_passing(pr_number: int) -> bool:
    raw = _gh(
        [
            "pr",
            "checks",
            str(pr_number),
            "--json",
            "state",
        ]
    )
    checks = json.loads(raw or "[]")
    if not checks:
        return False
    return all(c.get("state", "").upper() == "SUCCESS" for c in checks)
