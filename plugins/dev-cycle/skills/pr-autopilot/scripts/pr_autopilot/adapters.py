"""真實環境的 adapter：gh、git、檔案式 agent 交接、reviewer 子行程、clean-wt、mycelium。

這些指令是固定且經過審視的集合。``guard.GuardedShell`` 是給「要執行任意字串指令」的呼叫端用的
守衛元件，目前沒有任何呼叫端接線。
adapter 自己建立、自己負責清理的暫存物（follow-up 的暫時 worktree）不需要核准。
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .ports import (
    AgentResultError,
    CheckRun,
    ChecksSnapshot,
    CleanupError,
    CleanupReport,
    CleanupResult,
    Comment,
    FollowupConflict,
    GhDataError,
    GhError,
    HeadMovedError,
    Issue,
    JobStatus,
    LabelMissing,
    ManualMergeOnly,
    PRView,
    RetroUnavailable,
    Shell,
    ShellResult,
    WorkRequest,
    WorkResult,
    WorktreeRemoval,
)

__all__ = [
    "CleanWtCleaner",
    "CleanupError",
    "CommandReviewers",
    "FileAgentWork",
    "FileHandover",
    "FollowupConflict",
    "GhCli",
    "GhMerger",
    "GitCli",
    "HeadMovedError",
    "LabelMissing",
    "ManualMergeOnly",
    "ManualMerger",
    "MyceliumRetroStore",
    "RetroUnavailable",
    "SubprocessShell",
    "SystemClock",
]

_PR_FIELDS = (
    "number,state,headRefOid,headRefName,baseRefName,isDraft,"
    "mergeStateStatus,mergeCommit,url,mergedAt,headRepositoryOwner"
)
_CHECK_FIELDS = "name,state,bucket,link,workflow,startedAt,completedAt"
_RUN_FIELDS = "databaseId,name,status,conclusion,headSha,workflowName"
_SAFE_NAME = re.compile(r"[A-Za-z0-9._-]+")
_CHECK_BUCKETS = frozenset({"pass", "fail", "pending", "skipping", "cancel"})


class SystemClock:
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class SubprocessShell:
    """以 list argv 執行（永不使用 shell=True），一律帶 timeout。"""

    def run(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout: float = 60.0,
        input: str | None = None,  # noqa: A002
    ) -> ShellResult:
        try:
            proc = subprocess.run(  # nosec B603
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                input=input,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ShellResult(returncode=124, stdout="", stderr=f"timed out after {timeout:.0f}s")
        return ShellResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _decode_concatenated_json(text: str) -> list[Any]:
    """``gh api --paginate`` 會把每一頁的 JSON array 直接串在一起。"""
    decoder = json.JSONDecoder()
    items: list[Any] = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        value, end = decoder.raw_decode(text, pos)
        items.extend(value if isinstance(value, list) else [value])
        pos = end
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return items


# ====================================================================== gh


def _typed_gh_errors(cls: type) -> type:
    """gh 輸出格式不符（缺欄位、型別錯、非 JSON）一律轉 GhError，讓 runner 停在 blocked。"""

    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def inner(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                raise GhDataError(f"gh {fn.__name__} 的輸出格式不符：{exc!r}") from exc

        return inner

    for name, attr in list(vars(cls).items()):
        if not name.startswith("_") and inspect.isfunction(attr):
            setattr(cls, name, wrap(attr))
    return cls


@_typed_gh_errors
class GhCli:
    def __init__(
        self,
        shell: Shell,
        *,
        repo: str | None,
        cwd: Path | None = None,
        head_owner: str | None = None,
        base: str | None = None,
    ) -> None:
        """``head_owner``／``base`` 讓 ``find_pr_by_head`` 只認「我們推到的那個 repo、打向這個
        base」的 PR：``gh pr list --head`` 只比對分支名，fork 的同名分支也會命中。"""
        self.shell = shell
        self.repo = repo
        self.cwd = str(cwd) if cwd is not None else None
        self.head_owner = head_owner
        self.base = base
        self._viewer: str | None = None

    # -- 低階
    def _run(self, args: list[str], *, input: str | None = None) -> ShellResult:  # noqa: A002
        try:
            return self.shell.run(["gh", *args], cwd=self.cwd, input=input)
        except FileNotFoundError as exc:
            raise GhError(
                "找不到 gh 指令；請先安裝並登入 gh", stderr=str(exc), returncode=127
            ) from exc

    def _ok(self, args: list[str], *, input: str | None = None) -> str:  # noqa: A002
        result = self._run(args, input=input)
        if result.returncode != 0:
            raise GhError(
                f"gh {' '.join(args[:3])} 失敗",
                stderr=(result.stderr or result.stdout).strip(),
                returncode=result.returncode,
            )
        return result.stdout

    def _repo_flag(self) -> list[str]:
        return ["--repo", self.repo] if self.repo else []

    def _api_path(self, tail: str) -> str:
        if not self.repo:
            raise ValueError("gh api 需要明確的 repo（owner/name）")
        return f"repos/{self.repo}/{tail}"

    @staticmethod
    def _json(text: str, what: str) -> Any:
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise GhDataError(
                f"gh {what} 輸出格式錯誤（malformed JSON）", stderr=text[:200]
            ) from exc

    @staticmethod
    def _rows(data: Any, what: str, **required: type) -> list[dict[str, Any]]:
        """清單裡**每一列**都要有指定型別的非空欄位；丟掉壞列會讓失敗的 check 消失而判綠。"""
        if not isinstance(data, list):
            raise GhDataError(
                f"gh {what} 輸出格式錯誤（malformed：不是 list）", stderr=str(data)[:200]
            )
        for row in data:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(key), kind) and row.get(key) != ""
                for key, kind in required.items()
            ):
                raise GhDataError(
                    f"gh {what} 輸出格式錯誤（malformed：資料列缺少欄位或型別不符）",
                    stderr=str(row)[:200],
                )
        return data

    @staticmethod
    def _to_view(data: Any) -> PRView:
        needed = ("number", "state", "headRefOid", "headRefName", "baseRefName")
        if not isinstance(data, dict) or any(k not in data for k in needed):
            raise GhDataError(
                "gh pr 輸出格式錯誤（malformed：缺少必要欄位）", stderr=str(data)[:200]
            )
        merge = data.get("mergeCommit")
        return PRView(
            number=int(data["number"]),
            state=str(data["state"]),
            head_sha=str(data["headRefOid"]),
            head_ref=str(data["headRefName"]),
            base_ref=str(data["baseRefName"]),
            is_draft=bool(data.get("isDraft", False)),
            merge_state=str(data.get("mergeStateStatus") or "UNKNOWN"),
            merge_commit=str(merge["oid"])
            if isinstance(merge, dict) and merge.get("oid")
            else None,
            url=str(data.get("url", "")),
            merged_at=data.get("mergedAt") or None,
            head_owner=(
                str(owner["login"])
                if isinstance(owner := data.get("headRepositoryOwner"), dict) and owner.get("login")
                else None
            ),
        )

    # -- PR
    def view_pr(self, pr: int) -> PRView:
        out = self._ok(["pr", "view", str(pr), "--json", _PR_FIELDS, *self._repo_flag()])
        return self._to_view(self._json(out, "pr view"))

    def find_pr_by_head(self, branch: str) -> PRView | None:
        out = self._ok(
            [
                "pr", "list", "--head", branch, "--state", "all",
                "--json", _PR_FIELDS, "--limit", "20", *self._repo_flag(),
            ]
        )  # fmt: skip
        data = self._json(out, "pr list")
        if not isinstance(data, list):
            raise GhDataError("gh pr list 輸出格式錯誤（malformed：不是 list）")
        views = [self._to_view(d) for d in data]
        if self.base is not None:
            views = [v for v in views if v.base_ref == self.base]
        # 已關閉未 merge 的 PR 不認領：後續的 label、留言與 merge 不可落到它上面
        views = [v for v in views if v.state != "CLOSED"]
        if self.head_owner is None:
            if views:
                # 回 None 會讓呼叫端以為沒有 PR 而另開一張；owner 不明是環境問題，要講出來
                raise GhDataError(
                    f"無法確認 head repository owner（讀不到 origin 的 owner），"
                    f"不認領分支 {branch} 的任何 PR"
                )
            return None
        # head repository 被刪掉（owner 未知）時也不採信：寧可當成「沒有」也不要認錯 PR
        views = [v for v in views if v.head_owner == self.head_owner]
        opens = [v for v in views if v.state == "OPEN"]
        if len(opens) > 1:
            numbers = ", ".join(f"#{v.number}" for v in opens)
            raise GhDataError(f"分支 {branch} 有多個 open PR（ambiguous）：{numbers}")
        if opens:
            return opens[0]
        return max(views, key=lambda v: v.number) if views else None

    def create_pr(self, *, branch: str, base: str, title: str, body: str) -> PRView:
        with _temp_text_file(body) as body_path:
            out = self._ok(
                [
                    "pr", "create", "--head", branch, "--base", base,
                    "--title", title, "--body-file", body_path, *self._repo_flag(),
                ]
            )  # fmt: skip
        match = re.search(r"/pull/(\d+)", out)
        if not match:
            raise GhDataError("gh pr create 沒有回傳 PR 網址", stderr=out[:200])
        return self.view_pr(int(match.group(1)))

    def checks(self, pr: int, head_sha: str) -> ChecksSnapshot:
        """讀 checks 並綁定 head SHA：前後各 re-fetch 一次 PR，head 變了就拒絕。"""
        before = self.view_pr(pr)
        if before.head_sha != head_sha:
            raise HeadMovedError(head_sha, before.head_sha)
        result = self._run(["pr", "checks", str(pr), "--json", _CHECK_FIELDS, *self._repo_flag()])
        rows = self._parse_checks(result)
        after = self.view_pr(pr)
        if after.head_sha != head_sha:
            raise HeadMovedError(head_sha, after.head_sha)
        run_ids: tuple[str, ...] = ()
        if rows:
            run_ids = self._run_ids(head_sha)
        checks = tuple(
            CheckRun(name=str(r["name"]), bucket=str(r["bucket"]), run_id=_run_id_from(r))
            for r in rows
        )
        return ChecksSnapshot(head_sha=head_sha, checks=checks, run_ids=run_ids)

    def _parse_checks(self, result: ShellResult) -> list[dict[str, Any]]:
        # gh pr checks 在「尚無 check」與「PR 不存在」時都是 exit 1（實測 gh 2.105.0），
        # 只能靠 stderr 區分；有 JSON 時（exit 0／1／8）一律以 JSON 為準。
        if result.stdout.strip().startswith("["):
            data = self._json(result.stdout, "pr checks")
            rows = self._rows(data, "pr checks", name=str, bucket=str)
            unknown = sorted({r["bucket"] for r in rows} - _CHECK_BUCKETS)
            if unknown:
                raise GhDataError(
                    "gh pr checks 輸出格式錯誤（malformed：不認得的 bucket）",
                    stderr=", ".join(unknown),
                )
            return rows
        if result.returncode == 1 and "no checks reported" in result.stderr:
            return []
        raise GhError(
            "gh pr checks 失敗",
            stderr=(result.stderr or result.stdout).strip(),
            returncode=result.returncode,
        )

    def _run_ids(self, head_sha: str) -> tuple[str, ...]:
        out = self._ok(
            ["run", "list", "--commit", head_sha, "--json", _RUN_FIELDS, "--limit", "50",
             *self._repo_flag()]
        )  # fmt: skip
        data = self._rows(self._json(out, "run list"), "run list", databaseId=int, headSha=str)
        return tuple(str(r["databaseId"]) for r in data if r["headSha"] == head_sha)

    # -- comments / issues
    def list_comments(self, pr: int) -> list[Comment]:
        out = self._ok(["api", "--paginate", self._api_path(f"issues/{pr}/comments")])
        return [
            Comment(
                id=str(c["id"]),
                body=str(c.get("body") or ""),
                author=str((c.get("user") or {}).get("login", "")),
            )
            for c in _decode_concatenated_json(out)
        ]

    def viewer_login(self) -> str | None:
        """目前登入的 gh 帳號（只讀一次）。讀不到就報錯：無法驗證作者時不能當成『不驗證』。"""
        if self._viewer is None:
            data = self._json(self._ok(["api", "user"]), "api user")
            login = data.get("login") if isinstance(data, dict) else None
            if not login:
                raise GhDataError("gh api user 沒有回傳 login（malformed）")
            self._viewer = str(login)
        return self._viewer

    def post_comment(self, pr: int, body: str) -> str:
        out = self._ok(
            ["api", "--method", "POST", self._api_path(f"issues/{pr}/comments"), "--input", "-"],
            input=json.dumps({"body": body}),
        )
        data = self._json(out, "api comments")
        if not isinstance(data, dict) or "id" not in data:
            raise GhDataError("留言回應缺少 id（malformed）", stderr=out[:200])
        return str(data["id"])

    def list_issues(self, since: str | None = None) -> list[Issue]:
        path = self._api_path("issues?state=all&per_page=100&sort=created&direction=desc")
        if since:
            path += f"&since={since}"
        out = self._ok(["api", "--paginate", path])
        return [
            Issue(
                number=int(i["number"]),
                title=str(i.get("title", "")),
                body=str(i.get("body") or ""),
                author=str((i.get("user") or {}).get("login", "")),
            )
            for i in self._rows(_decode_concatenated_json(out), "api issues", number=int)
            if "pull_request" not in i
        ]

    def create_issue(self, *, title: str, body: str, labels: tuple[str, ...]) -> int:
        label_args = [arg for label in labels for arg in ("--label", label)]
        with _temp_text_file(body) as body_path:
            out = self._ok(
                ["issue", "create", "--title", title, "--body-file", body_path, *label_args,
                 *self._repo_flag()]
            )  # fmt: skip
        match = re.search(r"/issues/(\d+)", out)
        if not match:
            raise GhDataError("gh issue create 沒有回傳 issue 網址", stderr=out[:200])
        return int(match.group(1))

    # -- labels（沿用 review-label.sh 的做法：label list → edit → 回讀）
    def _pr_labels(self, pr: int) -> set[str]:
        out = self._ok(["pr", "view", str(pr), "--json", "labels", *self._repo_flag()])
        data = self._json(out, "pr view labels")
        if not isinstance(data, dict):
            raise GhDataError("gh pr view labels 輸出格式錯誤（malformed）", stderr=out[:200])
        rows = self._rows(data.get("labels"), "pr view labels", name=str)
        return {d["name"] for d in rows}

    def set_label(self, pr: int, label: str, present: bool) -> None:
        if present:
            out = self._ok(
                ["label", "list", "--search", label, "--limit", "100", "--json", "name",
                 *self._repo_flag()]
            )  # fmt: skip
            # 搜尋不到 label 時 gh exit 0 但輸出 0 bytes，不是 `[]`（gh 2.108.0，issue #710）。
            # 只在這裡處理：pr list／run list 沒有結果時會印 `[]`，空輸出仍是異常。
            data = self._json(out, "label list") if out != "" else []
            rows = self._rows(data, "label list", name=str)
            if label not in {d["name"] for d in rows}:
                raise LabelMissing(label)
        elif label not in self._pr_labels(pr):
            return  # 本來就不在 PR 上（含 repo 沒定義）：不呼叫 edit
        flag = "--add-label" if present else "--remove-label"
        self._ok(["pr", "edit", str(pr), flag, label, *self._repo_flag()])
        if (label in self._pr_labels(pr)) != present:
            raise GhDataError(f"label {label} 回讀（read-back）狀態不符：預期 present={present}")


def _run_id_from(row: dict[str, Any]) -> str | None:
    match = re.search(r"/actions/runs/(\d+)", str(row.get("link", "")))
    return match.group(1) if match else None


@contextlib.contextmanager
def _temp_text_file(text: str):  # type: ignore[no-untyped-def]
    fd, raw = tempfile.mkstemp(suffix=".md", prefix="pr-autopilot-")
    path = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        yield str(path)
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


# ===================================================================== git


class GitCli:
    def __init__(
        self, shell: Shell, *, cwd: Path, base: str = "main", remote: str = "origin"
    ) -> None:
        self.shell = shell
        self.cwd = Path(cwd)
        self.base = base
        self.remote = remote

    def _run(self, args: list[str], *, input: str | None = None) -> ShellResult:  # noqa: A002
        return self.shell.run(["git", *args], cwd=str(self.cwd), input=input)

    def _ok(self, args: list[str], *, input: str | None = None) -> str:  # noqa: A002
        result = self._run(args, input=input)
        if result.returncode != 0:
            raise GhError(
                f"git {args[0]} 失敗", stderr=result.stderr.strip(), returncode=result.returncode
            )
        return result.stdout

    def current_branch(self) -> str:
        result = self._run(["symbolic-ref", "--quiet", "--short", "HEAD"])
        if result.returncode != 0 or not result.stdout.strip():
            raise RuntimeError("目前是 detached HEAD，不在任何分支上；不得從這裡推送修復")
        return result.stdout.strip()

    def head(self) -> str:
        return self._ok(["rev-parse", "HEAD"]).strip()

    def is_clean(self) -> bool:
        # 明確帶 --untracked-files=all，覆寫使用者的 status.showUntrackedFiles 設定
        return not self._ok(["status", "--porcelain", "--untracked-files=all"]).strip()

    def fetch(self) -> None:
        self._ok(["fetch", self.remote])

    def remote_branch_sha(self, branch: str) -> str | None:
        out = self._ok(["ls-remote", self.remote, f"refs/heads/{branch}"]).strip()
        return out.split()[0] if out else None

    def push(self, branch: str) -> None:
        if branch in (self.base, "main", "master"):
            raise ValueError(f"拒絕推送 base 分支 {branch}（autopilot 只推 PR 分支）")
        # 一律 explicit refspec：從 origin/main 建的分支會 track origin/main，
        # push.default=upstream 下一般 push 會直推 main。
        self._ok(["push", self.remote, f"{branch}:{branch}"])

    def commits_ahead(self, base: str) -> int:
        return int(self._ok(["rev-list", "--count", f"{self.remote}/{base}..HEAD"]).strip())

    def changed_paths(self, base: str, head: str) -> list[str]:
        return self._names([f"{self.remote}/{base}...{head}", "--"])

    def diff_paths(self, since_ref: str, until_ref: str) -> list[str]:
        return self._names([since_ref, until_ref])

    def _names(self, args: list[str]) -> list[str]:
        # 一律 -z：預設的 core.quotePath 會把非 ASCII 路徑加引號並轉義，副檔名比對與搬檔都會漏掉
        out = self._ok(["diff", "--name-only", "-z", *args])
        return [path for path in out.split("\0") if path]

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        result = self._run(["merge-base", "--is-ancestor", ancestor, descendant])
        if result.returncode in (0, 1):
            return result.returncode == 0
        raise GhError(
            "git merge-base 失敗", stderr=result.stderr.strip(), returncode=result.returncode
        )

    def local_branch_sha(self, name: str) -> str | None:
        result = self._run(["rev-parse", "--verify", "--quiet", f"refs/heads/{name}"])
        return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None

    def _common_dir(self) -> Path:
        raw = self._ok(["rev-parse", "--git-common-dir"]).strip()
        return (self.cwd / raw).resolve()

    def _identity_args(self) -> list[str]:
        if self._run(["config", "user.email"]).stdout.strip():
            return []
        return [
            "-c",
            "user.name=pr-autopilot",
            "-c",
            "user.email=pr-autopilot@users.noreply.github.com",
        ]

    @staticmethod
    def _followup_marker(since_ref: str, source_ref: str) -> str:
        return f"搬移 {since_ref[:12]}..{source_ref[:12]}"

    def followup_branch_sha(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str
    ) -> str | None:
        """已完整建好本次 follow-up 的分支回傳其 SHA；不存在回 None。

        分支 ref 是「commit 完成後」才建立的，但仍要確認它領先 base 且含本次的搬移標記：
        不認領空分支，也不認領別人留下的同名分支。
        """
        sha = self.local_branch_sha(name)
        if sha is None:
            return None
        messages = self._ok(["log", "--format=%B", f"{from_ref}..{sha}"])
        if self._followup_marker(since_ref, source_ref) not in messages:
            raise FollowupConflict(
                f"本機已有同名分支 {name}，但不是本次 follow-up 產生的；請改名或刪除後重跑"
            )
        return sha

    def create_followup_branch(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str, paths: list[str]
    ) -> str:
        """從最新的 ``origin/<base>`` 建分支，只搬「修復差異」（since_ref..source_ref）。

        不用 ``git checkout <ref> -- <path>``：squash merge 之後再整檔還原，會把 base 之後的新
        改動蓋掉。這裡把差異當 patch 以 3-way 套到 base；套不上就拒絕（FollowupConflict），
        不留下半成品。以獨立 worktree 操作，絕不動目前的 checkout。
        """
        if from_ref != f"{self.remote}/{self.base}":
            raise ValueError(f"follow-up 必須從 {self.remote}/{self.base} 建立，收到 {from_ref!r}")
        existing = self.followup_branch_sha(
            name=name, from_ref=from_ref, source_ref=source_ref, since_ref=since_ref
        )
        if existing:
            return existing
        patch = self._ok(["diff", "--binary", since_ref, source_ref, "--", *paths])
        if not patch.strip():
            raise ValueError("沒有可搬移的修復差異")
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
        worktree = self._common_dir() / "pr-autopilot" / "worktrees" / slug
        worktree.parent.mkdir(parents=True, exist_ok=True)
        # 上次在建立分支前被殺留下的暫存 worktree：內容可由 patch 重建，且位於本工具自己的目錄
        self._run(["worktree", "remove", "--force", "--force", str(worktree)])
        if worktree.exists():
            shutil.rmtree(worktree)
        self._ok(["worktree", "add", "--force", "--force", "--detach", str(worktree), from_ref])
        try:
            applied = self.shell.run(
                ["git", "apply", "--3way", "--index"], cwd=str(worktree), input=patch
            )
            if applied.returncode != 0:
                raise FollowupConflict(
                    f"修復差異無法乾淨套用到 {from_ref}（檔案：{', '.join(paths)}）："
                    f"{applied.stderr.strip()[:300]}"
                )
            self._wt(
                worktree,
                [
                    *self._identity_args(), "commit", "-m",
                    f"fix: follow-up of review findings\n\n由 pr-autopilot "
                    f"{self._followup_marker(since_ref, source_ref)} 的修復差異。",
                ],
            )  # fmt: skip
            sha = self._wt(worktree, ["rev-parse", "HEAD"]).strip()
            # 分支最後才建立：ref 一旦存在就代表 commit 已完成，probe 才可信。在主 repo 建 ref，
            # 暫時 worktree 全程 detached，不會占住分支
            self._ok(["branch", name, sha])
            return sha
        finally:
            # 只清理「這次呼叫剛建立」的暫時 worktree；移除失敗或中途被殺只留下 detached worktree，
            # 不占住分支（分支尚未建立時，下次呼叫會再清）
            self._run(["worktree", "remove", "--force", str(worktree)])

    def _wt(self, worktree: Path, args: list[str]) -> str:
        result = self.shell.run(["git", *args], cwd=str(worktree))
        if result.returncode != 0:
            raise GhError(
                f"git {args[-1] if args[0] == '-c' else args[0]} 失敗", stderr=result.stderr.strip()
            )
        return result.stdout


# ======================================================== agent 檔案式交接


class FileAgentWork:
    """LLM 判斷的步驟（實作、修復、彙整、retro）以檔案交接：submit 寫請求，agent 寫結果。"""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def _stem(self, key: str) -> Path:
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", key).strip("-.")[:60] or "work"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
        return self.directory / f"{slug}-{digest}"

    def submit(self, request: WorkRequest) -> str:
        stem = self._stem(request.key)
        request_file = stem.with_name(stem.name + ".request.json")
        body = json.dumps(
            {"kind": request.kind, "key": request.key, "payload": request.payload},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        if request_file.exists():
            if request_file.read_text(encoding="utf-8") != body:
                raise ValueError(f"key {request.key!r} 已存在但內容不同；拒絕覆寫")
            return request.key
        result_file = stem.with_name(stem.name + ".result.json")
        _write_atomic(
            stem.with_name(stem.name + ".md"),
            "\n".join(
                [
                    f"# autopilot 交辦：{request.kind}",
                    "",
                    f"- key：`{request.key}`",
                    "",
                    "## 請求內容",
                    "",
                    "```json",
                    json.dumps(request.payload, ensure_ascii=False, indent=2, sort_keys=True),
                    "```",
                    "",
                    "## 完成後",
                    "",
                    f"把結果寫到 `{result_file}`，格式：",
                    "",
                    '`{"ok": true, "payload": {...}}`',
                    "失敗時 `ok` 為 false，並在 payload 說明原因。",
                    "",
                ]
            ),
        )
        _write_atomic(request_file, body)  # 最後才寫 request：它是「已交辦」的標記
        return request.key

    def collect(self, key: str) -> WorkResult | None:
        stem = self._stem(key)
        result_file = stem.with_name(stem.name + ".result.json")
        try:
            raw = result_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError as exc:
            raise AgentResultError(f"result 檔案不是 UTF-8：{result_file}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AgentResultError(f"result 檔案不是合法 JSON：{result_file}") from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("ok"), bool)
            or not isinstance(data.get("payload"), dict)
        ):
            raise AgentResultError(
                f'result 格式無效（需要 {{"ok": bool, "payload": object}}）：{result_file}'
            )
        return WorkResult(ok=data["ok"], payload=data["payload"])


# ================================================================== merge


class ManualMerger:
    """預設：autopilot 不執行 merge，只印出人類要執行的指令並觀察結果。

    runner 的 subprocess 不經過 PreToolUse hook；若由它執行 ``gh pr merge`` 會繞過 protect-push。
    """

    auto = False

    def instruction(self, pr: int, head_sha: str) -> str:
        return "\n".join(
            [
                f"! gh pr merge {pr} --squash --delete-branch --match-head-commit {head_sha}",
                "",
                f"核准的 head：{head_sha}",
                "請在**主 repo 目錄**執行（在 linked worktree 內執行會因 "
                "'main is already used by worktree' 清理失敗，但 merge 其實已完成）。",
                "執行後再跑一次 autopilot，它會以 live PR 狀態確認 MERGED 與 merge commit。",
            ]
        )

    def merge(self, pr: int, head_sha: str) -> None:
        raise ManualMergeOnly("ManualMerger 不執行 merge；請由人類執行 instruction() 印出的指令")


class GhMerger(ManualMerger):
    """明確選用 ``--merge-mode auto`` 時才使用；以 ``--match-head-commit`` 綁住核准的 head。"""

    auto = True

    def __init__(self, shell: Shell, *, repo: str | None) -> None:
        self.shell = shell
        self.repo = repo

    def merge(self, pr: int, head_sha: str) -> None:
        argv = ["gh", "pr", "merge", str(pr), "--squash", "--delete-branch",
                "--match-head-commit", head_sha]  # fmt: skip
        if self.repo:
            argv += ["--repo", self.repo]
        result = self.shell.run(argv)
        if result.returncode != 0:
            raise GhError(
                "gh pr merge 失敗",
                stderr=(result.stderr or result.stdout).strip(),
                returncode=result.returncode,
            )


# ============================================================== reviewers


class CommandReviewers:
    """以背景子行程執行每個聲部的指令；結果以檔案交接，狀態以檔案持久化。

    指令從環境變數讀取脈絡：``PR_AUTOPILOT_RESULT``（結果檔路徑）、``PR_AUTOPILOT_VOICE``、
    ``PR_AUTOPILOT_ROUND``、``PR_AUTOPILOT_HEAD``。exit 0 且結果檔非空才算有結果。
    """

    _WRAPPER = 'exit_file="$1"; shift; "$@"; echo "$?" > "$exit_file"'

    def __init__(self, work_dir: Path, commands: dict[str, list[str]]) -> None:
        self.work_dir = Path(work_dir)
        self.commands = commands
        self._procs: dict[str, subprocess.Popen[bytes]] = {}

    def dispatch(self, *, voice: str, round: int, head_sha: str) -> str:
        if voice not in self.commands:
            raise ValueError(f"沒有設定 voice {voice!r} 的指令")
        job = f"{voice}-{round}-{head_sha}"
        if not _SAFE_NAME.fullmatch(job):
            raise ValueError(f"不安全的 job 名稱：{job!r}")
        job_dir = self.work_dir / job
        if (job_dir / "pid").exists():
            return job  # 冪等：已派出過，不重跑
        job_dir.mkdir(parents=True, exist_ok=True)
        env = {
            **os.environ,
            "PR_AUTOPILOT_RESULT": str(job_dir / "result.md"),
            "PR_AUTOPILOT_VOICE": voice,
            "PR_AUTOPILOT_ROUND": str(round),
            "PR_AUTOPILOT_HEAD": head_sha,
        }
        with open(job_dir / "stdout.log", "wb") as log:
            proc = subprocess.Popen(  # nosec B603 B607
                ["bash", "-c", self._WRAPPER, "autopilot-job", str(job_dir / "exit"),
                 *self.commands[voice]],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )  # fmt: skip
        self._procs[job] = proc
        _write_atomic(job_dir / "pid", str(proc.pid))
        return job

    def reset(self, job_id: str) -> None:
        job_dir = self.work_dir / job_id
        self._procs.pop(job_id, None)
        # pid 最後刪：它是「已派出」的標記，中途被殺時下次仍會判為 failed 再重置一次
        for name in ("exit", "result.md", "pid"):
            (job_dir / name).unlink(missing_ok=True)

    def poll(self, job_id: str) -> JobStatus:
        job_dir = self.work_dir / job_id
        proc = self._procs.get(job_id)
        if proc is not None:
            proc.poll()  # 順便回收 zombie
        exit_file = job_dir / "exit"
        if exit_file.exists():
            code = exit_file.read_text(encoding="utf-8").strip()
            if code != "0":
                return JobStatus(state="failed", reason=f"exit {code}")
            result = job_dir / "result.md"
            if result.is_file() and result.stat().st_size > 0:
                sha = hashlib.sha256(result.read_bytes()).hexdigest()
                return JobStatus(state="success", result_present=True, report_sha256=sha)
            return JobStatus(state="success", result_present=False)
        if proc is not None and proc.returncode is not None:
            return JobStatus(
                state="failed", reason=f"killed or crashed (signal/exit {proc.returncode})"
            )
        if proc is None and not self._pid_alive(job_dir / "pid"):
            return JobStatus(
                state="failed", reason="killed or crashed (行程已不存在，沒有 exit 狀態)"
            )
        return JobStatus(state="running")

    @staticmethod
    def _pid_alive(pid_file: Path) -> bool:
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(pid, 0)
        except (OSError, ValueError):
            return False
        return True


# ================================================================ clean-wt


class CleanWtCleaner:
    """包裝 ``commands/scripts/clean_wt.sh``：報告模式唯讀；apply 一律帶 ``--only <核准名單>``。"""

    _SECTION = re.compile(r"^══ (SAFE|KEEP|BLOCKED|REVIEW)")
    _DELETED = re.compile(r"^\s*\[OK\] 分支已刪除：(.+?)\s*$")

    def __init__(
        self,
        shell: Shell,
        script: Path,
        *,
        base: str = "main",
        stale_days: int = 30,
        cwd: Path | None = None,
    ) -> None:
        self.shell = shell
        self.cwd = str(cwd) if cwd is not None else None
        self.script = Path(script)
        self.base = base
        self.stale_days = stale_days

    def _common(self) -> list[str]:
        return ["--base", self.base, "--stale-days", str(self.stale_days)]

    def report(self) -> CleanupReport:
        result = self.shell.run(
            ["bash", str(self.script), *self._common()], cwd=self.cwd, timeout=180.0
        )
        if result.returncode != 0:
            raise CleanupError(
                f"clean_wt.sh 報告失敗：{(result.stderr or result.stdout).strip()[:300]}"
            )
        sections: dict[str, list[str]] = {}
        current: str | None = None
        for line in result.stdout.splitlines():
            header = self._SECTION.match(line)
            if header:
                current = header.group(1)
                sections.setdefault(current, [])
            elif current and line.startswith("  ") and not line.strip().startswith("("):
                sections[current].append(line.split()[0])
            elif current and line and not line.startswith(" "):
                current = None
        if "SAFE" not in sections:
            raise CleanupError("clean_wt.sh 報告格式無法辨識：找不到 SAFE 區段")
        return CleanupReport(
            safe=tuple(sections["SAFE"]),
            keep=tuple(sections.get("KEEP", [])),
            blocked=tuple(sections.get("BLOCKED", [])),
            review=tuple(sections.get("REVIEW", [])),
        )

    def inventory(self, branch: str) -> tuple[WorktreeRemoval, ...]:
        """唯讀列出清理 ``branch`` 時會移除的 worktree 與其中的 ignored 檔案。

        任何一步讀不到都丟 ``CleanupError``：空清單只代表「確認過沒有東西」。
        """
        listing = self._inventory_git(["worktree", "list", "--porcelain"])
        paths: list[str] = []
        current = ""
        for line in listing.splitlines():
            if line.startswith("worktree "):
                current = line.removeprefix("worktree ")
            elif line == f"branch refs/heads/{branch}":
                paths.append(current)
        removals: list[WorktreeRemoval] = []
        for path in paths:
            if not Path(path).is_dir():
                raise CleanupError(f"worktree 已註冊但路徑不存在，無法列出內容：{path}")
            top = self._inventory_git(["-C", path, "rev-parse", "--show-toplevel"]).rstrip("\n")
            # .git 連結不見時 git 會往上走到主 repo，回一份看起來正常的空清單
            if Path(top).resolve() != Path(path).resolve():
                raise CleanupError(f"{path} 不是有效的 worktree（git 回答的是 {top}）")
            ignored = self._inventory_git(
                [
                    "-C", path, "-c", "core.quotePath=true",
                    "ls-files", "--others", "--ignored", "--exclude-standard",
                ]
            )  # fmt: skip
            removals.append(WorktreeRemoval(path=path, ignored=tuple(sorted(ignored.splitlines()))))
        return tuple(removals)

    def _inventory_git(self, args: list[str]) -> str:
        # 繼承的 GIT_DIR 等變數會蓋過 -C，讓清單回答到別的 repo
        argv = ["env"]
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
            argv += ["-u", name]
        result = self.shell.run([*argv, "git", *args], cwd=self.cwd)
        if result.returncode != 0:
            raise CleanupError(
                f"無法列出清理內容：{(result.stderr or result.stdout).strip()[:300]}"
            )
        return result.stdout

    def apply(self, only: list[str]) -> CleanupResult:
        if not only:
            raise ValueError(
                "apply 必須帶 --only 核准名單；不接受空名單（不帶 --only 會刪光所有 SAFE）"
            )
        argv = ["bash", str(self.script), "--apply", *self._common()]
        for branch in only:
            argv += ["--only", branch]
        result = self.shell.run(argv, cwd=self.cwd, timeout=300.0)
        deleted = tuple(
            m.group(1) for line in result.stdout.splitlines() if (m := self._DELETED.match(line))
        )
        kept = tuple(b for b in only if b not in deleted)
        detail = (result.stderr or "").strip()[-500:]
        return CleanupResult(deleted=deleted, kept=kept, ok=result.returncode == 0, detail=detail)


# ================================================================ mycelium


class MyceliumRetroStore:
    def __init__(
        self, shell: Shell, *, project: str, command: tuple[str, ...] = ("mycelium",)
    ) -> None:
        self.shell = shell
        self.project = project
        self.command = command

    def find(self, pr: int) -> str | None:
        argv = [*self.command, "retro", "search", "--pr-number", str(pr),
                "--project", self.project, "--limit", "3", "--json"]  # fmt: skip
        try:
            result = self.shell.run(argv)
        except FileNotFoundError as exc:
            raise RetroUnavailable(f"找不到 mycelium：{exc}") from exc
        if result.returncode != 0:
            raise RetroUnavailable(f"mycelium retro search 失敗：{result.stderr.strip()[:200]}")
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RetroUnavailable(f"mycelium 輸出不是 JSON：{result.stdout[:100]!r}") from exc
        if not isinstance(data, list):
            raise RetroUnavailable("mycelium 輸出不是 list")
        for item in data:
            if isinstance(item, dict) and item.get("pr_number") == pr and item.get("id"):
                return str(item["id"])
        return None


class FileHandover:
    """交班一律先寫檔；再盡力送進 mycelium（失敗只在檔案內註記，不丟交班）。"""

    def __init__(
        self,
        directory: Path,
        *,
        shell: Shell | None = None,
        command: tuple[str, ...] = ("mycelium",),
    ) -> None:
        self.directory = Path(directory)
        self.shell = shell
        self.command = command

    def write(self, pr: int | None, text: str) -> str:
        stem = f"handover-pr-{pr if pr is not None else 'none'}"
        path = self.directory / f"{stem}.md"
        warn = ""
        if self.shell is not None:
            payload_file = self.directory / f"{stem}.mycelium.json"
            payload = {
                "session_type": "admin",
                "topic": f"PR autopilot 交班：PR #{pr}",
                "summary": text[:2000],
                "next": ["額度恢復後重跑 autopilot run（不會重複已落地的副作用）"],
            }
            _write_atomic(payload_file, json.dumps(payload, ensure_ascii=False, indent=2))
            try:
                result = self.shell.run(
                    [*self.command, "handover", "write", "--from-file", str(payload_file)]
                )
                if result.returncode != 0:
                    warn = f"\n[WARN] mycelium handover 寫入失敗：{result.stderr.strip()[:300]}\n"
            except FileNotFoundError as exc:
                warn = f"\n[WARN] mycelium handover 寫入失敗：找不到 mycelium（{exc}）\n"
        _write_atomic(path, text + warn)
        return str(path)
