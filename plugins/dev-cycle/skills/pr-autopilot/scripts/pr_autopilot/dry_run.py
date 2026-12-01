"""dry-run：用唯讀方式取得一個「已 merge 的 PR」的真實歷史，讓**真正的 Runner** 在記憶體世界裡
重走一遍，再回報「規劃行為」與「實際發生」的差異。

安全邊界：

- ``ReadOnlyShell`` 是 allow-list：只放行已知唯讀的指令，其餘一律 ``DryRunWriteError``（包含
  任何看起來像寫入的 ``gh api`` 參數）。
- 模擬世界完全在記憶體中；狀態檔只寫在呼叫端給的 ``work_dir``。
- dry-run **不自簽核准**：為了讓流程往下走，會「假設」人類核准，這些假設標成 ``[assumed]``、
  只存在 work_dir 的暫存狀態、報告中明寫不是真實核准。
- 每個差異都標明依據是 ``measured``（取自真實資料）還是 ``inferred``（推論）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import approvals
from .adapters import MyceliumRetroStore
from .config import Config
from .phases import Phase
from .ports import (
    CheckRun,
    ChecksSnapshot,
    CleanupReport,
    CleanupResult,
    Comment,
    GhError,
    Issue,
    JobStatus,
    Ports,
    PRView,
    RetroUnavailable,
    Shell,
    ShellResult,
    WorkRequest,
    WorkResult,
    WorktreeRemoval,
)
from .runner import Runner
from .state import StateStore, Status

# ------------------------------------------------------------------ 唯讀 shell


class DryRunWriteError(RuntimeError):
    """dry-run 試圖執行寫入（或不在 allow-list 內）的指令。"""


_GH_READ = {
    ("pr", "view"),
    ("pr", "list"),
    ("pr", "checks"),
    ("pr", "diff"),
    ("pr", "status"),
    ("run", "list"),
    ("run", "view"),
    ("issue", "list"),
    ("issue", "view"),
    ("label", "list"),
    ("repo", "view"),
}
_GIT_READ = {
    "fetch",
    "rev-parse",
    "log",
    "diff",
    "status",
    "show",
    "ls-remote",
    "merge-base",
    "for-each-ref",
    "symbolic-ref",
    "rev-list",
}
_API_WRITE_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input", "-X", "--method"}
_MYCELIUM_READ = {
    ("retro", "search"),
    ("retro", "read"),
    ("lessons", "search"),
    ("lessons", "show"),
}


def _is_read_only(argv: list[str]) -> bool:
    if not argv:
        return False
    prog = argv[0].rsplit("/", 1)[-1]
    rest = argv[1:]
    if prog == "gh":
        if rest[:1] == ["api"]:
            return not any(a in _API_WRITE_FLAGS or a.startswith("--method=") for a in rest)
        return tuple(rest[:2]) in _GH_READ
    if prog == "git":
        sub = next((a for a in rest if not a.startswith("-")), "")
        if sub == "worktree":
            return "list" in rest
        return sub in _GIT_READ
    if prog == "mycelium":
        return tuple(rest[:2]) in _MYCELIUM_READ
    if prog in {"bash", "sh"}:
        return bool(rest) and rest[0].endswith("clean_wt.sh") and "--apply" not in rest
    return False


class ReadOnlyShell:
    def __init__(self, inner: Shell) -> None:
        self.inner = inner

    def run(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout: float = 60.0,
        input: str | None = None,  # noqa: A002
    ) -> ShellResult:
        if not _is_read_only(argv):
            raise DryRunWriteError(f"dry-run 只允許唯讀指令（allow-list），拒絕：{' '.join(argv)}")
        return self.inner.run(argv, cwd=cwd, timeout=timeout, input=input)


# ------------------------------------------------------------------ 記錄資料


@dataclass(frozen=True)
class Head:
    sha: str
    at: str
    headline: str = ""


@dataclass(frozen=True)
class RecordedComment:
    at: str
    author: str
    body: str


@dataclass(frozen=True)
class ReviewedHead:
    """pr-cycle-deep 貼在 PR 上的 checkpoint-final 留言所標記的「被 review 的 head」。"""

    round: int
    sha: str
    at: str  # 該則 review 留言的時間


@dataclass(frozen=True)
class RecordedIssue:
    number: int
    created_at: str
    title: str
    first_line: str = ""


@dataclass(frozen=True)
class Recorded:
    pr: int
    repo: str
    branch: str
    base: str
    created_at: str
    merged_at: str | None
    merged_by: str | None
    merged_by_is_bot: bool
    merge_commit: str | None
    heads: tuple[Head, ...]
    comments: tuple[RecordedComment, ...]
    checks_by_head: dict[str, tuple[tuple[str, str, str], ...]]  # sha -> (name, bucket, at)
    issues_after_merge: tuple[RecordedIssue, ...]
    retro_id: str | None
    changed_paths: tuple[str, ...]
    remote_branch_deleted: bool
    notes: tuple[str, ...] = field(default=())
    reviewed_heads: tuple[ReviewedHead, ...] = field(default=())
    local_branch_present: bool | None = None  # None：無法判斷（不在 git repo 內等）
    retro_unknown: bool = False  # True：查詢失敗（retro_id=None 不代表「沒有」）


_CHECKPOINT = re.compile(r"<!--\s*checkpoint-final:(\{.*?\})\s*-->", re.DOTALL)


def parse_reviewed_heads(comments: tuple[RecordedComment, ...]) -> tuple[ReviewedHead, ...]:
    """從 review 留言的 checkpoint-final 標記取出「每一輪實際被 review 的 head」。

    這是比 commit 數更好的證據：commit 不等於 push，也不等於被 review 過的 head。
    缺欄位或 JSON 損壞的標記一律略過；同一輪只取第一則。
    """
    found: dict[int, ReviewedHead] = {}
    for comment in comments:
        match = _CHECKPOINT.search(comment.body)
        if not match:
            continue
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        head, rnd = data.get("head"), data.get("review_round")
        if isinstance(head, str) and head and isinstance(rnd, int) and rnd not in found:
            found[rnd] = ReviewedHead(rnd, head, comment.at)
    return tuple(found[r] for r in sorted(found))


def _sim_heads(rec: Recorded) -> list[str]:
    """模擬時使用的 head 序列：有 review 證據就用被 review 的 head，否則退回 commit 序列。"""
    if rec.reviewed_heads:
        out: list[str] = []
        for rh in rec.reviewed_heads:
            if not out or out[-1] != rh.sha:
                out.append(rh.sha)
        return out
    return [h.sha for h in rec.heads]


@dataclass(frozen=True)
class Difference:
    kind: str
    planned: str
    actual: str
    note: str
    basis: str  # measured | inferred


@dataclass
class Report:
    pr: int
    repo: str
    route: list[str]
    planned: dict[str, int]
    assumed_approvals: list[str]
    differences: list[Difference]
    stopped: str | None = None
    facts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"# PR autopilot dry-run：PR #{self.pr}（{self.repo}）",
            "",
            "唯讀重播：不寫入任何東西；核准一律是**假設**，不是真實核准。",
            "",
            "## 規劃的路徑",
            "",
            " → ".join(self.route),
        ]
        if self.stopped:
            lines += ["", f"路徑停在：{self.stopped}"]
        lines += ["", "## 規劃會執行的副作用（只計數，沒有真的做）", ""]
        lines += [f"- {k}: {v}" for k, v in self.planned.items()]
        lines += ["", "## 假設的人類核准（[assumed]，不是真實核准）", ""]
        lines += [f"- {a}" for a in self.assumed_approvals] or ["- （無）"]
        lines += ["", "## 歷史事實（取自真實資料）", ""]
        lines += [f"- {f}" for f in self.facts] or ["- （無）"]
        if self.notes:
            lines += ["", "## 備註（取得資料時遇到的問題）", ""]
            lines += [f"- {n}" for n in self.notes]
        lines += ["", "## 與實際歷史的差異", ""]
        if not self.differences:
            lines.append("- （無）")
        for d in self.differences:
            lines += [
                f"### {d.kind}（依據：{d.basis}）",
                f"- 規劃：{d.planned}",
                f"- 實際：{d.actual}",
                f"- 說明：{d.note}",
                "",
            ]
        return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ 模擬世界


class _Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class _World:
    """以記錄資料餵給真正 Runner 的記憶體世界；所有「寫入」只計數。"""

    def __init__(self, rec: Recorded) -> None:
        self.rec = rec
        self.heads = _sim_heads(rec)
        self.clock = _Clock()
        self.counts: dict[str, int] = {}
        self.remote: str | None = None
        self.local_idx = 0
        self.fixes_done = 0
        self.pr_created = False
        self.merge_flag = False
        self.merged = False
        self.retro_written = False
        self.branch_gone = False
        self.agent_done: dict[str, WorkResult] = {}
        self.agent_reqs: dict[str, WorkRequest] = {}

    def bump(self, key: str) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1

    @property
    def total_fixes(self) -> int:
        return max(0, len(self.heads) - 1)

    def local_head(self) -> str:
        return self.heads[self.local_idx]

    def view(self) -> PRView:
        rec = self.rec
        if self.merge_flag and not self.merged:
            self.merged = True
        head = self.remote or self.local_head()
        return PRView(
            number=rec.pr,
            state="MERGED" if self.merged else "OPEN",
            head_sha=head,
            head_ref=rec.branch,
            base_ref=rec.base,
            merge_commit=rec.merge_commit if self.merged else None,
            url=f"https://github.com/{rec.repo}/pull/{rec.pr}",
            merged_at=rec.merged_at if self.merged else None,
        )


class _GH:
    def __init__(self, w: _World) -> None:
        self.w = w

    def view_pr(self, pr: int) -> PRView:
        return self.w.view()

    def find_pr_by_head(self, branch: str) -> PRView | None:
        return self.w.view() if self.w.pr_created else None

    def create_pr(self, *, branch: str, base: str, title: str, body: str) -> PRView:
        self.w.bump("pr_create")
        self.w.pr_created = True
        return self.w.view()

    def checks(self, pr: int, head_sha: str) -> ChecksSnapshot:
        recorded = self.w.rec.checks_by_head.get(head_sha)
        if not recorded:
            self.w.counts["ci_unrecorded"] = self.w.counts.get("ci_unrecorded", 0) + 1
            recorded = (("(dry-run：此 head 沒有記錄到 CI)", "pass", ""),)
        runs = tuple(
            CheckRun(name=n, bucket=b, run_id=f"rec-{head_sha[:7]}-{n}") for n, b, _ in recorded
        )
        return ChecksSnapshot(head_sha=head_sha, checks=runs)

    def viewer_login(self) -> str | None:
        return None  # dry-run 的世界裡沒有第三方，不需要驗證作者

    def list_comments(self, pr: int) -> list[Comment]:
        return []

    def post_comment(self, pr: int, body: str) -> str:
        self.w.bump("comment")
        return f"dry-{self.w.counts['comment']}"

    def list_issues(self, since: str | None = None) -> list[Issue]:
        return []

    def create_issue(self, *, title: str, body: str, labels: tuple[str, ...]) -> int:
        self.w.bump("issue_create")
        return 0

    def set_label(self, pr: int, label: str, present: bool) -> None:
        self.w.bump("label_add" if present else "label_remove")


class _Git:
    def __init__(self, w: _World) -> None:
        self.w = w

    def current_branch(self) -> str:
        return self.w.rec.branch

    def head(self) -> str:
        return self.w.local_head()

    def is_clean(self) -> bool:
        return True

    def fetch(self) -> None:
        return None

    def remote_branch_sha(self, branch: str) -> str | None:
        return self.w.remote

    def push(self, branch: str) -> None:
        self.w.bump("push")
        self.w.remote = self.w.local_head()

    def commits_ahead(self, base: str) -> int:
        return len(self.w.heads)

    def changed_paths(self, base: str, head: str) -> list[str]:
        return list(self.w.rec.changed_paths)

    def diff_paths(self, since_ref: str, until_ref: str) -> list[str]:
        return list(self.w.rec.changed_paths)

    def local_branch_sha(self, name: str) -> str | None:
        return None

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        order = self.w.heads
        return (
            ancestor in order
            and descendant in order
            and order.index(ancestor) <= order.index(descendant)
        )

    def create_followup_branch(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str, paths: list[str]
    ) -> str:
        self.w.bump("followup_branch")
        return "dry-followup"


class _Reviewers:
    def dispatch(self, *, voice: str, round: int, head_sha: str) -> str:
        return f"dry-{voice}-{round}"

    def poll(self, job_id: str) -> JobStatus:
        return JobStatus(state="success", result_present=True)

    def reset(self, job_id: str) -> None:
        return None


class _Agent:
    def __init__(self, w: _World) -> None:
        self.w = w

    def submit(self, request: WorkRequest) -> str:
        self.w.agent_reqs[request.key] = request
        return request.key

    def collect(self, key: str) -> WorkResult | None:
        w = self.w
        if key in w.agent_done:
            return w.agent_done[key]
        req = w.agent_reqs[key]
        if req.kind in ("review_fix", "ci_fix"):
            w.fixes_done += 1
            w.local_idx = min(w.local_idx + 1, len(w.heads) - 1)
            result = WorkResult(ok=True, payload={})
        elif req.kind == "aggregate":
            more = w.fixes_done < w.total_fixes
            result = WorkResult(
                ok=True,
                payload={
                    "blocking": ["(dry-run) 依歷史推定仍有待修復項目"] if more else [],
                    "deferred": [],
                    "summary": "dry-run 彙整（findings 內容無法預測，只依歷史推定是否需要修復）",
                },
            )
        elif req.kind == "retro":
            w.bump("retro_write")
            w.retro_written = True
            result = WorkResult(ok=True, payload={})
        else:
            result = WorkResult(ok=True, payload={})
        w.agent_done[key] = result
        return result


class _Retro:
    def __init__(self, w: _World) -> None:
        self.w = w

    def find(self, pr: int) -> str | None:
        return self.w.rec.retro_id or ("dry-retro" if self.w.retro_written else None)


class _Cleaner:
    def __init__(self, w: _World) -> None:
        self.w = w

    def report(self) -> CleanupReport:
        return CleanupReport() if self.w.branch_gone else CleanupReport(safe=(self.w.rec.branch,))

    def inventory(self, branch: str) -> tuple[WorktreeRemoval, ...]:
        return ()  # 歷史紀錄裡沒有 worktree 內容

    def apply(self, only: list[str]) -> CleanupResult:
        self.w.bump("cleanup_delete")
        self.w.branch_gone = True
        return CleanupResult(deleted=tuple(only))


class _Merger:
    auto = False

    def __init__(self, w: _World) -> None:
        self.w = w

    def instruction(self, pr: int, head_sha: str) -> str:
        self.w.bump("merge_instruction")
        return f"! gh pr merge {pr} --squash --delete-branch"

    def merge(self, pr: int, head_sha: str) -> None:
        raise RuntimeError("dry-run 不 merge")


class _Handover:
    def write(self, pr: int | None, text: str) -> str:
        return "(dry-run：未寫入)"


# ------------------------------------------------------------------ 模擬與比對

_REVIEW_COMMENT = re.compile(r"review summary|consensus critical|## mode|mob review", re.IGNORECASE)
_PLANNED_KEYS = ("push", "pr_create", "comment", "issue_create", "retro_write", "merge",
                 "cleanup_delete", "merge_instruction")  # fmt: skip


def simulate(rec: Recorded, *, work_dir: Path) -> Report:
    world = _World(rec)
    ports = Ports(
        github=_GH(world),
        git=_Git(world),
        reviewers=_Reviewers(),
        agent=_Agent(world),
        retro=_Retro(world),
        cleaner=_Cleaner(world),
        merger=_Merger(world),
        clock=world.clock,
        handover=_Handover(),
    )
    config = Config(
        repo=rec.repo,
        branch=rec.branch,
        base=rec.base,
        pr_title=f"dry-run PR #{rec.pr}",
        pr_body="## Review Contract\n(dry-run 擬稿)\n",
        poll_budget_s=1e9,
        reviewer_timeout_s=1e9,
    )
    store = StateStore(Path(work_dir) / f"dry-run-pr-{rec.pr}.json", durable=False)
    assumed: list[str] = []
    stopped: str | None = None
    for _ in range(200):
        res = Runner(store, ports, config).run()
        if res.status is Status.DONE:
            break
        if res.status in (Status.WAITING_AGENT, Status.WAITING_EXTERNAL):
            continue
        state = store.load()
        pause = state.pause if state else None
        if res.status is Status.WAITING_HUMAN and pause and pause["reason"] == "approval_required":
            assert state is not None
            extras = {"version_bump": "none"} if pause["kind"] == "merge" else None
            state = approvals.grant(
                state,
                pause["kind"],
                statement="[assumed] dry-run 假設人類已核准（不是真實核准）",
                payload=pause["request"],
                extras=extras,
                now=world.clock.now(),
            )
            store.save(state)
            assumed.append(f"[assumed] {pause['kind']}（歷史上無法驗證人類是否真的核准過）")
            continue
        if (
            res.status is Status.WAITING_HUMAN
            and pause
            and pause["reason"] == "awaiting_manual_merge"
        ):
            world.merge_flag = True
            who = rec.merged_by or "人類"
            assumed.append(
                f"[assumed] 人類依 instruction 執行 merge"
                f"（歷史上由 {who} 於 {rec.merged_at} merge）"
            )
            continue
        stopped = f"{res.phase.value} / {res.status.value} / {res.reason}"
        break
    state = store.load()
    route = [Phase.PREFLIGHT.value]
    if state is not None:
        route += [h["detail"].split("->")[1] for h in state.history if h["event"] == "transition"]
    planned = {k: world.counts.get(k, 0) for k in _PLANNED_KEYS}
    planned["ci_unrecorded"] = world.counts.get("ci_unrecorded", 0)
    report = Report(
        pr=rec.pr,
        repo=rec.repo,
        route=route,
        planned=planned,
        assumed_approvals=assumed,
        differences=[],
        stopped=stopped,
    )
    report.differences, report.facts = _differences(rec, report)
    report.notes = list(rec.notes)
    return report


def _differences(rec: Recorded, report: Report) -> tuple[list[Difference], list[str]]:
    out: list[Difference] = []
    facts: list[str] = []
    planned = report.planned
    sim = _sim_heads(rec)
    fixes = max(0, len(sim) - 1)
    evidence = "review 證據（checkpoint-final 標記）" if rec.reviewed_heads else "commit 數（推論）"
    if rec.reviewed_heads:
        reviewed = "、".join(f"round {r.round}: {r.sha[:8]}" for r in rec.reviewed_heads)
        facts.append(
            f"實際共 {len(rec.heads)} 個 commit；review 實際只跑在 {len(sim)} 個 head（{reviewed}）"
        )

    if rec.retro_unknown:
        out.append(
            Difference(
                "retro_unverified",
                "RETRO_WRITTEN：先查 retro，沒有就交 agent 寫並讀回確認",
                "無法查詢 retro（mycelium 不可用或查詢失敗），不知道 merge 後有沒有寫",
                "查詢失敗不是「沒有」；請修好 mycelium 後重跑 dry-run，才能比較這一項",
                "inferred",
            )
        )
    elif rec.retro_id is None:
        out.append(
            Difference(
                "retro",
                "RETRO_WRITTEN：先查 retro，沒有就交 agent 寫並讀回確認",
                "mycelium 查不到此 PR 的 retro（merge 後沒有寫）",
                "autopilot 會在 merge 後卡在 RETRO_WRITTEN 直到 retro 存在；現行流程不強制",
                "measured",
            )
        )
    if rec.merged_by_is_bot:
        out.append(
            Difference(
                "merge_actor",
                "人類核准後由人類執行 merge（預設不自動 merge）",
                f"由 bot {rec.merged_by} merge",
                "autopilot 的 manual 模式不會讓 bot merge；需要的話要明確選 --merge-mode auto",
                "measured",
            )
        )
    out += _review_vs_ci(rec, facts)
    out += _pre_review_iteration(rec)
    if fixes >= 2:
        out.append(
            Difference(
                "bounded_rounds",
                "第二輪仍有 blocking：停在 circuit breaker 等人類裁決，不開第三輪",
                f"歷史上有 {fixes} 次修復 push（{len(sim)} 個 head；依據：{evidence}）",
                "有界迴圈只允許第二輪之後再修一次、且不開第三輪",
                "measured" if rec.reviewed_heads else "inferred",
            )
        )
    if planned["push"] != len(sim):
        out.append(
            Difference(
                "push_count",
                f"{planned['push']} 次 push",
                f"{len(sim)} 個 head（依據：{evidence}）",
                "head 數只是 push 次數的近似（一次 push 可能含多個 commit）",
                "inferred",
            )
        )
    if rec.issues_after_merge:
        out.append(_followup_issue_difference(rec, planned["issue_create"]))
    if not rec.remote_branch_deleted:
        out.append(
            Difference(
                "cleanup",
                "CLEANED：核准後以 --only 只刪此 PR 的分支",
                "遠端分支仍存在（merge 時沒有 --delete-branch，或之後被重建）",
                "autopilot 只動本地分支與 worktree；遠端分支請用 gh pr merge --delete-branch",
                "measured",
            )
        )
    if rec.local_branch_present:
        out.append(
            Difference(
                "cleanup",
                "CLEANED：核准後以 --only 刪除此 PR 的本地分支（SAFE 才刪）",
                f"本地分支 {rec.branch} 仍在（merge 之後沒有被清理）",
                "autopilot 會在 CLEANED 請求 destructive_cleanup 核准；從 worktree 內執行時呼叫端"
                "所在分支是 KEEP，需從主 repo 目錄清理",
                "measured",
            )
        )
    if planned.get("ci_unrecorded"):
        out.append(
            Difference(
                "ci_unrecorded",
                "每個 head 都等 CI 註冊並穩定",
                f"{planned['ci_unrecorded']} 次查詢的 head 沒有記錄到 CI（可能已被後續 push 取代）",
                "此處以合成的綠燈代替；真實執行會等待或判 ci_never_registered",
                "measured",
            )
        )
    out.append(
        Difference(
            "approvals_unverifiable",
            "Review Contract 確認與 merge 核准各需人類原話",
            "PR 資料看不出人類是否在 merge 前確認過 contract",
            "dry-run 只能假設核准；請對照實際對話紀錄",
            "inferred",
        )
    )
    return out, facts


def _review_vs_ci(rec: Recorded, facts: list[str]) -> list[Difference]:
    """review 與 CI 的先後（D1）。有 review 證據就逐 head 比；沒有才退回「最早的 review 留言」。"""
    out: list[Difference] = []
    if rec.reviewed_heads:
        for rh in rec.reviewed_heads:
            done = [at for _, _, at in rec.checks_by_head.get(rh.sha, ()) if at]
            if not done:
                continue
            ci_done = max(done)
            if rh.at < ci_done:
                out.append(
                    Difference(
                        "review_vs_ci_order",
                        "CI_GREEN 之後才開始 REVIEW_ROUND_N",
                        f"round {rh.round} 的 review 留言 {rh.at} "
                        f"早於 head {rh.sha[:8]} 的 CI 完成 {ci_done}",
                        "現行 pr-cycle-deep 先 review、CI 在 Step 9 才把關（D1）；本次依指定順序",
                        "measured",
                    )
                )
            else:
                facts.append(
                    f"round {rh.round}：head {rh.sha[:8]} 的 CI 完成於 {ci_done}，"
                    f"早於 review 留言 {rh.at}（review 前 CI 已跑完）"
                )
        return out
    review_at = next((c.at for c in rec.comments if _REVIEW_COMMENT.search(c.body)), None)
    ci_times = [at for checks in rec.checks_by_head.values() for _, _, at in checks if at]
    if review_at and ci_times and review_at < min(ci_times):
        out.append(
            Difference(
                "review_vs_ci_order",
                "CI_GREEN 之後才開始 REVIEW_ROUND_N",
                f"review 留言 {review_at} 早於 CI 最早完成 {min(ci_times)}",
                "現行 pr-cycle-deep 先 review、CI 在 Step 9 才把關（D1）；本次依指定順序",
                "measured",
            )
        )
    return out


def _pre_review_iteration(rec: Recorded) -> list[Difference]:
    """PR 建立之後、第一輪 review 之前還有幾個 commit。

    只在「第一輪被 review 的 head」確實是這個 PR 的某個 commit 時才報：被 force-push 洗掉或沒有
    review 證據時，不知道哪個 commit 才是 review 的對象，寧可不說。
    """
    if not rec.reviewed_heads:
        return []
    first = rec.reviewed_heads[0]
    index = next((i for i, h in enumerate(rec.heads) if h.sha == first.sha), None)
    if index is None or index < 1:
        return []
    return [
        Difference(
            "pre_review_iteration",
            "PUSH 之後立刻進入 CI 與 REVIEW_ROUND_N",
            f"PR 建立後、第一輪 review 之前還有 {index} 個 commit"
            f"（{rec.heads[0].at} → {rec.heads[index].at}）",
            "實際流程是先建 PR、繼續開發、準備好才開始 review；"
            "autopilot 在 PUSH 後就會進入 review。"
            "這類開發應在建 PR 之前（IMPLEMENT）完成，或由人類決定何時啟動 autopilot",
            "measured",
        )
    ]


def _followup_issue_difference(rec: Recorded, planned_issues: int) -> Difference:
    issues = rec.issues_after_merge
    nums = ", ".join(f"#{i.number}" for i in issues)
    marker = f"來源：PR #{rec.pr}（merge commit {rec.merge_commit}）"
    known = [i for i in issues if i.first_line]
    matches = [i for i in known if i.first_line.startswith(marker)]
    note = "autopilot 每個 PR 至多一張，且需 merge commit SHA 與首段來源標記"
    if known and len(matches) == len(known):
        note += "；實際 issue 首行符合 autopilot 的 probe 標記（resume 時認得出，不會重複建票）"
    elif known:
        note += "；實際 issue 首行不符 autopilot 的 probe 標記（resume 時認不出，可能重複建票）"
    return Difference(
        "followup_issue",
        f"{planned_issues} 張（dry-run 無法預測 deferred findings）",
        f"merge 後建立了 {len(issues)} 張 issue：{nums}",
        note,
        "inferred",
    )


# ------------------------------------------------------------------ 取得記錄

_CONCLUSION_BUCKET = {
    "success": "pass",
    "failure": "fail",
    "timed_out": "fail",
    "startup_failure": "fail",
    "cancelled": "cancel",
    "skipped": "skipping",
    "neutral": "skipping",
}


def _json(shell: Shell, argv: list[str]) -> Any:
    result = shell.run(argv)
    if result.returncode != 0:
        raise GhError(
            f"{' '.join(argv[:3])} 失敗", stderr=result.stderr.strip(), returncode=result.returncode
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise GhError(f"{' '.join(argv[:3])} 輸出不是 JSON", stderr=result.stdout[:200]) from exc


def fetch_recorded(shell: Shell, *, pr: int, repo: str) -> Recorded:
    """以唯讀 gh／mycelium 查詢取得 PR 的真實歷史。``shell`` 應該是 ReadOnlyShell。"""
    fields = (
        "number,state,headRefName,baseRefName,createdAt,mergedAt,mergedBy,"
        "mergeCommit,commits,comments,files"
    )
    data = _json(shell, ["gh", "pr", "view", str(pr), "--repo", repo, "--json", fields])
    if not isinstance(data, dict) or "commits" not in data:
        raise GhError("gh pr view 輸出格式錯誤（缺少 commits）", stderr=str(data)[:200])
    heads = tuple(
        Head(c["oid"], c.get("committedDate", ""), c.get("messageHeadline", ""))
        for c in data["commits"]
    )
    comments = tuple(
        RecordedComment(
            c.get("createdAt", ""), (c.get("author") or {}).get("login", ""), c.get("body", "")
        )
        for c in data.get("comments", [])
    )
    checks: dict[str, tuple[tuple[str, str, str], ...]] = {}
    for head in heads:
        runs = _json(
            shell,
            ["gh", "run", "list", "--repo", repo, "--commit", head.sha, "--limit", "20", "--json",
             "name,status,conclusion,headSha,updatedAt"],
        )  # fmt: skip
        checks[head.sha] = tuple(
            (
                str(r["name"]),
                _CONCLUSION_BUCKET.get(str(r.get("conclusion")), "pending")
                if r.get("status") == "completed"
                else "pending",
                str(r.get("updatedAt", "")),
            )
            for r in runs
            if r.get("headSha") == head.sha
        )
    merged_at = data.get("mergedAt")
    issues = _issues_after(shell, repo, pr, merged_at)
    retro: str | None = None
    retro_unknown = False
    notes: list[str] = []
    try:
        retro = MyceliumRetroStore(shell, project=repo.split("/")[-1]).find(pr)
    except RetroUnavailable as exc:
        retro_unknown = True
        notes.append(f"無法查詢 retro：{exc}")
    merged_by = data.get("mergedBy") or {}
    return Recorded(
        pr=pr,
        repo=repo,
        branch=str(data["headRefName"]),
        base=str(data["baseRefName"]),
        created_at=str(data.get("createdAt", "")),
        merged_at=merged_at,
        merged_by=merged_by.get("login"),
        merged_by_is_bot=bool(merged_by.get("is_bot", False)),
        merge_commit=(data.get("mergeCommit") or {}).get("oid"),
        heads=heads,
        comments=comments,
        checks_by_head=checks,
        issues_after_merge=issues,
        retro_id=retro,
        changed_paths=tuple(f["path"] for f in data.get("files", []) if "path" in f),
        remote_branch_deleted=_branch_deleted(shell, repo, str(data["headRefName"])),
        notes=tuple(notes),
        reviewed_heads=parse_reviewed_heads(comments),
        local_branch_present=_local_branch_present(shell, str(data["headRefName"])),
        retro_unknown=retro_unknown,
    )


def _issues_after(
    shell: Shell, repo: str, pr: int, merged_at: str | None
) -> tuple[RecordedIssue, ...]:
    if not merged_at:
        return ()
    result = shell.run(
        ["gh", "api", "--paginate", f"repos/{repo}/issues?state=all&per_page=100&since={merged_at}"]
    )
    if result.returncode != 0:
        raise GhError(
            "gh api issues 失敗", stderr=result.stderr.strip(), returncode=result.returncode
        )
    decoder, text, pos, items = json.JSONDecoder(), result.stdout.strip(), 0, []
    while pos < len(text):
        value, pos = decoder.raw_decode(text, pos)
        items += value if isinstance(value, list) else [value]
        while pos < len(text) and text[pos].isspace():
            pos += 1
    needle = re.compile(rf"(?<![\w/])#?{pr}\b")
    return tuple(
        RecordedIssue(
            int(i["number"]),
            str(i.get("created_at", "")),
            str(i.get("title", "")),
            first_line=str(i.get("body") or "").split("\n", 1)[0],
        )
        for i in items
        if isinstance(i, dict)
        and "pull_request" not in i
        and str(i.get("created_at", "")) >= merged_at
        and f"PR #{pr}" in str(i.get("body") or "")
        and needle.search(str(i.get("body") or ""))
    )


def _local_branch_present(shell: Shell, branch: str) -> bool | None:
    """本地是否還有這個分支；不在 git repo 內或 git 不可用時回傳 None（未知，不當成 False）。"""
    try:
        result = shell.run(["git", "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}"])
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return bool(result.stdout.strip())


def _branch_deleted(shell: Shell, repo: str, branch: str) -> bool:
    result = shell.run(["gh", "api", f"repos/{repo}/branches/{branch}"])
    if result.returncode == 0:
        return False
    if "Not Found" in result.stderr or "404" in result.stderr:
        return True
    raise GhError(
        "gh api branches 失敗", stderr=result.stderr.strip(), returncode=result.returncode
    )
