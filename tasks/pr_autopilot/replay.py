"""Dry-run：用「已 merge 的真實 PR」的歷史事實重播 runner，並與實際發生的事比對。

嚴格唯讀——`collect_facts` 只呼叫 gh／git 的讀取指令；`ReplayGateway` 的所有副作用方法只記錄
「若真的執行會做什麼」，絕不對外寫入。無法從歷史判斷的事一律回報 unknown，不推論。
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .models import (
    CheckSnapshot,
    Finding,
    FindingStatus,
    JobSnapshot,
    JobStatus,
    Phase,
    Policy,
    PRSnapshot,
    Severity,
    Status,
)
from .runner import Autopilot
from .store import StateStore

_CHECKPOINT_RE = re.compile(r"<!-- checkpoint-final:(\{.*?\}) -->", re.DOTALL)
_VOICES_RE = re.compile(r"(\d+)\s*/\s*(\d+)\s*voices? active", re.IGNORECASE)
_ITEM_RE = re.compile(r"^(?:\d+\.|-)\s+(.*)$", re.MULTILINE)
# 標題前綴 -> (severity, 是否為 blocking 區段, 是否為已驗證的延後項目)
_SECTIONS = {
    "Consensus Critical": ("critical", True),
    "Consensus Important": ("important", True),
    "Verified Deferred Important": ("important", False),
    "Actionable NIT": ("nit", False),
}


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC).timestamp()


class CheckRunFact(BaseModel):
    name: str
    run_id: str
    started_at: float | None
    completed_at: float | None
    conclusion: str = ""


class CommentFact(BaseModel):
    at: float
    body: str
    review_round: int | None = None
    head: str = ""
    voices_active: int | None = None
    voices_total: int | None = None
    # (severity, title, blocking)；blocking=False 的 important 是「已驗證的延後項目」
    items: list[tuple[str, str, bool]] = Field(default_factory=list)


class ReplayFacts(BaseModel):
    pr: int
    repo: str
    branch: str
    base: str
    final_head: str
    merged_at: float
    merge_commit: str
    files: list[str]
    commits: list[tuple[str, float]]  # (oid, committedDate)
    check_runs: dict[str, list[CheckRunFact]] = Field(default_factory=dict)
    comments: list[CommentFact] = Field(default_factory=list)
    retro_exists_now: bool | None = None
    remote_branch_exists: bool | None = None
    local_branch_exists: bool | None = None
    issues_after_merge: list[tuple[int, str]] = Field(default_factory=list)
    closing_issues: list[int] = Field(default_factory=list)


def parse_comment(at: float, body: str) -> CommentFact:
    cf = CommentFact(at=at, body=body)
    m = _CHECKPOINT_RE.search(body)
    if m:
        try:
            meta = json.loads(m.group(1))
            cf.review_round = int(meta.get("review_round"))
            cf.head = str(meta.get("head", ""))
        except (ValueError, TypeError):
            pass
    v = _VOICES_RE.search(body)
    if v:
        cf.voices_active, cf.voices_total = int(v.group(1)), int(v.group(2))
    for block in re.split(r"^## ", body, flags=re.MULTILINE)[1:]:
        heading, _, content = block.partition("\n")
        for prefix, (sev, blocking) in _SECTIONS.items():
            if heading.startswith(prefix):
                for item in _ITEM_RE.findall(content):
                    if item.strip().lower().startswith("none"):
                        continue
                    cf.items.append((sev, item.strip()[:120], blocking))
    return cf


# ------------------------------------------------------------------ 蒐集（唯讀）


def _run(argv: list[str], cwd: Path) -> str:
    r = subprocess.run(  # nosec B603
        argv, capture_output=True, text=True, timeout=60, cwd=cwd, check=False
    )
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:4])} 失敗：{r.stderr.strip()[:200]}")
    return r.stdout


def collect_facts(repo: str, pr: int, repo_root: Path) -> ReplayFacts:
    fields = (
        "number,state,headRefOid,headRefName,baseRefName,mergedAt,mergeCommit,files,"
        "commits,comments,closingIssuesReferences"
    )
    d = json.loads(_run(["gh", "pr", "view", str(pr), "-R", repo, "--json", fields], repo_root))
    if d["state"] != "MERGED":
        raise RuntimeError(f"PR #{pr} 不是 MERGED（{d['state']}），不適合 dry-run 比對")
    commits = [(c["oid"], _ts(c["committedDate"]) or 0.0) for c in d["commits"]]
    check_runs: dict[str, list[CheckRunFact]] = {}
    for oid, _ in commits:
        out = _run(["gh", "api", f"repos/{repo}/commits/{oid}/check-runs"], repo_root)
        check_runs[oid] = [
            CheckRunFact(
                name=r["name"],
                run_id=str(r["id"]),
                started_at=_ts(r.get("started_at")),
                completed_at=_ts(r.get("completed_at")),
                conclusion=r.get("conclusion") or "",
            )
            for r in json.loads(out).get("check_runs", [])
        ]
    merged_at = _ts(d["mergedAt"]) or 0.0
    facts = ReplayFacts(
        pr=pr,
        repo=repo,
        branch=d["headRefName"],
        base=d["baseRefName"],
        final_head=d["headRefOid"],
        merged_at=merged_at,
        merge_commit=(d.get("mergeCommit") or {}).get("oid", ""),
        files=[f["path"] for f in d.get("files", [])],
        commits=commits,
        check_runs=check_runs,
        comments=[parse_comment(_ts(c["createdAt"]) or 0.0, c["body"]) for c in d["comments"]],
        closing_issues=[i["number"] for i in d.get("closingIssuesReferences", [])],
    )
    facts.retro_exists_now = _probe_retro(repo, pr, repo_root)
    facts.remote_branch_exists = _probe_remote_branch(d["headRefName"], repo_root)
    facts.local_branch_exists = _probe_local_branch(d["headRefName"], repo_root)
    facts.issues_after_merge = _issues_after(repo, pr, merged_at, repo_root)
    return facts


def _probe_retro(repo: str, pr: int, cwd: Path) -> bool | None:
    try:
        out = _run(
            ["mycelium", "retro", "search", "--pr-number", str(pr),
             "--project", repo.split("/")[-1], "--limit", "1", "--json"],
            cwd,
        )  # fmt: skip
        return bool(json.loads(out or "[]"))
    except (RuntimeError, ValueError, OSError):
        return None  # 查不到 ≠ 不存在


def _probe_remote_branch(branch: str, cwd: Path) -> bool | None:
    try:
        return bool(
            _run(
                ["git", "-C", str(cwd), "ls-remote", "origin", f"refs/heads/{branch}"], cwd
            ).strip()
        )
    except (RuntimeError, OSError):
        return None


def _probe_local_branch(branch: str, cwd: Path) -> bool | None:
    try:
        out = _run(["git", "-C", str(cwd), "branch", "--list", branch], cwd)
        return bool(out.strip())
    except (RuntimeError, OSError):
        return None


def _issues_after(repo: str, pr: int, merged_at: float, cwd: Path) -> list[tuple[int, str]]:
    try:
        out = _run(
            ["gh", "issue", "list", "-R", repo, "--state", "all", "--limit", "100",
             "--json", "number,title,body,createdAt"],
            cwd,
        )  # fmt: skip
    except RuntimeError:
        return []
    found = []
    for i in json.loads(out or "[]"):
        at = _ts(i["createdAt"]) or 0.0
        if at >= merged_at and re.search(rf"#{pr}\b", (i.get("body") or "") + i["title"]):
            found.append((int(i["number"]), i["title"]))
    return found


# --------------------------------------------------------------------- 重播


class ReplayGateway:
    """唯讀 Gateway：世界由 facts＋模擬時鐘 t 決定；副作用只記錄。"""

    def __init__(
        self, facts: ReplayFacts, start_head: str, start_t: float, voices: tuple[str, ...]
    ) -> None:
        self.f = facts
        self.voices = voices
        self.t = start_t
        self.remote = start_head
        self.local = start_head
        self.jobs: dict[str, dict[str, Any]] = {}
        self.pushes: list[tuple[str, str, float]] = []
        self.posted: list[tuple[str, float]] = []
        self.issues: list[tuple[str, float]] = []
        self.followups: list[str] = []
        self.dispatched: list[tuple[str, float]] = []
        self.cleaned: list[list[str]] = []
        self.retro_done = False

    def _round_comment(self, n: int) -> CommentFact | None:
        for c in self.f.comments:
            if c.review_round == n:
                return c
        return None

    def _fix_commits(self, n: int) -> list[tuple[str, float]]:
        lo = self._round_comment(n)
        hi = self._round_comment(n + 1)
        if lo is None:
            return []
        end = hi.at if hi else self.f.merged_at
        return [(o, a) for o, a in self.f.commits if lo.at < a <= end]

    # ---- 唯讀
    def current_branch(self) -> str:
        return self.f.branch

    def local_head(self) -> str:
        return self.local

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return True  # 重播的世界沒有分岔歷史

    def remote_head(self, branch: str) -> str | None:
        return self.remote

    def fetch_pr(self, pr: int) -> PRSnapshot:
        merged = self.t >= self.f.merged_at
        return PRSnapshot(
            number=pr,
            state="MERGED" if merged else "OPEN",
            head_sha=self.remote,
            branch=self.f.branch,
            base=self.f.base,
            merge_commit=self.f.merge_commit if merged else "",
            files=self.f.files,
        )

    def list_checks(self, pr: int, head_sha: str) -> list[CheckSnapshot]:
        out = []
        for r in self.f.check_runs.get(head_sha, []):
            if r.started_at is None or r.started_at > self.t:
                continue  # 尚未註冊
            done = r.completed_at is not None and r.completed_at <= self.t
            bucket = (
                ("pass" if r.conclusion in ("success", "neutral", "skipped") else "fail")
                if done
                else "pending"
            )
            out.append(
                CheckSnapshot(name=r.name, bucket=bucket, run_id=r.run_id, head_sha=head_sha)
            )
        return out

    def find_comment(self, pr: int, marker: str) -> int | None:
        for i, c in enumerate(self.f.comments):
            if c.at <= self.t and marker in c.body:
                return i + 1
        return None

    def find_issue(self, marker: str) -> int | None:
        return None

    def find_followup(self, key: str) -> int | None:
        return None

    def retro_exists(self, pr: int) -> bool:
        return bool(self.f.retro_exists_now) or self.retro_done

    def cleanup_report(self, pr: int) -> list[str]:
        return [self.f.branch] if self.f.local_branch_exists and not self.cleaned else []

    def job(self, key: str) -> JobSnapshot | None:
        spec = self.jobs.get(key)
        if spec is None:
            return None
        kind = spec["kind"]
        if kind == "review":
            c = self._round_comment(spec["round"])
            if c is None or c.at > self.t:
                return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
            sev_map = {
                "critical": Severity.CRITICAL,
                "important": Severity.IMPORTANT,
                "nit": Severity.NIT,
            }
            findings = []
            if spec["voice"] == self.voices[0]:  # 結果是 aggregate：只掛在第一個 voice 上
                for i, (sev, title, blocking) in enumerate(c.items, 1):
                    findings.append(
                        Finding(
                            id=f"r{spec['round']}-{i}",
                            severity=sev_map[sev],
                            title=title,
                            voice="aggregate",
                            evidence="" if sev == "nit" else "checkpoint-final 列出",
                            status=FindingStatus.OPEN
                            if blocking or sev == "nit"
                            else FindingStatus.DEFERRED,
                        )
                    )
            return JobSnapshot(key=key, status=JobStatus.DONE, findings=findings)
        if kind in ("fix", "cifix"):
            rnd = int(re.search(r":r(\d+)$", key).group(1)) if kind == "fix" else 1  # type: ignore[union-attr]
            commits = self._fix_commits(rnd)
            if not commits or commits[-1][1] > self.t:
                return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
            self.local = commits[-1][0]
            return JobSnapshot(key=key, status=JobStatus.DONE, new_head=self.local)
        if kind == "retro":
            self.retro_done = True
            return JobSnapshot(key=key, status=JobStatus.DONE)
        return JobSnapshot(key=key, status=JobStatus.DONE)

    # ---- 副作用：只記錄
    def push(self, branch: str, sha: str) -> None:
        self.pushes.append((branch, sha, self.t))
        self.remote = sha

    def post_comment(self, pr: int, body: str) -> int:
        self.posted.append((body.splitlines()[0], self.t))
        return len(self.posted)

    def create_issue(self, title: str, body: str) -> int:
        self.issues.append((title, self.t))
        return 1

    def create_followup(
        self, key: str, base_ref: str, source_ref: str, findings: list[Finding]
    ) -> int:
        self.followups.append(key)
        return 1

    def dispatch_job(self, key: str, spec: dict[str, Any]) -> None:
        self.dispatched.append((key, self.t))
        self.jobs[key] = dict(spec)

    def cleanup_apply(self, items: list[str]) -> list[str]:
        self.cleaned.append(list(items))
        return list(items)


class Difference(BaseModel):
    topic: str
    actual: str
    simulated: str
    verdict: str  # match | DIFFERS | unknown


class ReplayReport(BaseModel):
    pr: int
    timeline: list[tuple[str, str, str, str]]  # (時間, phase, status, reason)
    final_phase: str
    final_status: str
    stalled: str = ""
    differences: list[Difference] = Field(default_factory=list)


def _fmt(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%H:%M:%S")


def run_replay(facts: ReplayFacts) -> ReplayReport:
    r1 = next((c for c in facts.comments if c.review_round == 1), None)
    start_head = r1.head if r1 and r1.head else facts.final_head
    start_t = next((a for o, a in facts.commits if o == start_head), facts.commits[0][1])
    total = next((c.voices_total for c in facts.comments if c.voices_total), 3)
    active = next((c.voices_active for c in facts.comments if c.voices_active), total or 3)
    default = Policy().reviewers
    voices = tuple(default[: active or len(default)])
    policy = Policy(reviewers=voices)
    gw = ReplayGateway(facts, start_head, start_t, voices)
    with tempfile.TemporaryDirectory() as tmp:
        store = StateStore(Path(tmp), durable=False)
        ap = Autopilot(
            gw, store, repo=facts.repo, policy=policy, now=lambda: gw.t, sleep=lambda s: None,
            handover_dir=Path(tmp) / "handover",
        )  # fmt: skip
        ap.init(facts.pr, adopt=True, reviewers=list(voices))
        events = sorted(
            {a for _, a in facts.commits}
            | {c.at for c in facts.comments}
            | {facts.merged_at}
            | {
                x
                for rs in facts.check_runs.values()
                for r in rs
                for x in (r.started_at, r.completed_at)
                if x
            }
        )
        timeline: list[tuple[str, str, str, str]] = []
        stalled = ""
        ready_at: float | None = None
        idle = 0
        for _ in range(400):
            res = ap.run(facts.pr)
            timeline.append((_fmt(gw.t), res.phase.value, res.status.value, res.reason))
            if res.status == Status.DONE:
                break
            if res.reason.startswith("awaiting_approval:"):
                ap.approve(facts.pr, res.reason.split(":", 1)[1])
                continue
            if res.reason == "awaiting_merge" and ready_at is None:
                ready_at = gw.t
            nxt = next((e for e in events if e > gw.t), None)
            if res.status == Status.NEEDS_HUMAN:
                stalled = f"{res.reason} @ {res.phase.value}"
                break
            if nxt is None:
                idle += 1
                if idle > 20:
                    stalled = f"{res.reason} @ {res.phase.value}（歷史事件已用盡）"
                    break
                gw.t += 60
                continue
            idle = 0
            gw.t = nxt + 1
        st = store.load(facts.repo, facts.pr)
        rep = ReplayReport(
            pr=facts.pr,
            timeline=_compress(timeline),
            final_phase=st.phase.value,
            final_status=st.status.value,
            stalled=stalled,
        )
        rep.differences = compare(facts, gw, st.round, st.head_sha, ready_at, st.phase)
    return rep


def _compress(rows: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str, str]]:
    out: list[tuple[str, str, str, str]] = []
    for row in rows:
        if out and out[-1][1:] == row[1:]:
            continue
        out.append(row)
    return out


def _diff(topic: str, actual: str, simulated: str, verdict: str) -> Difference:
    return Difference(topic=topic, actual=actual, simulated=simulated, verdict=verdict)


def _match(ok: bool) -> str:
    return "match" if ok else "DIFFERS"


def compare(
    facts: ReplayFacts,
    gw: ReplayGateway,
    sim_round: int,
    sim_head: str,
    ready_at: float | None,
    final_phase: Phase,
) -> list[Difference]:
    """逐項比對模擬與歷史；歷史觀察不到的一律 unknown，不推論。"""
    rounds = [c for c in facts.comments if c.review_round]
    fix_commits = [o for o, a in facts.commits if rounds and a > rounds[0].at]
    sim_pushes = [p[1] for p in gw.pushes]
    final_runs = facts.check_runs.get(facts.final_head, [])
    bad = [r.name for r in final_runs if r.conclusion not in ("success", "neutral", "skipped")]
    d = [
        _diff(
            "review 輪數",
            f"{len(rounds)} 輪（checkpoint-final 留言）",
            f"{sim_round} 輪",
            _match(len(rounds) == sim_round),
        ),
        _diff(
            "review 後的 push",
            f"{len(fix_commits)} 個 commit：{[c[:8] for c in fix_commits]}",
            f"{len(sim_pushes)} 次 push：{[p[:8] for p in sim_pushes]}",
            _match(len(fix_commits) == len(sim_pushes)),
        ),
        _diff(
            "review 摘要留言",
            f"{len(rounds)} 則（由既有 skill 張貼）",
            f"autopilot 另外張貼 {len(gw.posted)} 則",
            _match(not gw.posted),
        ),
        _diff(
            "merge 的 head",
            facts.final_head[:8],
            sim_head[:8],
            _match(sim_head == facts.final_head),
        ),
        _diff(
            "merge head 的 CI",
            f"{len(final_runs)} 個 check，非綠：{bad or '無'}",
            "runner 僅在最終 head 全綠才進 MERGE_APPROVAL",
            _match(not bad),
        ),
        _diff(
            "人類核准",
            "核准（ship 訊息）無法從 PR 歷史觀察",
            "runner 於 MERGE_APPROVAL 等待核准後才觀察 merge",
            "unknown",
        ),
    ]
    if ready_at is not None:
        d.append(
            _diff(
                "可 merge 時間",
                f"實際 merge：{_fmt(facts.merged_at)}",
                f"runner 在 {_fmt(ready_at)} 已就緒（差距即人類／流程延遲）",
                "unknown",
            )
        )
    retro = facts.retro_exists_now
    d.append(
        _diff(
            "retro",
            {True: "已有 retro", False: "沒有 retro", None: "無法查詢"}[retro],
            "採用既有" if retro else "會派 retro job",
            "unknown" if retro is None else _match(retro),
        )
    )
    issues = facts.issues_after_merge
    d.append(
        _diff(
            "follow-up issue",
            f"merge 後建立 {len(issues)} 張：{issues or '無'}；"
            f"closing issue：{facts.closing_issues or '無'}",
            f"{len(gw.issues)} 張（延後項目）",
            _match(len(issues) == len(gw.issues)),
        )
    )
    d.append(
        _diff(
            "cleanup",
            f"遠端分支仍在：{facts.remote_branch_exists}；本機分支仍在：{facts.local_branch_exists}",
            f"會列入 cleanup：{gw.cleaned or '（需核准，dry-run 不執行）'}",
            "unknown",
        )
    )
    d.append(_diff("最終 phase", "CLEANED 之前的狀態無法觀察", final_phase.value, "unknown"))
    return d
