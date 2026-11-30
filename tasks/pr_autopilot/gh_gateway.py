"""真實 Gateway：gh／git／檔案型 job。

邊界說明：
- 所有 gh 呼叫帶 `-R <repo>`，所有 git 呼叫帶 `-C <repo_root>`，不依賴 cwd
  （見 CLAUDE.md `GH_REPO` 條目）。
- job 是檔案型：`dispatch_job` 寫 `spec.json` 與給 agent 的 `INSTRUCTIONS.md`；
  agent（或人）完成工作後用
  `autopilot report-job` 寫 `result.json`。runner 只讀不呼叫 LLM。
- `create_followup` 的 git 部分有本機 bare remote 測試；`gh pr create` 部分未對真實 GitHub 演練，
  dry-run 不會呼叫它。
"""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404
from pathlib import Path
from typing import Any

from .errors import PermanentError, classify_error_text
from .models import CheckSnapshot, Finding, JobSnapshot, JobStatus, PRSnapshot

_BUCKET = {
    "success": "pass",
    "neutral": "pass",
    "skipped": "skipping",
    "failure": "fail",
    "timed_out": "fail",
    "action_required": "fail",
    "startup_failure": "fail",
    "stale": "fail",
    "cancelled": "cancel",
}

_INSTRUCTIONS = {
    "implement": "完成 PR 的實作並 commit 到目前分支，不要 push（runner 會做）。",
    "review": "依 pr-cycle-deep 的 R1 流程，以指定 voice 審查，列出 findings。",
    "fix": "修正本輪 blocking findings，commit 到目前分支，不要 push。",
    "cifix": "修正失敗的 CI check，commit 到目前分支，不要 push。",
    "retro": "執行 /pr-retro 並完成使用者校準後寫入 mycelium。",
}


_SHA = re.compile(r"[0-9a-f]{40}")


def check_sha(ref: str, what: str) -> None:
    """ref 會變成 git 參數：只收 40 位 SHA，選項（`--output=...`）或表達式一律拒絕。"""
    if ref and not _SHA.fullmatch(ref):
        raise PermanentError(f"{what} 必須是 40 位 SHA：{ref!r}")


def job_dirname(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "__", key)


class GhGateway:
    def __init__(
        self,
        repo: str,
        repo_root: Path,
        job_root: Path,
        project: str = "",
        clean_wt_script: Path | None = None,
        timeout: int = 60,
    ) -> None:
        self.repo = repo
        self.root = repo_root
        self.job_root = job_root
        self.project = project or repo.split("/")[-1]
        self.clean_wt = clean_wt_script or Path.home() / ".claude/commands/scripts/clean_wt.sh"
        self.timeout = timeout
        self._login: str | None = None

    # ------------------------------------------------------------- subprocess

    def _run(self, argv: list[str], input_text: str | None = None) -> str:
        try:
            r = subprocess.run(  # nosec B603
                argv,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                input=input_text,
                cwd=self.root,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            raise classify_error_text(f"timeout: {' '.join(argv[:3])}") from e
        except OSError as e:
            raise PermanentError(f"無法執行 {argv[0]}：{e}") from e
        if r.returncode != 0:
            raise classify_error_text(r.stderr or r.stdout)
        return r.stdout

    def _gh(self, *args: str, input_text: str | None = None) -> str:
        return self._run(["gh", *args, "-R", self.repo], input_text)

    def _git(self, *args: str) -> str:
        return self._run(["git", "-C", str(self.root), *args]).strip()

    @staticmethod
    def _loads(text: str, what: str) -> Any:
        """解析失敗一律是 PermanentError（轉 needs_human），不讓 JSONDecodeError 穿出 runner。"""
        try:
            return json.loads(text or "null")
        except json.JSONDecodeError as e:
            raise PermanentError(f"{what} 不是合法 JSON：{e}") from e

    def _pages(self, path: str) -> list[Any]:
        """`gh api --paginate --slurp`：回傳「每頁一個元素」的陣列，不用 regex 切串接的 JSON。"""
        out = self._run(["gh", "api", "--paginate", "--slurp", f"repos/{self.repo}/{path}"])
        pages = self._loads(out, f"gh api {path}")
        if not isinstance(pages, list):
            raise PermanentError(f"gh api {path} 預期回傳頁陣列")
        return pages

    def _api(self, path: str) -> list[Any]:
        """端點回傳陣列時，把所有頁攤平成單一清單。"""
        items: list[Any] = []
        for page in self._pages(path):
            items.extend(page if isinstance(page, list) else [page])
        return items

    # ---------------------------------------------------------------- read

    def current_branch(self) -> str:
        return self._git("branch", "--show-current")

    def local_head(self) -> str:
        return self._git("rev-parse", "HEAD")

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """`git merge-base --is-ancestor`：rc 0 = 是、1 = 否、其他 = 錯誤。只收 40 位 SHA。"""
        check_sha(ancestor, "ancestor")
        check_sha(descendant, "descendant")
        if not ancestor or not descendant:
            raise PermanentError("is_ancestor 需要兩個 SHA")
        try:
            r = subprocess.run(  # nosec B603 B607
                ["git", "-C", str(self.root), "merge-base", "--is-ancestor", ancestor, descendant],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as e:
            raise PermanentError(f"無法執行 git merge-base：{e}") from e
        if r.returncode in (0, 1):
            return r.returncode == 0
        raise classify_error_text(r.stderr or r.stdout)

    def remote_head(self, branch: str) -> str | None:
        out = self._git("ls-remote", "origin", f"refs/heads/{branch}")
        return out.split()[0] if out else None

    def fetch_pr(self, pr: int) -> PRSnapshot:
        fields = (
            "number,state,headRefOid,headRefName,baseRefName,isDraft,mergeable,mergeCommit,files"
        )
        d = self._loads(self._gh("pr", "view", str(pr), "--json", fields), "gh pr view")
        mc = d.get("mergeCommit") or {}
        return PRSnapshot(
            number=d["number"],
            state=d["state"],
            head_sha=d["headRefOid"],
            branch=d["headRefName"],
            base=d["baseRefName"],
            is_draft=bool(d.get("isDraft")),
            mergeable=d.get("mergeable", "UNKNOWN"),
            merge_commit=mc.get("oid", "") or "",
            files=[f["path"] for f in d.get("files", [])],
        )

    def list_checks(self, pr: int, head_sha: str) -> list[CheckSnapshot]:
        """以 commit SHA 查 check-runs（精確對應 head，不會混入舊 SHA 的結果）。

        尚未註冊時 API 回 total_count=0，這裡回空清單——**不是**失敗。legacy commit status 不納入。
        """
        runs: list[dict[str, Any]] = []
        for page in self._pages(f"commits/{head_sha}/check-runs"):
            runs.extend(page.get("check_runs", []))
        snaps = []
        for r in runs:
            if r.get("status") != "completed":
                bucket = "pending"
            else:
                bucket = _BUCKET.get(r.get("conclusion") or "", "fail")
            snaps.append(
                CheckSnapshot(name=r["name"], bucket=bucket, run_id=str(r["id"]), head_sha=head_sha)
            )
        return snaps

    def _me(self) -> str:
        """runner 自己的 GitHub 身分；idempotency marker 只信任這個身分張貼的內容。"""
        if self._login is None:
            self._login = self._run(["gh", "api", "user", "--jq", ".login"]).strip()
        return self._login

    def find_comment(self, pr: int, marker: str) -> int | None:
        me = self._me()
        for c in self._api(f"issues/{pr}/comments?per_page=100"):
            author = (c.get("user") or {}).get("login")
            if author == me and marker in (c.get("body") or ""):
                return int(c["id"])
        return None

    def find_issue(self, marker: str) -> int | None:
        me = self._me()
        out = self._gh(
            "issue", "list", "--state", "all", "--limit", "200", "--json", "number,body,author"
        )
        for i in self._loads(out, "gh issue list") or []:
            author = (i.get("author") or {}).get("login")
            if author == me and marker in (i.get("body") or ""):
                return int(i["number"])
        return None

    def find_followup(self, key: str) -> int | None:
        """只採用 head repo 就是本 repo 的 PR（fork 上的同名分支不算）。"""
        owner = self.repo.split("/")[0]
        out = self._gh(
            "pr", "list", "--head", f"autopilot/{key}", "--state", "all",
            "--json", "number,headRepositoryOwner",
        )  # fmt: skip
        for item in self._loads(out, "gh pr list") or []:
            if (item.get("headRepositoryOwner") or {}).get("login") == owner:
                return int(item["number"])
        return None

    def retro_exists(self, pr: int) -> bool:
        out = self._run(
            [
                "mycelium", "retro", "search", "--pr-number", str(pr),
                "--project", self.project, "--limit", "1", "--json",
            ]
        )  # fmt: skip
        try:
            return bool(json.loads(out or "[]"))
        except json.JSONDecodeError:
            return bool(out.strip())  # 非 JSON 輸出：有內容即視為已有紀錄（保守，不重複寫 retro）

    def cleanup_report(self, pr: int) -> list[str]:
        out = self._run(["bash", str(self.clean_wt)])
        items: list[str] = []
        in_safe = False
        for line in out.splitlines():
            if line.startswith("══"):
                in_safe = "SAFE" in line
                continue
            if in_safe and line.startswith("  ") and "(無)" not in line and line.strip():
                items.append(line.split()[0])
        return items

    # --------------------------------------------------------------- effects

    def push(self, branch: str, sha: str) -> None:
        # explicit refspec：避免 tracking origin/main 時 push.default=upstream 直推 main
        self._git("push", "origin", f"{sha}:refs/heads/{branch}")

    def post_comment(self, pr: int, body: str) -> int:
        out = self._gh("pr", "comment", str(pr), "--body-file", "-", input_text=body)
        m = re.search(r"issuecomment-(\d+)", out)
        return int(m.group(1)) if m else 0

    def create_issue(self, title: str, body: str) -> int:
        out = self._gh("issue", "create", "--title", title, "--body-file", "-", input_text=body)
        m = re.search(r"/issues/(\d+)", out)
        if not m:
            raise PermanentError(f"無法從 gh 輸出解析 issue 編號：{out!r}")
        return int(m.group(1))

    def create_followup(
        self, key: str, base_ref: str, source_ref: str, findings: list[Finding]
    ) -> int:
        """從最新 origin/main 建新分支，只套用 `base_ref..source_ref`（修正本身）的差異，開 draft。

        不能逐檔 `checkout <source_ref> -- <path>`：那搬的是 ref 時間點的整個檔案，會把 PR merge
        之後 main 上別人的改動靜默蓋回去。用 3-way apply；有衝突就 PermanentError（轉人工），
        並保留 worktree 供檢查（不自動刪除，rule 15）。重跑安全：分支已有 commit 就不重套。
        `base_ref`／`source_ref` 皆空代表只有 findings、沒有程式碼：建空 commit。
        """
        check_sha(base_ref, "base_ref")
        check_sha(source_ref, "source_ref")
        branch = f"autopilot/{key}"
        wt = self.root / ".claude" / "worktrees" / key
        self._git("fetch", "origin", "main")
        if not wt.is_dir():
            self._git("worktree", "add", str(wt), "-b", branch, "origin/main")

        def run(*a: str, input_text: str | None = None) -> str:
            return self._run(["git", "-C", str(wt), *a], input_text).strip()

        if int(run("rev-list", "--count", "origin/main..HEAD")) == 0:
            staged = run("diff", "--cached", "--name-only")
            if staged:
                # 上次在 apply 之後、commit 之前被殺（或人類剛解完衝突）：不重套，檢查後直接 commit
                if run("diff", "--name-only", "--diff-filter=U"):
                    raise PermanentError(f"follow-up worktree 仍有未解衝突，請解完再重跑：{wt}")
            elif base_ref and source_ref:
                patch = self._run(
                    ["git", "-C", str(self.root), "diff", "--binary", base_ref, source_ref]
                )
                if patch.strip():
                    try:
                        run("apply", "--3way", "--index", "-", input_text=patch)
                    except PermanentError as e:
                        raise PermanentError(
                            f"follow-up 的修正無法乾淨套用到最新 main（已保留 {wt} 供檢查）：{e}"
                        ) from e
            run("commit", "--allow-empty", "-m", f"chore: autopilot follow-up for {key}")
        run("push", "origin", f"{branch}:{branch}")  # explicit refspec；已是最新時為 no-op
        body = "## 來源\n\n審查途中原 PR 已 merge，剩餘修正移到此 PR。\n\n" + "\n".join(
            f"- [{f.severity}] {f.id} {f.title}" for f in findings
        )
        out = self._gh(
            "pr", "create", "--draft", "--head", branch, "--base", "main",
            "--title", f"follow-up: {key}", "--body-file", "-", input_text=body,
        )  # fmt: skip
        m = re.search(r"/pull/(\d+)", out)
        if not m:
            raise PermanentError(f"無法從 gh 輸出解析 PR 編號：{out!r}")
        return int(m.group(1))

    def dispatch_job(self, key: str, spec: dict[str, Any]) -> None:
        d = self.job_root / job_dirname(key)
        d.mkdir(parents=True, exist_ok=True)
        text = _INSTRUCTIONS.get(str(spec.get("kind")), "")
        (d / "INSTRUCTIONS.md").write_text(
            f"# Job `{key}`\n\n{text}\n\n完成後執行：\n\n"
            f"`uv run python -m tasks.pr_autopilot report-job --key '{key}' --status done`\n"
            + (
                "（implement／fix／cifix 另加 `--new-head <本機 HEAD 的 40 位 SHA>`）\n"
                if spec.get("kind") in ("implement", "fix", "cifix")
                else ""
            ),
            encoding="utf-8",
        )
        tmp = d / "spec.json.tmp"
        tmp.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, d / "spec.json")  # spec.json 出現 = job 已派發（原子）

    def job(self, key: str) -> JobSnapshot | None:
        d = self.job_root / job_dirname(key)
        if not (d / "spec.json").is_file():
            return None
        res = d / "result.json"
        if not res.is_file():
            return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
        try:
            data = json.loads(res.read_text(encoding="utf-8"))
            check_sha(str(data.get("new_head", "")), "new_head")
            return JobSnapshot(
                key=key,
                status=JobStatus(data.get("status", "failed")),
                findings=[Finding.model_validate(f) for f in data.get("findings", [])],
                new_head=data.get("new_head", ""),
                usage_limit=bool(data.get("usage_limit", False)),
            )
        except (
            OSError,
            ValueError,
            AttributeError,
        ) as e:  # JSONDecodeError／ValidationError 皆為 ValueError
            raise PermanentError(f"job {key} 的 result.json 無法解析：{e}") from e

    def cleanup_apply(self, items: list[str]) -> list[str]:
        argv = ["bash", str(self.clean_wt), "--apply", "--base", "main", "--stale-days", "30"]
        for b in items:
            argv += ["--only", b]
        self._run(argv)
        return items
