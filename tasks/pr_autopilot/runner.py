"""Autopilot runner：每次 `step` 重讀外部世界、至多推進一個 phase 並 persist。

設計重點（對應 docs/pr-autopilot-state-machine.md 的不變式 I1-I8）：
- 副作用只經 Gateway；冪等由本檔組合（先對遠端 find、沒有才 create）。
- 任何 handler 都可在任意一行被殺；resume 時重新讀遠端即可收斂，不依賴「上次做到哪」。
- 本檔刻意只捕捉 `Exception`，不吞 `BaseException`（模擬行程被殺的 Crash 必須穿透）。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import (
    ApprovalRequired,
    PermanentError,
    TransientError,
    UsageLimitError,
)
from .gateway import Gateway
from .guard import OPAQUE_GATE, classify_command, required_gates_for_files
from .models import (
    Approval,
    CheckSnapshot,
    CIRun,
    EffectRecord,
    Finding,
    FindingStatus,
    Followup,
    JobSnapshot,
    JobStatus,
    PauseInfo,
    Phase,
    Policy,
    PRSnapshot,
    ReviewerJob,
    RunState,
    Status,
)
from .store import StateStore

KNOWN_GATES = frozenset({"merge", "terraform_apply", "db_migration", "cleanup", OPAQUE_GATE})


def _command_digest(command: str) -> str:
    return hashlib.sha256(command.encode("utf-8")).hexdigest()


_REVIEW_PHASES = (Phase.CI_REGISTERED, Phase.CI_GREEN, Phase.REVIEW_ROUND, Phase.FIXES_PUSHED)


@dataclass
class StepResult:
    status: Status
    phase: Phase
    reason: str = ""


@dataclass
class _Advance:
    to: Phase


@dataclass
class _Wait:
    reason: str


@dataclass
class _Human:
    reason: str


_Outcome = _Advance | _Wait | _Human


class Autopilot:
    def __init__(
        self,
        gateway: Gateway,
        store: StateStore,
        *,
        repo: str,
        policy: Policy | None = None,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        handover_dir: Path | None = None,
    ) -> None:
        self.g = gateway
        self.store = store
        self.repo = repo
        self.policy = policy or Policy()
        self._now = now
        self._sleep = sleep
        self.handover_dir = handover_dir or (store.root / "handover")
        self._handlers: dict[Phase, Callable[[RunState], _Outcome]] = {
            Phase.PREFLIGHT: self._preflight,
            Phase.IMPLEMENT: self._implement,
            Phase.PUSH: self._push,
            Phase.CI_REGISTERED: self._ci_registered,
            Phase.CI_GREEN: self._ci_green,
            Phase.REVIEW_ROUND: self._review_round,
            Phase.FIXES_PUSHED: self._fixes_pushed,
            Phase.CONVERGED: self._converged,
            Phase.MERGE_APPROVAL: self._merge_approval,
            Phase.MERGED: self._merged,
            Phase.RETRO_WRITTEN: self._retro,
            Phase.FOLLOWUPS_FILED: self._followups,
            Phase.CLEANED: self._cleaned,
        }

    # ------------------------------------------------------------------ public

    def init(self, pr: int, adopt: bool = False, reviewers: list[str] | None = None) -> RunState:
        """建立 state；`reviewers` 是 detect_voices 偵測到的可用 voice（不可用的不派、也不等）。"""
        if self.store.exists(self.repo, pr):
            return self.store.load(self.repo, pr)
        st = RunState(
            pr=pr, repo=self.repo, phase_entered_at=self._now(), voices=list(reviewers or [])
        )
        st.history.append((Phase.PREFLIGHT.value, self._now()))
        if adopt:
            st.evidence["IMPLEMENT"] = {"adopt": True}
        self.store.save(st)
        return st

    def run(self, pr: int, max_steps: int = 200) -> StepResult:
        with self.store.lock(self.repo, pr):
            res = self.step(pr)
            n = 1
            while res.status == Status.ACTIVE and n < max_steps:
                res = self.step(pr)
                n += 1
            return res

    def step(self, pr: int) -> StepResult:
        st = self.init(pr)
        if st.status == Status.DONE:
            return StepResult(st.status, st.phase, st.status_reason)
        try:
            outcome = self._handlers[st.phase](st)
        except UsageLimitError as e:
            return self._pause(pr, e)
        except TransientError:
            return self._settle(pr, _Wait("transient_exhausted"))
        except PermanentError as e:
            return self._settle(pr, _Human(f"permanent_error:{e}"))
        # handler 可能已經多次 save；以磁碟為準再套用 outcome，避免寫回半成品記憶體狀態
        return self._settle(pr, outcome, st)

    def approve(self, pr: int, gate: str, by: str = "human", command: str = "") -> Approval:
        if gate not in KNOWN_GATES:
            raise PermanentError(f"未知的 gate：{gate}（可用：{sorted(KNOWN_GATES)}）")
        with self.store.lock(self.repo, pr):
            return self._approve_locked(pr, gate, by, command)

    def _approve_locked(self, pr: int, gate: str, by: str, command: str) -> Approval:
        st = self.store.load(self.repo, pr)
        scope = ""
        if gate == "cleanup":
            scope = ",".join(sorted(self._retry(lambda: self.g.cleanup_report(pr))))
        if gate == OPAQUE_GATE:
            if not command:
                raise PermanentError("核准 opaque_command 必須以 command 指定確切指令")
            scope = _command_digest(command)
        a = Approval(head_sha=st.head_sha, at=self._now(), by=by, scope=scope)
        st.approvals[gate] = a
        self.store.save(st)
        return a

    def waive_reviewer(self, pr: int, voice: str) -> None:
        with self.store.lock(self.repo, pr):
            self._waive_locked(pr, voice)

    def _waive_locked(self, pr: int, voice: str) -> None:
        st = self.store.load(self.repo, pr)
        job = st.reviewers.get(str(st.round), {}).get(voice)
        if job is None:
            raise PermanentError(f"第 {st.round} 輪沒有 reviewer：{voice}")
        job.status = JobStatus.WAIVED
        self.store.save(st)

    def accept_head(self, pr: int) -> RunState:
        """人類確認接受遠端目前的 head：更新已知 head 並重新驗證 CI（核准已在偵測到時作廢）。"""
        with self.store.lock(self.repo, pr):
            return self._accept_head_locked(pr)

    def _accept_head_locked(self, pr: int) -> RunState:
        st = self.store.load(self.repo, pr)
        snap = self._retry(lambda: self.g.fetch_pr(pr))
        st.head_sha = snap.head_sha
        st.approvals.clear()
        st.evidence.setdefault("review", {})["next_round"] = st.round + 1
        if st.phase not in (Phase.PREFLIGHT, Phase.IMPLEMENT, Phase.PUSH):
            self._enter(st, Phase.CI_REGISTERED)
        st.status, st.status_reason = Status.ACTIVE, ""
        self.store.save(st)
        return st

    def authorize_command(self, pr: int, command: str) -> None:
        gate = classify_command(command)
        if gate is None:
            return
        with self.store.lock(self.repo, pr):  # 單次核准會被消耗並寫回，必須與 run 互斥
            self._authorize_locked(pr, command, gate)

    def _authorize_locked(self, pr: int, command: str, gate: str) -> None:
        st = self.store.load(self.repo, pr)
        a = st.approvals.get(gate)
        if a is None or a.head_sha != st.head_sha:
            raise ApprovalRequired(gate, f"指令需要人類核准（{gate}）：{command}")
        if gate == OPAQUE_GATE:
            if a.scope != _command_digest(command):
                raise ApprovalRequired(gate, f"核准綁定的是另一個指令：{command}")
            del st.approvals[gate]  # 單次使用
            self.store.save(st)

    # ---------------------------------------------------------------- plumbing

    def _retry(self, fn: Callable[[], Any]) -> Any:
        p = self.policy
        delay = p.backoff_base_s
        for i in range(p.transient_attempts):
            try:
                return fn()
            except TransientError:
                if i == p.transient_attempts - 1:
                    raise
                self._sleep(min(delay, p.backoff_cap_s))
                delay *= 2
        raise AssertionError("unreachable")

    def _enter(self, st: RunState, to: Phase) -> None:
        st.phase = to
        st.phase_entered_at = self._now()
        st.history.append((to.value, st.phase_entered_at))

    def _settle(self, pr: int, outcome: _Outcome, st: RunState | None = None) -> StepResult:
        # 正常回傳：handler 的記憶體狀態 = 磁碟 + 尚未 save 的變更，必須以它為準；
        # 例外路徑（st 為 None）才從磁碟重讀，丟棄半成品變更，由 resume 對遠端 reconcile。
        cur = st if st is not None else self.store.load(self.repo, pr)
        cur.pause = None  # 本 tick 沒有撞 usage limit，前一次的暫停已結束
        if isinstance(outcome, _Advance):
            if cur.status == Status.DONE:
                cur.status_reason = ""
            else:
                self._enter(cur, outcome.to)
                cur.status, cur.status_reason = Status.ACTIVE, ""
        elif isinstance(outcome, _Wait):
            cur.status, cur.status_reason = Status.WAITING, outcome.reason
        else:
            cur.status, cur.status_reason = Status.NEEDS_HUMAN, outcome.reason
        self.store.save(cur)
        return StepResult(cur.status, cur.phase, cur.status_reason)

    def _pause(self, pr: int, e: UsageLimitError) -> StepResult:
        cur = self.store.load(self.repo, pr)
        if cur.pause is None:
            path = self._write_handover(cur, str(e))
            cur.pause = PauseInfo(reason=str(e), handover_path=str(path), at=self._now())
        cur.status, cur.status_reason = Status.PAUSED, "usage_limit"
        self.store.save(cur)
        return StepResult(cur.status, cur.phase, cur.status_reason)

    def _write_handover(self, st: RunState, reason: str) -> Path:
        self.handover_dir.mkdir(parents=True, exist_ok=True)
        path = self.handover_dir / f"pr{st.pr}-{int(self._now())}-{st.phase.value}.md"
        body = (
            f"# PR Autopilot 交班：PR #{st.pr}（{st.repo}）\n\n"
            f"- 暫停原因：{reason}\n"
            f"- 暫停時 phase：{st.phase.value}（round {st.round}）\n"
            f"- 已知 head：{st.head_sha}\n"
            f"- state 檔：{self.store.path(st.repo, st.pr)}\n\n"
            "## 如何繼續\n\n"
            f"limit 解除後執行 `uv run python -m tasks.pr_autopilot resume --pr {st.pr}`。\n"
            "runner 會重讀遠端狀態並從目前 phase 繼續，不會重複既有的 push／留言／issue／retro。\n"
        )
        path.write_text(body, encoding="utf-8")
        return path

    def _note(self, st: RunState, key: str, status: str, ref: str = "") -> None:
        st.effects[key] = EffectRecord(status=status, ref=ref)
        self.store.save(st)

    def _snap(self, st: RunState) -> PRSnapshot:
        """每個 handler 的第一個動作：重新 fetch PR（I3）。"""
        snap: PRSnapshot = self._retry(lambda: self.g.fetch_pr(st.pr))
        return snap

    def _job(self, st: RunState, key: str, spec: dict[str, Any]) -> JobSnapshot:
        """讀取 job；不存在才派發（job 本身就是冪等的 find）。可能仍是 dispatched。"""
        snap: JobSnapshot | None = self._retry(lambda: self.g.job(key))
        if snap is None:
            self._note(st, f"dispatch:{key}", "intent")
            self._retry(lambda: self.g.dispatch_job(key, spec))
            self._note(st, f"dispatch:{key}", "done")
            return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
        if snap.usage_limit:
            raise UsageLimitError(f"job {key} 回報 usage limit")
        return snap

    # --------------------------------------------------------------- handlers

    def _closed(self, snap: PRSnapshot) -> _Human | None:
        return _Human("pr_closed") if snap.state == "CLOSED" else None

    def _merged_generic(self, st: RunState) -> _Outcome:
        """PR 在非審查中心的 phase 被 merge：有未解 blocking finding 則走新 PR，否則直接 MERGED。"""
        open_blocking = [f for f in st.findings if f.status == FindingStatus.OPEN and f.blocking]
        if open_blocking and st.phase in _REVIEW_PHASES:
            st.merged_during_review = True
            return self._followup(st, "", "", open_blocking)
        return _Advance(Phase.MERGED)

    def _preflight(self, st: RunState) -> _Outcome:
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        branch = self._retry(self.g.current_branch)
        if branch != snap.branch and snap.state == "OPEN":
            return _Human("branch_mismatch")
        st.branch, st.base, st.head_sha = snap.branch, snap.base, snap.head_sha
        st.evidence["PREFLIGHT"] = {"head": snap.head_sha, "branch": snap.branch}
        self.store.save(st)
        if snap.state == "MERGED":
            return _Advance(Phase.MERGED)
        return _Advance(Phase.IMPLEMENT)

    def _implement(self, st: RunState) -> _Outcome:
        if st.evidence.get("IMPLEMENT", {}).get("adopt"):
            return _Advance(Phase.PUSH)
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        if snap.state == "MERGED":
            return _Advance(Phase.MERGED)
        key = f"pr{st.pr}:implement"
        job = self._job(st, key, {"kind": "implement", "pr": st.pr})
        if job.status == JobStatus.DISPATCHED:
            return _Wait("job_pending:implement")
        if job.status != JobStatus.DONE:
            return _Human(f"job_failed:{key}")
        st.evidence["IMPLEMENT"] = {"job": key, "new_head": job.new_head}
        return _Advance(Phase.PUSH)

    def _push_if_needed(self, st: RunState, snap: PRSnapshot) -> _Human | None:
        """共用 push 邏輯（I3）：snap 必為本 tick 剛 fetch 的結果。"""
        local = self._retry(self.g.local_head)
        if snap.head_sha == local:
            st.head_sha = local
            self.store.save(st)
            return None
        if snap.head_sha != st.head_sha:
            return _Human("stale_head")
        key = f"push:{local}"
        self._note(st, key, "intent")
        self._retry(lambda: self.g.push(st.branch, local))
        st.head_sha = local
        self._note(st, key, "done", local)
        return None

    def _push(self, st: RunState) -> _Outcome:
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        if snap.state == "MERGED":
            return _Advance(Phase.MERGED)
        if (h := self._push_if_needed(st, snap)) is not None:
            return h
        st.evidence["PUSH"] = {"head": st.head_sha}
        return _Advance(Phase.CI_REGISTERED)

    def _checks_for_head(self, st: RunState) -> list[CheckSnapshot]:
        checks = self._retry(lambda: self.g.list_checks(st.pr, st.head_sha))
        return [c for c in checks if c.head_sha == st.head_sha]

    def _ci_guard(self, st: RunState) -> _Outcome | None:
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        if snap.state == "MERGED":
            return self._merged_generic(st)
        if snap.head_sha != st.head_sha:
            return _Human("stale_head")
        return None

    def _ci_registered(self, st: RunState) -> _Outcome:
        if (early := self._ci_guard(st)) is not None:
            return early
        checks = self._checks_for_head(st)
        if not checks:
            if self._now() - st.phase_entered_at > self.policy.ci_registration_timeout_s:
                return _Human("ci_registration_timeout")
            return _Wait("ci_not_registered")
        st.ci_runs.append(
            CIRun(
                head_sha=st.head_sha,
                run_ids=[c.run_id for c in checks],
                check_names=[c.name for c in checks],
            )
        )
        return _Advance(Phase.CI_GREEN)

    def _ci_green(self, st: RunState) -> _Outcome:
        if (early := self._ci_guard(st)) is not None:
            return early
        checks = self._checks_for_head(st)
        if not checks:
            return _Wait("ci_not_registered")  # 已註冊過卻查無：仍不是失敗
        if any(c.bucket in ("fail", "cancel") for c in checks):
            if st.ci_fix_count >= self.policy.max_ci_fixes:
                return _Human("ci_fix_limit")
            key = f"pr{st.pr}:cifix:{st.ci_fix_count + 1}"
            st.evidence["FIXES_PUSHED"] = {"kind": "ci", "key": key}
            return _Advance(Phase.FIXES_PUSHED)
        if any(c.bucket == "pending" for c in checks):
            return _Wait("ci_pending")
        st.ci_runs[-1].conclusion = "pass"
        nxt = int(st.evidence.get("review", {}).get("next_round", st.round or 1))
        if nxt > self.policy.max_review_rounds:
            return _Human("circuit_breaker")  # 輪數已用滿，不可讓新程式碼無審查直通核准
        st.round = nxt
        return _Advance(Phase.REVIEW_ROUND)

    def _round_reviewed(self, st: RunState) -> bool:
        jobs = st.reviewers.get(str(st.round), {})
        return (
            st.round > 0
            and bool(jobs)
            and all(j.status != JobStatus.DISPATCHED for j in jobs.values())
        )

    def _absorb(self, st: RunState, findings: list[Finding]) -> None:
        by_id = {f.id: f for f in st.findings}
        for f in findings:
            old = by_id.get(f.id)
            if old is None:
                st.findings.append(f)
            elif old.status == FindingStatus.FIXED:
                old.status = FindingStatus.OPEN

    def _review_round(self, st: RunState) -> _Outcome:
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        merged = snap.state == "MERGED"
        if merged and not st.merged_during_review:
            st.merged_during_review = True
            self.store.save(st)
        rnd = str(st.round)
        if not merged and snap.head_sha != st.head_sha:
            return _Human("stale_head")  # review 結果綁在舊 head 上，不可摘要
        jobs = st.reviewers.setdefault(rnd, {})
        for voice in st.voices or self.policy.reviewers:
            key = f"pr{st.pr}:review:r{st.round}:{voice}"
            rj = jobs.get(voice)
            if rj is not None and rj.status != JobStatus.DISPATCHED:
                continue
            spec = {"kind": "review", "pr": st.pr, "round": st.round, "voice": voice}
            job = self._job(st, key, spec)
            if rj is None:
                jobs[voice] = ReviewerJob(dispatched_at=self._now())
                self.store.save(st)
            if job.status == JobStatus.DONE:
                self._absorb(st, job.findings)
                jobs[voice].status = JobStatus.DONE
                self.store.save(st)
            elif job.status in (JobStatus.FAILED, JobStatus.MISSING):
                jobs[voice].status = JobStatus.FAILED
                self.store.save(st)
        # I1：任一 reviewer 未結束就不摘要
        outstanding = [v for v, j in jobs.items() if j.status == JobStatus.DISPATCHED]
        if outstanding:
            timed_out = [
                v
                for v in outstanding
                if self._now() - jobs[v].dispatched_at > self.policy.reviewer_timeout_s
            ]
            if timed_out:
                for v in timed_out:
                    jobs[v].status = JobStatus.MISSING
                self.store.save(st)
                return _Human("reviewer_missing")
            return _Wait("reviewers_outstanding")
        if any(j.status in (JobStatus.MISSING, JobStatus.FAILED) for j in jobs.values()):
            return _Human("reviewer_missing")
        # 全部結束（done 或被人類 waive）：摘要，每輪一則（marker 冪等）
        marker = f"<!-- autopilot:review-summary pr={st.pr} round={st.round} -->"
        # pr-cycle-deep Step 5b 已張貼 checkpoint-final（首行 JSON 含 review_round）；
        # 採用它，不重複留言
        existing = self._retry(lambda: self.g.find_comment(st.pr, marker)) or self._retry(
            lambda: self.g.find_comment(st.pr, f'"review_round": {st.round},')
        )
        if existing is None:
            body = self._summary_body(st, marker)
            self._note(st, f"comment:r{st.round}", "intent")
            self._retry(lambda: self.g.post_comment(st.pr, body))
            self._note(st, f"comment:r{st.round}", "done")
        blocking = [f for f in st.findings if f.status == FindingStatus.OPEN and f.blocking]
        if not blocking:
            return _Advance(Phase.CONVERGED)
        if merged:
            return self._followup(st, "", "", blocking)
        if st.round >= self.policy.max_review_rounds:
            return _Human("circuit_breaker")
        st.evidence["FIXES_PUSHED"] = {
            "kind": "review",
            "key": f"pr{st.pr}:fix:r{st.round}",
            "findings": [f.id for f in blocking],
        }
        st.evidence.setdefault("review", {})["next_round"] = st.round + 1
        return _Advance(Phase.FIXES_PUSHED)

    def _summary_body(self, st: RunState, marker: str) -> str:
        lines = [marker, f"## Autopilot 審查摘要（第 {st.round} 輪）", ""]
        for f in st.findings:
            lines.append(f"- [{f.severity}] {f.id} {f.title}（{f.status}）")
        return "\n".join(lines)

    def _followup(
        self, st: RunState, base_ref: str, source_ref: str, findings: list[Finding]
    ) -> _Outcome:
        """I4：PR 已 merge，剩餘修正移到「從最新 main 建立」的新 PR；以 deterministic key 冪等。"""
        key = f"pr{st.pr}-followup"
        existing = self._retry(lambda: self.g.find_followup(key))
        if existing is None:
            self._note(st, f"followup:{key}", "intent")
            existing = self._retry(
                lambda: self.g.create_followup(key, base_ref, source_ref, findings)
            )
        for f in findings:
            f.status = FindingStatus.FOLLOWUP
        st.followup = Followup(key=key, pr=existing, finding_ids=[f.id for f in findings])
        self._note(st, f"followup:{key}", "done", str(existing))
        return _Advance(Phase.MERGED)

    def _followup_from_fix(self, st: RunState, agent_head: str, fixed: list[Finding]) -> _Outcome:
        """PR 已 merge 時決定 follow-up 的程式碼來源，且必須驗證。

        優先用 agent 回報的 new_head（已驗證為 40 位 SHA）；沒有回報才退回本機 HEAD，而且僅限
        checkout 仍在 PR 分支時——`gh pr merge --delete-branch` 會把 checkout 切到 main，
        那時的本機 HEAD 是 main 的 tip，不是修正。任何來源都必須是已審 head 的後代，否則會把
        整個 PR 反向套回去或搬到不相干的內容。
        """
        if agent_head:
            source = agent_head
        else:
            if self._retry(self.g.current_branch) != st.branch:
                return _Human("followup_source_unverified")
            source = self._retry(self.g.local_head)
        if source == st.head_sha:
            return _Human("fix_produced_no_commit")  # 沒有新 commit，不建空的 follow-up
        if not self._retry(lambda: self.g.is_ancestor(st.head_sha, source)):
            return _Human("followup_source_unverified")
        return self._followup(st, st.head_sha, source, fixed)

    def _fixes_pushed(self, st: RunState) -> _Outcome:
        ev = st.evidence.get("FIXES_PUSHED", {})
        key = str(ev["key"])
        kind = ev.get("kind", "review")
        job = self._job(st, key, {"kind": "cifix" if kind == "ci" else "fix", "pr": st.pr})
        snap = self._snap(st)  # I3：先讀 job、再 fetch PR，緊接在 push 之前
        if (c := self._closed(snap)) is not None:
            return c
        merged = snap.state == "MERGED"
        if merged and kind == "ci":
            return self._merged_generic(st)
        if job.status == JobStatus.DISPATCHED:
            return _Wait("job_pending:fix")
        if job.status != JobStatus.DONE:
            return _Human(f"job_failed:{key}")
        fixed = [f for f in st.findings if f.id in ev.get("findings", [])]
        if merged:
            st.merged_during_review = True
            return self._followup_from_fix(st, job.new_head, fixed)
        if (h := self._push_if_needed(st, snap)) is not None:
            return h
        for f in fixed:
            f.status = FindingStatus.FIXED
        if kind == "ci":
            st.ci_fix_count += 1
            if self._round_reviewed(st):  # 已審過一輪：cifix 的新程式碼必須再過一輪 review
                rev = st.evidence.setdefault("review", {})
                rev["next_round"] = max(int(rev.get("next_round", 0)), st.round + 1)
        return _Advance(Phase.CI_REGISTERED)

    def _converged(self, st: RunState) -> _Outcome:
        if (early := self._ci_guard(st)) is not None:
            return early
        checks = self._checks_for_head(st)
        if not checks:
            return _Wait("ci_not_registered")
        if any(c.bucket in ("fail", "cancel") for c in checks):
            return _Advance(Phase.CI_GREEN)
        if any(c.bucket == "pending" for c in checks):
            return _Wait("ci_pending")
        for f in st.findings:
            if f.status == FindingStatus.OPEN:
                f.status = FindingStatus.DEFERRED  # 非 blocking：Step 5c，合併前不建票
        return _Advance(Phase.MERGE_APPROVAL)

    def _merge_approval(self, st: RunState) -> _Outcome:
        snap = self._snap(st)
        if (c := self._closed(snap)) is not None:
            return c
        if snap.state == "MERGED":
            return _Advance(Phase.MERGED)
        if snap.head_sha != st.head_sha:
            st.approvals.clear()  # 核准綁 head SHA：head 變了即作廢
            self.store.save(st)
            return _Human("stale_head")
        needed = ["merge", *required_gates_for_files(snap.files, self.policy.gated_paths)]
        for gate in needed:
            a = st.approvals.get(gate)
            if a is None or a.head_sha != snap.head_sha:
                return _Human(f"awaiting_approval:{gate}")
        return _Wait("awaiting_merge")  # runner 永不 merge；等人類 merge 後由 re-fetch 觀察

    def _merged(self, st: RunState) -> _Outcome:
        snap = self._snap(st)
        if snap.state != "MERGED":
            return _Human("merge_not_observed")
        if not snap.merge_commit:
            return _Wait("merge_commit_pending")
        st.evidence["MERGED"] = {"merge_commit": snap.merge_commit}
        return _Advance(Phase.RETRO_WRITTEN)

    def _retro(self, st: RunState) -> _Outcome:
        if self._retry(lambda: self.g.retro_exists(st.pr)):
            st.evidence["RETRO_WRITTEN"] = {"adopted": True}
            return _Advance(Phase.FOLLOWUPS_FILED)
        key = f"pr{st.pr}:retro"
        job = self._job(st, key, {"kind": "retro", "pr": st.pr})
        if job.status == JobStatus.DISPATCHED:
            return _Wait("job_pending:retro")
        if job.status != JobStatus.DONE:
            return _Human(f"job_failed:{key}")
        st.evidence["RETRO_WRITTEN"] = {"job": key}
        return _Advance(Phase.FOLLOWUPS_FILED)

    def _followups(self, st: RunState) -> _Outcome:
        deferred = [f for f in st.findings if f.status == FindingStatus.DEFERRED]
        if deferred:  # Step 10b：每 PR 至多一張 issue，且只在 MERGED 之後
            marker = f"<!-- autopilot:followup pr={st.pr} -->"
            num = self._retry(lambda: self.g.find_issue(marker))
            if num is None:
                title = f"PR #{st.pr} 延後項目（{len(deferred)} 項）"
                body = marker + "\n" + "\n".join(f"- {f.id} {f.title}" for f in deferred)
                self._note(st, "issue", "intent")
                num = self._retry(lambda: self.g.create_issue(title, body))
            st.created_issues["pr"] = int(num)
            self._note(st, "issue", "done", str(num))
        return _Advance(Phase.CLEANED)

    def _cleaned(self, st: RunState) -> _Outcome:
        items = self._retry(lambda: self.g.cleanup_report(st.pr))
        if not items:
            st.status = Status.DONE
            return _Advance(Phase.CLEANED)
        a = st.approvals.get("cleanup")
        approved = set(a.scope.split(",")) if a else set()
        todo = [i for i in items if i in approved]  # #543：只刪核准當時列出的項目
        if not todo:
            st.approvals.pop("cleanup", None)
            st.cleanup_items = items
            self.store.save(st)
            return _Human("awaiting_approval:cleanup")
        self._note(st, "cleanup", "intent")
        self._retry(lambda: self.g.cleanup_apply(todo))
        self._note(st, "cleanup", "done", ",".join(todo))
        st.status = Status.DONE
        return _Advance(Phase.CLEANED)
