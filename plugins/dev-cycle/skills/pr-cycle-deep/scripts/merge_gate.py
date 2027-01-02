#!/usr/bin/env python3
"""唯讀比對 PR、已發布的審查結果與各 worktree 的進度。"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path, PurePosixPath

from review_checkpoint import SHA, STEPS

PR_URL = re.compile(r"https://([\w.-]+(?::\d+)?)/([\w.-]+/[\w.-]+)/pull/(\d+)")
MARKER = re.compile(r"<!-- checkpoint-final:(\{.*\}) -->")
# 這些位置的檔案是 agent 會照著執行的指令，不當文件。
AGENT_DIRS = {"agents", "prompts", "skills", "commands", "hooks", ".claude", ".github"}
AGENT_FILES = {"skill.md", "claude.md", "agents.md", "gemini.md", "cmakelists.txt"}
IMAGES = {".png", ".gif", ".jpg", ".jpeg", ".svg", ".webp", ".bmp", ".avif", ".ico", ".tiff"}


def start_budget():
    """整個 CLI 或 Bash 呼叫共用時限，包括多筆合併與本機檔案讀取。"""

    def expired(*_):
        raise TimeoutError("合併檢查超過 40 秒")

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(40)


def ask(reason, head="<head sha>"):
    return True, f"{reason}\n請確認審查已完成，合併時建議加上 --match-head-commit {head}。"


def run(cwd, *args):
    try:
        result = subprocess.run(  # nosec B603
            list(args),
            cwd=cwd,
            capture_output=True,
            timeout=10,
            env={**os.environ, "LC_ALL": "C", "GH_PROMPT_DISABLED": "1"},
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{args[0]} 查詢逾時") from exc
    if result.returncode:
        if args[0] == "git" and result.stderr.startswith(b"fatal: not a git repository ("):
            return None
        raise RuntimeError(f"{args[0]} {args[1]} 失敗（結束碼 {result.returncode}）")
    return result.stdout.decode("utf-8")


def pages(raw):
    # gh --paginate 可輸出相鄰的 JSON 陣列，每頁也可能跨行。
    decoder = json.JSONDecoder()
    rows = []
    index = 0
    while True:
        page, index = decoder.raw_decode(raw, index)
        if not isinstance(page, list):
            raise ValueError("分頁資料格式錯誤")
        rows.extend(page)
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index == len(raw):
            return rows


def valid_round(value):
    return type(value) is int and value in (1, 2)


def other_pr(path, number):
    """舊版自由格式或壞掉的 state.md，若明寫是別的 PR 就略過。"""
    try:
        text = path.read_text(encoding="utf-8")
    except TimeoutError:
        raise
    except (OSError, ValueError):
        return False
    found = re.search(r'(?m)(?:^|[{,])\s*"?pr"?:\s*(\d+)\b', text)
    return bool(found) and int(found[1]) != number


def local_reviews(cwd, url, number, head):
    """回傳 (要詢問的原因, 人類複查認證過目前 head 的 mob_head)。"""
    reasons, certified = [], set()
    listing = run(cwd, "git", "-C", str(cwd), "worktree", "list", "--porcelain", "-z")
    if listing is None:
        return reasons, certified
    if not listing.startswith("worktree ") or not listing.endswith("\0"):
        raise ValueError("git worktree 清單不完整")
    for record in listing.split("\0"):
        if not record.startswith("worktree "):
            continue
        path = Path(record[9:]) / ".pr-review/state.md"
        try:
            state = json.loads(path.read_bytes())
            if not isinstance(state, dict) or not PR_URL.fullmatch(state.get("pr_url") or ""):
                raise ValueError("缺少 PR 網址")
            if state["pr_url"] != url:
                continue
            step, rounds = state.get("next"), state.get("review_round")
            if step not in STEPS or not valid_round(rounds):
                raise ValueError("輪次或步驟錯誤")
            index = STEPS.index(step)
            if index < STEPS.index("Step 5c"):
                reasons.append(f"第 {rounds} 輪審查仍在 {step}，尚未發布結果。")
            elif state.get("blocking") is True and index < STEPS.index("Step 8"):
                reasons.append(f"第 {rounds} 輪審查有必修項目，還沒修完並通過複查（{step}）。")
            # pass 2 的 human-review 不會再發 checkpoint-final，紀錄只在 state 裡。
            reviews = state.get("human_reviews")
            if (
                rounds == 2
                and index >= STEPS.index("Step 8")
                and state.get("blocking") is False
                and isinstance(reviews, list)
                and reviews
                and isinstance(reviews[-1], dict)
                and reviews[-1].get("head") == head
            ):
                certified.add(reviews[-1].get("mob_head"))
        except FileNotFoundError:
            if path.is_symlink():
                reasons.append(f"無法讀取 {path}")
        except TimeoutError:
            raise
        except (OSError, ValueError, TypeError):
            if not other_pr(path, number):
                reasons.append(f"無法讀取或已損毀：{path}")
    return reasons, certified


def checkpoint(body, url):
    match = MARKER.fullmatch((body or "").partition("\n")[0].removesuffix("\r"))
    if not match:
        return None
    try:
        data = json.loads(match[1])
    except json.JSONDecodeError:
        return None
    head = data.get("head")
    if (
        data.get("pr_url") == url
        and valid_round(data.get("review_round"))
        and isinstance(head, str)
        and SHA.fullmatch(head)
    ):
        return head
    return None


def latest(api, number, url):
    rows = api(f"issues/{number}/comments", True) + api(f"pulls/{number}/reviews", True)
    login = None
    trusted = []
    ignored = False
    for row in rows:
        head = checkpoint(row["body"], url)
        if not head:
            continue
        if row.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR"):
            author = (row.get("user") or {}).get("login")
            if author and login is None:
                login = api("user")["login"]
                if not login:
                    raise ValueError("無法辨識 gh 使用者")
            if not author or author.lower() != login.lower():
                ignored = True
                continue
        # REST reviews 使用 submitted_at，issue comments 使用 created_at。
        date = row.get("created_at") or row["submitted_at"]
        if not isinstance(date, str) or not date:
            raise ValueError("缺少審查時間")
        trusted.append((date, head))
    newest = max(trusted, key=lambda pair: pair[0])[1] if trusted else None
    return newest, "已忽略非信任作者的審查紀錄。" if ignored else ""


def documentation(name):
    path = PurePosixPath(name.lower())
    if (
        AGENT_DIRS.intersection(path.parts[:-1])
        or path.name in AGENT_FILES
        or path.match("requirements*.txt")
    ):
        return False
    return path.suffix in {".md", ".rst", ".adoc"} or (
        "docs" in path.parts[:-1] and path.suffix in IMAGES | {".txt"}
    )


def clean(text):
    return "".join(c for c in text.partition("\n")[0] if c.isprintable())[:100]


def merge_paths(cwd, sha, parents):
    """合併提交與自動合併結果不同的檔案；本機算不出回 None。不寫入該 repo 的物件庫。"""
    if len(parents) != 2 or not all(SHA.fullmatch(p) for p in [sha, *parents]):
        return None
    common = run(cwd, "git", "-C", str(cwd), "rev-parse", "--git-common-dir")
    if common is None:
        return None
    with tempfile.TemporaryDirectory() as objects:
        env = {
            **os.environ,
            "GIT_OBJECT_DIRECTORY": objects,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(Path(cwd, common.strip(), "objects").resolve()),
        }

        def git(*args):
            return subprocess.run(  # nosec B603 B607
                ["git", "-C", str(cwd), *args], capture_output=True, timeout=10, env=env
            )

        # 結束碼 1 代表有衝突，仍會輸出 tree 與衝突檔名。
        merged = git("merge-tree", "--write-tree", "-z", "--name-only", "--no-messages", *parents)
        if merged.returncode not in (0, 1):
            return None
        tree, *conflicts = merged.stdout.decode().rstrip("\0").split("\0")
        diff = git("diff-tree", "-r", "-z", "--name-only", "--no-renames", tree, sha)
        if diff.returncode:
            return None
        return sorted({*conflicts, *diff.stdout.decode().split("\0")} - {""})


def changes(cwd, api, number, base, head):
    diff = api(f"compare/{base}...{head}")
    if diff["status"] != "ahead":
        return "提交歷史可能已改寫，無法沿用審查結果。"
    commits = diff["commits"]
    if (
        not isinstance(commits, list)
        or diff["total_commits"] != len(commits)
        or head not in {item["sha"] for item in commits}
    ):
        return "提交比對資料不完整。"
    pr = api(f"pulls/{number}/commits", True)
    shas = {item["sha"] for item in pr}
    if len(pr) >= 250 or head not in shas:
        return "PR 提交清單可能不完整，無法判斷審查範圍。"
    listing = []
    for item in commits:
        sha = item["sha"]
        if not SHA.fullmatch(sha) or not isinstance(item["parents"], list):
            raise ValueError("提交資料格式錯誤")
        if sha not in shas:
            continue
        merge = len(item["parents"]) >= 2
        files = None if merge else api(f"commits/{sha}").get("files")
        if merge:
            resolved = merge_paths(cwd, sha, [p["sha"] for p in item["parents"]])
            if resolved is None:
                paths = ["合併提交的解衝突內容無法在本機確認"]
            else:
                paths = [clean(name) for name in resolved if not documentation(name)]
        elif not files or len(files) >= 300:
            paths = ["檔案清單不完整"]
        else:
            paths = []
            for file in files:
                names = [file["filename"]]
                if file.get("previous_filename") is not None:
                    names.append(file["previous_filename"])
                paths.extend(clean(name) for name in names if not documentation(name))
        if paths:
            subject = clean(item["commit"]["message"])
            listing.append(f"{sha[:7]} {subject}（{'、'.join(paths[:3])}）")
    if not listing:
        return ""
    more = [f"另有 {len(listing) - 5} 筆未列出。"] if len(listing) > 5 else []
    return "\n".join([f"審查版本 {base[:7]} 之後有未確認的變更：", *listing[:5], *more])


def check(cwd, selector=None, repo=None):
    head = "<head sha>"
    try:
        args = ["gh", "pr", "view"]
        if selector:
            args.append(selector)
        if repo:
            args.extend(["-R", repo])
        pr = json.loads(run(cwd, *args, "--json", "number,url,state,headRefOid"))
        if pr["state"] in ("CLOSED", "MERGED"):
            return False, ""
        url, number = pr["url"], pr["number"]
        match = PR_URL.fullmatch(url)
        if (
            pr["state"] != "OPEN"
            or not match
            or match[3] != str(number)
            or not SHA.fullmatch(pr["headRefOid"])
        ):
            raise ValueError("PR 資料格式錯誤")
        head = pr["headRefOid"]
        host = [] if match[1] == "github.com" else ["--hostname", match[1]]

        def api(resource, paginate=False):
            endpoint = "user" if resource == "user" else f"repos/{match[2]}/{resource}"
            flags = ["--paginate"] if paginate else []
            raw = run(cwd, "gh", "api", endpoint, *flags, *host).strip()
            return pages(raw) if paginate else json.loads(raw)

        reasons, certified = local_reviews(cwd, url, number, head)
        base, hint = latest(api, number, url)
        if not base:
            hint += "查無可信的審查紀錄。"
        elif base != head and base not in certified:
            reasons.append(changes(cwd, api, number, base, head))
        if any(reasons):
            return ask(f"PR #{number} " + "\n".join(filter(None, [*reasons, hint])), head)
        return False, hint
    except TimeoutError:
        raise
    except Exception as exc:
        return ask(f"合併檢查失敗（{type(exc).__name__}）：{clean(str(exc))}", head)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("selector", nargs="?")
    parser.add_argument("-R", "--repo")
    args = parser.parse_args()
    start_budget()
    try:
        decision, message = check(Path.cwd(), args.selector, args.repo)
    except TimeoutError as exc:
        decision, message = ask(str(exc))
    if message:
        print(message)
    return int(decision)


if __name__ == "__main__":
    sys.exit(main())
