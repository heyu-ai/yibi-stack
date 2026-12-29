#!/usr/bin/env python3
"""以 REST 讀取 /pr-retro 需要的 PR 身分與 context。

cloud session 的 GitHub proxy 擋掉 GraphQL，而 `gh pr view`／`gh repo view` 走 GraphQL，
所以一律用 `gh api repos/...`。查詢參數直接編進路徑：`gh api` 帶 -f／-F 時預設改成 POST。
只用標準函式庫，且相容 Python 3.9（macOS 內建版本）。

子指令（診斷訊息都寫到 stderr；讀不到、無法判斷或輸入不合法時 exit 1，命令列格式錯誤時 exit 2，
兩者 stdout 都為空）：
  detect [--repo R]            -> PR_NUMBER=<n>
  cwd-repo                     -> <owner>/<name>
  identity --pr N [--repo R]   -> PR 的正式網址
  context --pr N --repo R      -> JSON
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404
import sys
from typing import Any
from urllib.parse import quote

_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_REMOTE_RE = re.compile(
    r"(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
)
_URL_RE = re.compile(r"https://github\.com/[^/]+/[^/]+/pull/([1-9][0-9]*)")
_AI_REVIEWERS = ("codex", "claude")
_PAGE_SIZE = 100
# GitHub 清單端點最多回傳的筆數；超過時讀不完整
_LIST_LIMITS = (("commits", 250), ("changed_files", 3000))
_OVERRIDE_HINT = "請給 --pr <n>，並加 --repo owner/name 或設 GH_REPO"


class ReadError(RuntimeError):
    """讀不到完整資料；呼叫端必須停止。"""


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # nosec B603
            command, capture_output=True, encoding="utf-8", timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as e:
        raise ReadError(f"無法執行 {command[0]}：{e}") from e


def _get(path: str, expected: type) -> Any:
    result = _run(["gh", "api", path])
    if result.returncode != 0:
        raise ReadError(f"查詢失敗（{path}）：{result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise ReadError(f"查詢失敗（{path}）：回應不是 JSON") from e
    if not isinstance(data, expected):
        raise ReadError(f"查詢失敗（{path}）：回應格式不符")
    return data


def _get_all(path: str) -> list[Any]:
    separator = "&" if "?" in path else "?"
    items: list[Any] = []
    page = 1
    while True:
        chunk = _get(f"{path}{separator}per_page={_PAGE_SIZE}&page={page}", list)
        items.extend(chunk)
        if len(chunk) < _PAGE_SIZE:
            return items
        page += 1


def _valid_repo(repo: str) -> bool:
    return bool(_REPO_RE.fullmatch(repo)) and not {".", ".."} & set(repo.split("/"))


def _check_repo(repo: str) -> str:
    if not _valid_repo(repo):
        raise ReadError(f"repo 必須是 owner/name：{repo}")
    return repo


def _git_config(*args: str) -> str | None:
    """`git config` 的輸出；沒有符合的設定回 None。"""
    result = _run(["git", "config", *args])
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise ReadError(f"git config 讀取失敗：{result.stderr.strip()}")
    return result.stdout.rstrip("\n")


def _full_name(repo: str) -> str:
    """owner/name -> GitHub 現在的名稱（改名或轉移過的 repo 會拿到新名稱）。"""
    path = f"repos/{_check_repo(repo)}"
    full_name = _get(path, dict).get("full_name")
    if not isinstance(full_name, str) or not _valid_repo(full_name):
        raise ReadError(f"查詢失敗（{path}）：沒有 full_name")
    return full_name


def _canonical_repo(remote: str) -> str:
    """remote 網址 -> 現在的 owner/name。"""
    try:
        result = _run(["git", "remote", "get-url", remote])
        if result.returncode != 0:
            raise ReadError(f"無法取得 git remote {remote}：{result.stderr.strip()}")
        match = _REMOTE_RE.fullmatch(result.stdout.strip())
        if not match:
            raise ReadError(f"remote {remote} 不是可辨識的 github.com 網址")
        return _full_name(match.group(1))
    except ReadError as e:
        raise ReadError(f"{e}；{_OVERRIDE_HINT}") from e


def _gh_default_repo() -> str | None:
    """`gh repo set-default` 記下的 repo；沒設定回 None。"""
    output = _git_config("--get-regexp", r"^remote\..*\.gh-resolved$")
    if output is None:
        return None
    repos: set[str] = set()
    for line in output.splitlines():
        key, _, value = line.partition(" ")
        if value == "base":
            repos.add(_canonical_repo(key[len("remote.") : -len(".gh-resolved")]))
        else:
            try:
                repos.add(_full_name(value))
            except ReadError as e:
                raise ReadError(f"{key} 無法解析：{e}；{_OVERRIDE_HINT}") from e
    if len(repos) > 1:
        names = "、".join(sorted(repos))
        raise ReadError(f"gh-resolved 設定指向不同的 repo（{names}）；{_OVERRIDE_HINT}")
    return repos.pop() if repos else None


def cwd_repo() -> str:
    chosen = _gh_default_repo()
    if chosen:
        return chosen
    has_upstream = _run(["git", "remote", "get-url", "upstream"]).returncode == 0
    return _canonical_repo("upstream" if has_upstream else "origin")


def _target_repo(repo: str | None) -> str:
    # `gh api` 的明確路徑不讀 GH_REPO，這裡要自己處理
    chosen = repo or os.environ.get("GH_REPO")
    return _check_repo(chosen) if chosen else cwd_repo()


def _pr_object(repo: str, number: int) -> tuple[dict[str, Any], str]:
    path = f"repos/{repo}/pulls/{number}"
    pr = _get(path, dict)
    url = pr.get("html_url")
    match = _URL_RE.fullmatch(url) if isinstance(url, str) else None
    if not isinstance(url, str) or not match or int(match.group(1)) != number:
        raise ReadError(f"PR 網址無效或編號不符（{path}）：{url!r}")
    return pr, url


def _current_branch() -> str:
    result = _run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = result.stdout.strip()
    # --quiet 下，detached HEAD 是 exit 1 且沒有訊息
    if result.returncode not in (0, 1):
        raise ReadError(f"無法取得目前分支：{result.stderr.strip()}；請用 --pr <n> 指定")
    if result.returncode != 0 or not branch:
        raise ReadError("目前不在任何分支上；請用 --pr <n> 指定")
    return branch


def _check_tracking(branch: str, default_branch: str) -> None:
    """分支追蹤的是別的遠端分支時，用本機名稱查詢可能選到另一個 PR。"""
    push_remote = _git_config("--get", f"branch.{branch}.pushRemote") or _git_config(
        "--get", "remote.pushDefault"
    )
    if push_remote is not None and push_remote != "origin":
        raise ReadError(f"分支 {branch} 推送到 {push_remote} 而不是 origin；請用 --pr <n> 指定")
    merge = _git_config("--get", f"branch.{branch}.merge")
    remote = _git_config("--get", f"branch.{branch}.remote")
    tracked = None if merge is None else merge.removeprefix("refs/heads/")
    shown = remote or "（未設定 remote）"
    # 沒有明講推送目的地時，branch.<b>.remote 就是 git 的推送目的地。
    # 例外：追蹤預設分支時的 upstream（fork 流程）與 `.`（追蹤本機分支）。
    if push_remote is None:
        allowed = {None, "origin"}
        if tracked == default_branch:
            allowed |= {"upstream", "."}
        if remote not in allowed:
            raise ReadError(f"分支 {branch} 的 remote 是 {shown}；請用 --pr <n> 指定")
    if tracked is None or tracked == default_branch:
        return
    if tracked != branch or remote != "origin":
        raise ReadError(f"分支 {branch} 追蹤的是 {shown} 的 {tracked}；請用 --pr <n> 指定")


def _default_branch(repo: str) -> str:
    default_branch = _get(f"repos/{repo}", dict).get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise ReadError(f"查詢失敗（repos/{repo}）：沒有 default_branch")
    return default_branch


def detect(repo: str | None) -> int:
    branch = _current_branch()
    target = _target_repo(repo)
    default_branch = _default_branch(target)
    _check_tracking(branch, default_branch)
    origin = _canonical_repo("origin")
    owner = origin.split("/")[0]
    head = quote(f"{owner}:{branch}", safe="")
    pulls = _get_all(f"repos/{target}/pulls?state=all&head={head}")
    open_pulls = [pr for pr in pulls if pr["state"] == "open"]
    # 預設分支上的歷史 PR 不代表目前的工作
    if not open_pulls:
        # fork 的預設分支可能和目標 repo 不同名
        defaults = {target: default_branch}
        if origin != target:
            defaults[origin] = _default_branch(origin)
        for repo_name, name in defaults.items():
            if branch == name:
                raise ReadError(
                    f"{branch} 是 {repo_name} 的預設分支且沒有 open PR；請用 --pr <n> 指定"
                )
    candidates = open_pulls or pulls
    if len(candidates) != 1:
        reason = "找不到" if not candidates else "無法判斷是哪一個"
        raise ReadError(f"{reason} {target} 上 {owner}:{branch} 的 PR；請用 --pr <n> 指定")
    return int(candidates[0]["number"])


def _commit(item: dict[str, Any]) -> dict[str, Any]:
    commit = item["commit"]
    headline, _, body = commit["message"].replace("\r", "").partition("\n")
    author = commit["author"] or {}
    return {
        "sha": item["sha"],
        "headline": headline,
        "body": body.strip("\n"),
        "authoredDate": author.get("date"),
        "author": author.get("name"),
    }


def context(repo: str, number: int) -> dict[str, Any]:
    pr, url = _pr_object(repo, number)
    for key, limit in _LIST_LIMITS:
        if pr[key] > limit:
            raise ReadError(f"PR 的 {key} 有 {pr[key]} 筆，超過 GitHub 可回傳的 {limit} 筆")
    if pr["state"] == "open":
        state = "OPEN"
    elif pr["state"] == "closed":
        state = "MERGED" if pr["merged"] else "CLOSED"
    else:
        raise ReadError(f"不認得的 PR 狀態：{pr['state']!r}")
    commits = _get_all(f"repos/{repo}/pulls/{number}/commits")
    files = _get_all(f"repos/{repo}/pulls/{number}/files")
    comments = _get_all(f"repos/{repo}/issues/{number}/comments")
    return {
        "url": url,
        "title": pr["title"],
        "body": pr["body"] or "",
        "state": state,
        "mergedAt": pr["merged_at"],
        "labels": [label["name"] for label in pr["labels"]],
        "additions": pr["additions"],
        "deletions": pr["deletions"],
        "commits": [_commit(item) for item in commits],
        "files": [item["filename"] for item in files],
        "reviewer_comments": [
            item["body"] or ""
            for item in comments
            if any(name in ((item["user"] or {}).get("login") or "") for name in _AI_REVIEWERS)
        ],
    }


def _positive(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise argparse.ArgumentTypeError("必須是正整數")
    return int(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="以 REST 讀取 PR 資料")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("detect").add_argument("--repo")
    commands.add_parser("cwd-repo")
    identity = commands.add_parser("identity")
    identity.add_argument("--pr", type=_positive, required=True)
    identity.add_argument("--repo")
    full = commands.add_parser("context")
    full.add_argument("--pr", type=_positive, required=True)
    full.add_argument("--repo", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "detect":
            output = f"PR_NUMBER={detect(args.repo)}"
        elif args.command == "cwd-repo":
            output = cwd_repo()
        elif args.command == "identity":
            output = _pr_object(_target_repo(args.repo), args.pr)[1]
        else:
            # 分行輸出：工具截斷輸出並另存檔案時，agent 才能分段讀完
            data = context(_check_repo(args.repo), args.pr)
            output = json.dumps(data, ensure_ascii=False, indent=2)
    except ReadError as e:
        print(f"[FAIL] {e}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:
        print(f"[FAIL] GitHub 回應缺少預期欄位：{e!r}", file=sys.stderr)
        return 1
    # 直接寫 UTF-8：C locale 下 print() 可能無法輸出中文
    sys.stdout.buffer.write((output + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
