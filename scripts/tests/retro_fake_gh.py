"""/pr-retro 測試共用的 fake ``gh``：只接受 ``gh api <REST 路徑>``。

GitHub 是唯一的假邊界。任何其他呼叫形式（``gh pr``、``gh repo view``、GraphQL、帶任何 flag）
都以非 0 結束並記為違規；``gh api`` 帶參數時預設改成 POST，所以 flag 一律拒絕。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

FAKE_SOURCE = r"""
import json, re, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
argv = sys.argv[1:]
state = json.loads((HERE / "gh-state.json").read_text(encoding="utf-8"))


def log(**entry):
    with (HERE / "gh-calls.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, **entry}) + "\n")


def violation(reason):
    log(violation=reason)
    print("fake gh: violation: " + reason, file=sys.stderr)
    sys.exit(97)


def not_found():
    print('{"message": "Not Found"}')
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)


if len(argv) != 2 or argv[0] != "api":
    violation("only `gh api <path>` is allowed")
target = argv[1]
if not target.startswith("repos/"):
    violation("not a REST repos path")
parts = urlsplit(target)
query = {k: v[0] for k, v in parse_qs(parts.query).items()}
log(path=parts.path, query=query)

fail = state["fail"].get(target)
if fail is not None:
    if fail == "garbage":
        print("<html>not json</html>")
        sys.exit(0)
    if fail == "network":
        print("error connecting to api.github.com", file=sys.stderr)
        sys.exit(1)
    print("gh: Server Error (HTTP %s)" % fail, file=sys.stderr)
    sys.exit(1)


def emit(value):
    print(json.dumps(value))
    sys.exit(0)


def page(items):
    if set(query) - {"per_page", "page", "state", "head"}:
        violation("unknown query parameter")
    size = min(int(query.get("per_page", "30")), 100)
    start = (int(query.get("page", "1")) - 1) * size
    emit(items[start : start + size])


repo_match = re.fullmatch(r"repos/([^/]+/[^/]+)(/.*)?", parts.path)
if not repo_match:
    violation("unregistered path")
name, rest = repo_match.group(1), repo_match.group(2) or ""
if not rest:
    if name not in state["repos"]:
        not_found()
    emit(
        {
            "full_name": state["repos"][name],
            "default_branch": state["default_branches"].get(name, "main"),
        }
    )

prs = state["prs"].get(name, [])
if rest == "/pulls":
    if query.get("state") != "all" or ":" not in query.get("head", ""):
        violation("pulls search needs state=all and head=owner:branch")
    page([pr["object"] for pr in prs if pr["head"] == query["head"]])

detail = re.fullmatch(r"/(pulls|issues)/(\d+)(/commits|/files|/comments)?", rest)
if not detail:
    violation("unregistered path")
kind, number, sub = detail.group(1), int(detail.group(2)), detail.group(3)
if (kind == "issues") != (sub == "/comments"):
    violation("unregistered path")
found = [pr for pr in prs if pr["object"]["number"] == number]
if not found:
    not_found()
if sub is None:
    emit(found[0]["object"])
page(found[0][sub[1:]])
"""


_DEFAULT = object()
AUTHOR = {"name": "Dev One", "email": "dev@example.invalid", "date": "2026-12-01T01:02:03Z"}


def commit_sha(index: int) -> str:
    return hashlib.sha1(str(index).encode(), usedforsecurity=False).hexdigest()


def read_violations(bindir: Path) -> list[dict[str, Any]]:
    log = bindir / "gh-calls.jsonl"
    if not log.exists():
        return []
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [call for call in calls if "violation" in call]


def make_pr(
    number: int,
    *,
    repo: str = "acme/widget",
    head: str = "acme:feat/x",
    state: str = "open",
    merged: bool = False,
    merged_at: str | None = None,
    url: object = _DEFAULT,
    commits: list[str] | None = None,
    files: list[str] | None = None,
    comments: list[tuple[str | None, str | None]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    commits = ["feat: page"] if commits is None else commits
    files = ["a.py"] if files is None else files
    comments = [] if comments is None else comments
    obj = {
        "number": number,
        "html_url": f"https://github.com/{repo}/pull/{number}" if url is _DEFAULT else url,
        "title": "Fix paging",
        "body": "說明",
        "state": state,
        "merged": merged,
        "merged_at": merged_at,
        "labels": [{"name": "bug"}],
        "additions": 12,
        "deletions": 3,
        "commits": len(commits),
        "changed_files": len(files),
        **extra,
    }
    return {
        "head": head,
        "object": obj,
        # 含換行的字串視為完整訊息，否則補上固定內文
        "commits": [
            {
                "sha": commit_sha(index),
                "commit": {
                    "message": text if "\n" in text else f"{text}\n\nbody",
                    "author": AUTHOR,
                },
            }
            for index, text in enumerate(commits)
        ],
        "files": [{"filename": path} for path in files],
        "comments": [
            {"user": None if who is None else {"login": who}, "body": body}
            for who, body in comments
        ],
    }


class FakeGh:
    """寫入 ``<bindir>/gh``；狀態存成 JSON，讓 subprocess 讀取。"""

    def __init__(self, bindir: Path) -> None:
        self.bindir = bindir
        bindir.mkdir(parents=True, exist_ok=True)
        path = bindir / "gh"
        path.write_text(f"#!{sys.executable}\n{FAKE_SOURCE}", encoding="utf-8")
        path.chmod(0o755)
        self.path = path
        self.repos: dict[str, str] = {"acme/widget": "acme/widget"}
        self.default_branches: dict[str, str] = {}
        self.prs: dict[str, list[dict[str, Any]]] = {}
        self.fail: dict[str, Any] = {}
        self.save()

    def save(self) -> None:
        (self.bindir / "gh-state.json").write_text(
            json.dumps(
                {
                    "repos": self.repos,
                    "default_branches": self.default_branches,
                    "prs": self.prs,
                    "fail": self.fail,
                }
            ),
            encoding="utf-8",
        )

    def add(self, pr: dict[str, Any], repo: str = "acme/widget") -> None:
        self.prs.setdefault(repo, []).append(pr)
        self.save()

    def calls(self) -> list[dict[str, Any]]:
        log = self.bindir / "gh-calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def violations(self) -> list[dict[str, Any]]:
        return read_violations(self.bindir)

    def requests(self) -> list[str]:
        return [call["argv"][1] for call in self.calls() if "path" in call]

    def reset_log(self) -> None:
        (self.bindir / "gh-calls.jsonl").unlink(missing_ok=True)
