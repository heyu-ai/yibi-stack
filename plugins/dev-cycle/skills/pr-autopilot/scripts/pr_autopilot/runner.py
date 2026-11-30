"""決定性 runner：每個副作用 write-ahead、對遠端 probe、只做一次。

設計重點（見 references/state-machine.md）：

- 每個外部副作用都經過 ``Runner.effect``：先把 ``intent`` 存檔，再執行，最後存 ``done``。
  行程在任何一點被殺掉，下次 ``run()`` 看到 ``intent`` 但沒有 ``done`` 時，**先對遠端 probe**，
  確認沒落地才重做。
- 每個 phase handler 都可重入；handler 結束時以 ``_complete`` 在**同一次存檔**寫入 evidence
  並轉移 phase，所以不會出現「做完了但沒記錄」或「記錄了但沒轉移」。
- ``run()`` 遇到需要人類／agent／外部時間的地方就回傳（``waiting_*``），不在行程裡干等。
- 人類核准只能讀（``approvals.is_granted``）；寫入核准是 CLI 的事。
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from . import approvals
from .config import Config
from .invariants import (
    CIObservation,
    CIVerdict,
    NotFastForwardError,
    PushRefused,
    StalePushError,
    can_summarize,
    check_push_allowed,
    ci_verdict,
    outstanding_reviewers,
    require_merge_sha,
)
from .phases import Phase, can_transition
from .ports import (
    AgentResultError,
    CleanupError,
    FollowupConflict,
    GhError,
    HeadMovedError,
    LabelMissing,
    Ports,
    PRView,
    RetroUnavailable,
    UsageLimitReached,
    WorkRequest,
    WorkResult,
    WorktreeRemoval,
)
from .retry import RetriesExhausted, call_with_retry
from .state import State, StateStore, Status

Hook = Callable[[str], None]


class InvariantViolation(RuntimeError):
    """程式本身違反了 invariant（bug）；寧可中止也不要繼續。"""


class _Halt(Exception):  # noqa: N818 - 內部控制流程，狀態已存檔
    pass


class _Restart(Exception):  # noqa: N818 - 內部控制流程：phase 已改變，重新分派 handler
    pass


@dataclass(frozen=True)
class RunResult:
    phase: Phase
    status: Status
    reason: str | None = None


def classify_paths(paths: list[str]) -> list[str]:
    """PR 改到哪些「需要人類核准才能動作」的基礎設施：Terraform、資料庫 migration。"""
    kinds: set[str] = set()
    for path in paths:
        low = path.lower()
        if low.endswith((".tf", ".tfvars", ".tf.json", ".tfvars.json")):
            kinds.add("terraform_apply")
        if (
            "alembic/versions/" in low
            or "/migrations/" in low
            or low.startswith("migrations/")
            or "prisma/migrations" in low
        ):
            kinds.add("db_migration")
    return sorted(kinds)


class Runner:
    def __init__(
        self,
        store: StateStore,
        ports: Ports,
        config: Config,
        *,
        hooks: Hook | None = None,
        run_config: dict[str, Any] | None = None,
    ) -> None:
        self.store = store
        self.ports = ports
        self.config = config
        self.hooks = hooks
        self.run_config = run_config
        self.state: State
        self._slept = 0.0
        self._prev_pause: dict[str, Any] | None = None

    # =========================================================== 對外入口

    def run(self) -> RunResult:
        with self.store.lock():
            self._load_or_init()
            if self.state.status in (Status.DONE, Status.ABANDONED):
                return self._result()
            self._prev_pause = self.state.pause
            self.state.status = Status.RUNNING
            self.state.pause = None
            self._guarded_loop()
            return self._result()

    def _guarded_loop(self) -> None:
        try:
            self._loop()
        except _Halt:
            pass
        except UsageLimitReached as exc:
            self._pause_usage_limit(exc)
        except RetriesExhausted as exc:
            self._halt_quietly(Status.BLOCKED, "retries_exhausted", detail=str(exc))
        except HeadMovedError as exc:
            self._halt_quietly(
                Status.BLOCKED,
                "stale_head",
                detail=f"預期 {exc.expected}，實際 {exc.actual}",
                evidence={"event": "stale_head", "expected": exc.expected, "actual": exc.actual},
            )
        except AgentResultError as exc:
            self._halt_quietly(Status.BLOCKED, "invalid_data", detail=str(exc))
        except (GhError, CleanupError) as exc:
            self._halt_quietly(Status.BLOCKED, "fatal_error", detail=str(exc))
        except InvariantViolation:
            raise  # 程式 bug：不寫狀態，由 CLI 回報
        except (RuntimeError, ValueError, OSError) as exc:  # adapter 的環境與資料錯誤
            self._halt_quietly(Status.BLOCKED, "fatal_error", detail=f"{type(exc).__name__}: {exc}")

    def _halt_quietly(
        self,
        status: Status,
        reason: str,
        *,
        detail: str = "",
        evidence: dict[str, Any] | None = None,
    ) -> None:
        with contextlib.suppress(_Halt):
            self._halt(status, reason, detail=detail, evidence=evidence)

    def _result(self) -> RunResult:
        reason = self.state.pause.get("reason") if self.state.pause else None
        return RunResult(self.state.phase, self.state.status, reason)

    def _load_or_init(self) -> None:
        loaded = self.store.load()
        if loaded is not None:
            self.state = loaded
            if self.run_config is not None and self.run_config != loaded.run_config:
                loaded.run_config = self.run_config
                self._save()
            return
        self.state = State.new(
            repo=self.config.repo,
            branch=self.config.branch,
            base=self.config.base,
            pr=self.config.pr,
            run_config=self.run_config,
        )
        self.state.record("start", detail=self.config.branch, now=self._now())
        self._save()
        self._hook(f"phase:entered:{Phase.PREFLIGHT.value}")

    def _loop(self) -> None:
        handlers: dict[Phase, Callable[[], None]] = {
            Phase.PREFLIGHT: self._h_preflight,
            Phase.IMPLEMENT: self._h_implement,
            Phase.PUSH: self._h_push,
            Phase.CI_REGISTERED: self._h_ci_registered,
            Phase.CI_GREEN: self._h_ci_green,
            Phase.REVIEW_ROUND_N: self._h_review,
            Phase.FIXES_PUSHED: self._h_fixes,
            Phase.CONVERGED: self._h_converged,
            Phase.MERGE_APPROVAL: self._h_merge_approval,
            Phase.MERGED: self._h_merged,
            Phase.RETRO_WRITTEN: self._h_retro,
            Phase.FOLLOWUPS_FILED: self._h_followups,
            Phase.CLEANED: self._h_cleaned,
        }
        while self.state.status is not Status.DONE:
            try:
                handlers[self.state.phase]()
            except _Restart:
                continue

    # ============================================================ 基礎設施

    def _now(self) -> float:
        return self.ports.clock.now()

    def _hook(self, name: str) -> None:
        if self.hooks is not None:
            self.hooks(name)

    def _save(self) -> None:
        self._hook("persist:before")
        self.store.save(self.state)
        self._hook("persist:after")

    def _read(self, fn: Callable[[], Any]) -> Any:
        """唯讀呼叫：暫時性錯誤退避重試。"""
        return call_with_retry(fn, policy=self.config.retry, sleep=self.ports.clock.sleep)

    def effect(
        self,
        key: str,
        do: Callable[[], Any],
        *,
        probe: Callable[[], Any] | None = None,
    ) -> Any:
        """執行一個不可逆（或不該重複）的副作用，恰好一次。"""
        rec = self.state.effects.get(key)
        if rec is not None and rec["status"] == "done":
            return rec["result"]
        resumed = rec is not None
        if not resumed:
            self.state.effects[key] = {"status": "intent", "at": self._now()}
            self._save()
            self._hook(f"effect:intent:{key}")
        if resumed and probe is not None:
            found = self._read(probe)
            if found is not None:
                return self._finish(key, found)
        self._hook(f"effect:before:{key}")
        result = call_with_retry(
            do, policy=self.config.retry, sleep=self.ports.clock.sleep, probe=probe
        )
        self._hook(f"effect:after:{key}")
        return self._finish(key, result)

    def _finish(self, key: str, result: Any) -> Any:
        self.state.effects[key] = {"status": "done", "result": result, "at": self._now()}
        self._save()
        self._hook(f"effect:done:{key}")
        return result

    def _complete(
        self,
        evidence: dict[str, Any],
        to: Phase,
        *,
        merged_externally: bool = False,
        **updates: Any,
    ) -> None:
        """寫入本 phase 的 evidence 並轉移到 ``to``，同一次存檔。"""
        s = self.state
        if not can_transition(s.phase, to, merged_externally=merged_externally):
            raise InvariantViolation(f"非法轉移：{s.phase.value} -> {to.value}")
        s.evidence.setdefault(s.phase.value, []).append(evidence)
        s.record("transition", detail=f"{s.phase.value}->{to.value}", now=self._now())
        s.phase = to
        s.status = Status.RUNNING
        s.pause = None
        for name, value in updates.items():
            setattr(s, name, value)
        self._save()
        self._hook(f"phase:entered:{to.value}")

    def _halt(
        self,
        status: Status,
        reason: str,
        *,
        kind: str | None = None,
        detail: str = "",
        request: dict[str, Any] | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> NoReturn:
        s = self.state
        prev = self._prev_pause or {}
        s.status = status
        s.pause = {
            "reason": reason,
            "kind": kind,
            "detail": detail,
            "request": request or {},
            "at": self._now(),
        }
        if evidence is not None:
            s.evidence.setdefault(s.phase.value, []).append(evidence)
        if prev.get("reason") != reason or prev.get("kind") != kind or evidence is not None:
            s.record("halt", detail=f"{status.value}:{reason}:{detail}", now=self._now())
        self._save()
        raise _Halt

    def _need_approval(self, kind: str, request: dict[str, Any], detail: str) -> NoReturn:
        self._halt(
            Status.WAITING_HUMAN, "approval_required", kind=kind, detail=detail, request=request
        )

    def _wait(self, reason: str) -> None:
        """輪詢間隔；超過單次 run 的等待預算就把控制權還給呼叫端。"""
        interval = self.config.poll_interval_s
        if self._slept + interval > self.config.poll_budget_s:
            self._halt(Status.WAITING_EXTERNAL, reason, detail=f"輪詢預算 {self._slept:.0f}s 用盡")
        self.ports.clock.sleep(interval)
        self._slept += interval

    # ------------------------------------------------------------ usage limit

    def _pause_usage_limit(self, exc: UsageLimitReached) -> None:
        s = self.state
        s.status = Status.PAUSED_USAGE_LIMIT
        s.pause = {
            "reason": "usage_limit",
            "kind": None,
            "detail": str(exc),
            "request": {"resets_at": exc.resets_at},
            "at": self._now(),
        }
        s.record("halt", detail=f"usage_limit:{exc}", now=self._now())
        try:
            s.pause["handover"] = self.ports.handover.write(s.pr, self._handover_text(str(exc)))
        except OSError as err:
            s.pause["handover_error"] = str(err)
        self._save()

    def _handover_text(self, detail: str) -> str:
        s = self.state
        done = sorted(k for k, v in s.effects.items() if v["status"] == "done")
        pending = sorted(k for k, v in s.effects.items() if v["status"] != "done")
        pr = f"#{s.pr}" if s.pr is not None else "（尚未建立）"
        cmd = f"{self.config.resume_command} run --branch {s.branch} --repo {s.repo}"
        lines = [
            "# PR autopilot 交班：撞到額度上限，已暫停",
            "",
            f"- PR：{pr}　分支：{s.branch}　base：{s.base}",
            f"- 目前 phase：{s.phase.value}　status：{s.status.value}　round：{s.round}",
            f"- head：{s.head_sha or '-'}　reviewed_head：{s.reviewed_head or '-'}",
            f"- 暫停原因：{detail}",
            f"- 已完成的副作用（{len(done)}）：{', '.join(done) or '無'}",
            f"- 進行中、尚未確認落地（{len(pending)}）：{', '.join(pending) or '無'}"
            "（resume 時會先對遠端 probe，不會重做已落地的寫入）",
            "",
            "## 下一步",
            "",
            f"額度恢復後執行：`{cmd}`",
            "",
            "狀態檔在 git common dir，不會隨 worktree 清理消失；",
            "重跑不會重複 push、留言、建票或寫 retro。",
        ]
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------ live PR

    def _live(self) -> PRView:
        pr = self.state.pr
        assert pr is not None
        view: PRView = self._read(lambda: self.ports.github.view_pr(pr))
        return view

    def _guard_live(self) -> PRView:
        """每次 push、merge 與輪詢前 re-fetch：已 merge／已關閉／head 被動過都要立刻處理。"""
        live = self._live()
        if live.state == "MERGED":
            self._external_merge(live)
            raise _Restart
        if live.state == "CLOSED":
            self._abandon_closed()
        head = self.state.head_sha
        if head and live.head_sha != head:
            self._stale(head, live.head_sha)
        return live

    def _stale(self, expected: str, actual: str) -> NoReturn:
        detail = f"預期 {expected}，實際 {actual}；不自動採信新 head，需人類 accept-head"
        evidence = {"event": "stale_head", "expected": expected, "actual": actual}
        try:
            self._restore_label()  # 請求 merge 時撤掉的 label：沒審過的新 head 要重新擋住
        except (GhError, RetriesExhausted, OSError) as exc:
            # 貼回失敗不可蓋掉 stale_head（accept-head 只認它）；effect 停在 intent，之後的 run 再試
            error = f"{exc} {getattr(exc, 'stderr', '')}".strip()
            evidence["label_restore_error"] = error
            detail += (
                f"。review label 貼回失敗（{error}），PR 目前可能沒有被它擋住 merge；"
                "之後的 run 會再試"
            )
        self._halt(Status.BLOCKED, "stale_head", detail=detail, evidence=evidence)

    def _abandon_closed(self) -> NoReturn:
        self._remove_label()
        self._halt(Status.ABANDONED, "pr_closed", detail="PR 已關閉且未 merge；不再推送")

    def _remove_label(self) -> None:
        pr = self.state.pr
        if pr is None:
            return
        label = self.config.review_label

        def do() -> dict[str, str]:
            try:
                self.ports.github.set_label(pr, label, False)
            except LabelMissing:
                return {"status": "missing"}
            return {"status": "removed"}

        self.state.effects.pop("label:add", None)  # 之後可能要貼回
        self.effect("label:remove", do)

    def _restore_label(self) -> None:
        """label 曾為了 merge 撤掉（或貼回做到一半被中斷）就貼回去。"""
        effects = self.state.effects
        if "label:remove" in effects or effects.get("label:add", {}).get("status") == "intent":
            self._add_label()

    # ======================================================= mid-review merge

    def _external_merge(self, live: PRView) -> None:
        """review 期間 PR 被 merge：不推任何東西；未推送的修復改開新 PR，其餘改列 follow-up。"""
        s = self.state
        s.merge_commit = live.merge_commit
        s.merged_at = live.merged_at
        s.merged_mid_review = s.phase is not Phase.PREFLIGHT
        pushed = s.head_sha
        result = self._fix_result()
        reported_done = result is not None and result.ok
        source, delivered = self._unpushed_fix(pushed, live, reported_done=reported_done)
        failed = result is not None and not result.ok
        abandoned: str | None = None
        if source is not None and failed:
            # 回報失敗的修復不搬成 follow-up；findings 改走 carryover
            abandoned, source = source, None
        if source is None and not delivered and result is not None and result.ok:
            self._halt(
                Status.BLOCKED,
                "followup_source_unverified",
                detail=(
                    f"修復已回報完成，但在本機分支 {s.branch} 上找不到 {pushed} 之後的 commit。"
                    f"請把分支指回修復 commit（git branch -f {s.branch} <sha>，"
                    "可查 reflog）後重跑；"
                    "若確實沒有修復，把該 fix 的結果檔改為 ok=false 後重跑"
                ),
            )
        unpushed = source is not None
        # 回報失敗代表 findings 沒有解決，即使部分 commit 已併入也要繼續追蹤
        findings = [] if delivered and not failed else self._pending_findings()
        followup: dict[str, Any] | None = None
        if source is not None and pushed:
            followup = self._open_followup(pushed, source, findings)
        elif findings:
            s.carryover = [*s.carryover, *[f for f in findings if f not in s.carryover]]
        self._complete(
            {
                "event": "external_merge",
                "merge_commit": live.merge_commit,
                "unpushed_fix": unpushed,
                "findings": findings,
                "followup_pr": followup["pr"] if followup else None,
                **({"abandoned_commit": abandoned} if abandoned else {}),
            },
            Phase.MERGED,
            merged_externally=True,
            followup=followup,
        )

    def _unpushed_fix(
        self, pushed: str | None, live: PRView, *, reported_done: bool
    ) -> tuple[str | None, bool]:
        """回傳（尚未送達的修復 commit, 修復是否已在 merge 內容裡）。

        讀 PR 分支的 ref，不讀目前 checkout 的 HEAD：人類 merge 之後 checkout 通常已切到 base，
        或停在別的分支上。
        """
        s, git = self.state, self.ports.git
        if not pushed:
            return None, False
        self._read(git.fetch)
        local: str | None = self._read(lambda: git.local_branch_sha(s.branch))
        if local is None or local == pushed:
            return None, False
        # 先要求 local 是已推送 head 的後代：退回 base 或分岔的分支不能證明任何修復
        if not self._read(lambda: git.is_ancestor(pushed, local)):
            return None, False
        # 只是 head 的祖先（head 又前進）要有修復回報完成才算：否則會把沒人修的 findings 清掉
        if local == live.head_sha or (reported_done and self._contained_in(local, live.head_sha)):
            return None, True
        # 後代卻落在 base 上、又不是被 merge 的 head 或它的祖先（例如 merge commit 之後
        # 重設到 base）：分不出修復有沒有進去，當成找不到，由呼叫端停下
        if self._read(lambda: git.is_ancestor(local, f"origin/{s.base}")):
            return None, False
        return local, False

    def _contained_in(self, commit: str, merged_head: str) -> bool:
        """``commit`` 是否可證明包含在被 merge 的 head 裡。

        本機沒有那個 head 物件（squash 且遠端分支已刪）時 git 判不了：當成無法證明。
        """
        try:
            return bool(self._read(lambda: self.ports.git.is_ancestor(commit, merged_head)))
        except GhError:
            return False

    def _fix_result(self) -> WorkResult | None:
        """進行中修復的交辦結果；沒有修復或 agent 尚未回報時回 None。"""
        fix = self.state.fix
        if not fix:
            return None
        key = self._fix_key(fix)
        res: WorkResult | None = self._read(lambda: self.ports.agent.collect(key))
        return res

    def _fix_key(self, fix: dict[str, Any]) -> str:
        """交辦目錄由同一個 repo 的所有 PR 共用，``seq`` 卻每個 PR 從 1 起算。"""
        s = self.state
        return f"fix:pr-{s.pr}:{s.branch}:{fix['seq']}"

    def _pending_findings(self) -> list[str]:
        s = self.state
        if s.fix:
            return [str(f) for f in s.fix.get("findings", [])]
        agg = s.findings.get(str(s.round))
        if s.phase is Phase.REVIEW_ROUND_N and agg:
            return [str(f) for f in agg.get("blocking", [])]
        return []

    def _open_followup(self, pushed: str, local: str, findings: list[str]) -> dict[str, Any]:
        s = self.state
        git, gh = self.ports.git, self.ports.github
        pr = s.pr
        assert pr is not None
        name = f"followup/pr-{pr}-fixes"
        self._read(git.fetch)  # 從「剛 fetch 的」最新 base 分支建分支
        base_ref = f"origin/{s.base}"
        paths = self._read(lambda: git.diff_paths(pushed, local))

        def make() -> str:
            return git.create_followup_branch(
                name=name, from_ref=base_ref, source_ref=local, since_ref=pushed, paths=paths
            )

        def done() -> str | None:
            return git.followup_branch_sha(
                name=name, from_ref=base_ref, source_ref=local, since_ref=pushed
            )

        try:
            sha = self.effect(f"followup-branch:{pr}", make, probe=done)
        except FollowupConflict as exc:
            self._halt(Status.BLOCKED, "followup_conflict", detail=str(exc))
        self.effect(
            f"push:{name}:{sha}",
            lambda: git.push(name),
            probe=lambda: sha if git.remote_branch_sha(name) == sha else None,
        )
        body = self._followup_body(pr, findings)
        created = self.effect(
            f"pr-create:{name}",
            lambda: _pr_ref(
                gh.create_pr(
                    branch=name,
                    base=s.base,
                    title=f"fix: follow-up of #{pr} review findings",
                    body=body,
                )
            ),
            probe=lambda: _pr_ref(gh.find_pr_by_head(name)),
        )
        child = int(created["number"])
        self.effect(f"child-state:{child}", lambda: self._init_child(child, name, sha, body))
        return {"pr": child, "branch": name, "findings": findings, "head": sha}

    @staticmethod
    def _followup_body(pr: int, findings: list[str]) -> str:
        acs = (
            "\n".join(f"- AC-{i}: {f} 已修復" for i, f in enumerate(findings, 1)) or "- AC-1: 待補"
        )
        return (
            "## Review Contract\n"
            "### Goal\n"
            f"修復 PR #{pr} 在 merge 前尚未推送的 review findings。\n"
            "### Non-goals\n"
            f"- 不改動 PR #{pr} 已 merge 的內容。\n"
            "### Accepted Residual Risks\n"
            "- （無；autopilot 擬稿，待人類確認）\n"
            "### Acceptance Criteria\n"
            f"{acs}\n"
            "### Follow-ups\n"
            "- （無）\n"
        )

    def _init_child(self, child: int, branch: str, head: str, body: str) -> dict[str, Any]:
        """子 PR 的獨立狀態檔：從 PUSH 起跑，Review Contract 要先經人類確認。"""
        sibling = self.store.sibling(child)
        if sibling.load() is None:
            sibling.save(
                State.new(
                    repo=self.state.repo,
                    branch=branch,
                    base=self.state.base,
                    pr=child,
                    head_sha=head,
                    phase=Phase.PUSH,
                    parent={"pr": self.state.pr},
                    pr_body=body,
                )
            )
        return {"state_file": str(sibling.path)}

    # ============================================================= handlers

    def _h_preflight(self) -> None:
        s, cfg, git, gh = self.state, self.config, self.ports.git, self.ports.github
        self._read(git.fetch)
        branch = self._read(git.current_branch)
        if branch in (cfg.base, "main", "master"):
            self._halt(Status.BLOCKED, "wrong_branch", detail=f"目前在 base 分支 {branch}")
        self._require_checkout()
        if not self._read(git.is_clean):
            self._halt(Status.BLOCKED, "dirty_worktree", detail="工作樹有未提交或 untracked 的內容")
        s.head_sha = self._read(git.head)
        view: PRView | None = self._read(lambda: gh.find_pr_by_head(branch))
        if view is not None:
            s.pr = view.number
        ahead = self._read(lambda: git.commits_ahead(cfg.base))
        head = s.head_sha
        infra = classify_paths(self._read(lambda: git.changed_paths(cfg.base, head)))
        evidence = {
            "branch": branch,
            "head": s.head_sha,
            "pr": s.pr,
            "commits_ahead": ahead,
            "infra": infra,
        }
        if view is not None and view.state == "MERGED":
            s.merge_commit = view.merge_commit
            s.merged_at = view.merged_at
            self._complete(evidence, Phase.MERGED, merged_externally=True)
            return
        target = Phase.PUSH if (view is not None or ahead > 0) else Phase.IMPLEMENT
        self._complete(evidence, target)

    def _require_checkout(self) -> None:
        """merge 前的寫入讀的是目前 checkout 的 HEAD，推的是 ``state.branch``：兩者必須是同一個。

        merge 之後不檢查（從 base 分支接續是正常用法）。
        """
        current = self._read(self.ports.git.current_branch)
        if current != self.state.branch:
            if self.state.pr is not None:  # merge 之後 checkout 常已切走：先認出 merge
                live = self._live()
                if live.state == "MERGED":
                    self._external_merge(live)
                    raise _Restart
            self._halt(
                Status.BLOCKED,
                "wrong_branch",
                detail=f"目前 checkout 是 {current}，這個流程的分支是 {self.state.branch}",
            )

    # -- agent 工作（LLM 判斷的步驟：實作、修復、彙整、retro）

    def _submit(
        self, kind: str, key: str, payload: dict[str, object], *, effect_key: str | None = None
    ) -> None:
        request = WorkRequest(kind=kind, key=key, payload=payload)
        self.effect(effect_key or f"agent:{key}", lambda: self.ports.agent.submit(request))

    def _collect(self, key: str) -> WorkResult:
        res: WorkResult | None = self._read(lambda: self.ports.agent.collect(key))
        return self._require_ok(key, res)

    def _require_ok(self, key: str, res: WorkResult | None) -> WorkResult:
        if res is None:
            self._halt(Status.WAITING_AGENT, "agent_work", detail=key)
        if not res.ok:
            self._halt(Status.BLOCKED, "agent_failed", detail=f"{key}: {res.payload}")
        return res

    def _h_implement(self) -> None:
        s, cfg, git = self.state, self.config, self.ports.git
        key = f"implement:{s.branch}"
        self._submit("implement", key, {"branch": s.branch, "base": cfg.base})
        self._collect(key)
        self._require_checkout()
        ahead = self._read(lambda: git.commits_ahead(cfg.base))
        if ahead < 1 or not self._read(git.is_clean):
            self._halt(Status.BLOCKED, "implement_incomplete", detail=f"commits_ahead={ahead}")
        head = self._read(git.head)
        self._complete(
            {"commits_ahead": ahead, "head": head, "agent_key": key}, Phase.PUSH, head_sha=head
        )

    # -- PUSH

    def _pr_body(self) -> str:
        return self.config.pr_body or self.state.pr_body or ""

    def _h_push(self) -> None:
        s, cfg, git, gh = self.state, self.config, self.ports.git, self.ports.github
        self._require_checkout()
        request = {"body_sha256": hashlib.sha256(self._pr_body().encode("utf-8")).hexdigest()}
        if not approvals.is_granted(s, "review_contract", payload=request):
            self._need_approval(
                "review_contract", request, "Review Contract 需人類確認後才可 push／建 PR"
            )
        branch = s.branch
        head = self._read(git.head)
        remote: str | None = self._read(lambda: git.remote_branch_sha(branch))
        pushed = False
        if remote != head:
            if s.pr is not None:
                live = self._guard_live_for_push(remote)
                self._push_checked(expected=live.head_sha, local=head)
            self.effect(
                f"push:{branch}:{head}",
                lambda: git.push(branch),
                probe=lambda: head if git.remote_branch_sha(branch) == head else None,
            )
            remote = self._read(lambda: git.remote_branch_sha(branch))
            if remote != head:
                self._halt(Status.BLOCKED, "push_not_landed", detail=f"遠端 {remote}，本地 {head}")
            pushed = True
        s.head_sha = head
        if s.pr is None:
            created = self.effect(
                f"pr-create:{branch}",
                lambda: _pr_ref(
                    gh.create_pr(
                        branch=branch,
                        base=cfg.base,
                        title=cfg.pr_title or f"{branch}",
                        body=self._pr_body(),
                    )
                ),
                probe=lambda: _pr_ref(gh.find_pr_by_head(branch)),
            )
            s.pr = int(created["number"])
        note = self._add_label()
        evidence: dict[str, Any] = {
            "head": head,
            "remote_sha": remote,
            "pr": s.pr,
            "pushed": pushed,
        }
        if note:
            evidence["note"] = note
        self._complete(evidence, Phase.CI_REGISTERED, head_sha=head)

    def _guard_live_for_push(self, remote: str | None) -> PRView:
        """PR 已存在時的 push 前 re-fetch；與 ``_guard_live`` 相同，但以遠端實際 head 當基準。"""
        live = self._live()
        if live.state == "MERGED":
            self._external_merge(live)
            raise _Restart
        if live.state == "CLOSED":
            self._abandon_closed()
        if remote is not None and live.head_sha != remote:
            self._stale(remote, live.head_sha)
        return live

    def _push_checked(self, *, expected: str, local: str) -> None:
        live = self._live()
        try:
            check_push_allowed(
                expected_head=expected,
                live=live,
                local_head=local,
                is_ancestor=self.ports.git.is_ancestor,
            )
        except StalePushError as exc:
            self._stale(exc.expected, exc.actual)
        except NotFastForwardError as exc:
            self._halt(Status.BLOCKED, "not_fast_forward", detail=str(exc))
        except PushRefused as exc:
            self._halt(Status.BLOCKED, "push_refused", detail=str(exc))

    def _add_label(self) -> str:
        pr = self.state.pr
        assert pr is not None
        label = self.config.review_label

        def do() -> dict[str, str]:
            try:
                self.ports.github.set_label(pr, label, True)
            except LabelMissing:
                return {"status": "missing"}
            return {"status": "added"}

        self.state.effects.pop("label:remove", None)  # merge 前要能再撤一次
        result = self.effect("label:add", do)
        if result["status"] == "missing":
            return (
                f"本 repo 沒有 {label} 阻擋機制（label 未定義）；"
                "review 期間不會被 Review Gate 擋 merge"
            )
        return ""

    # -- CI

    def _observe_ci(self, head: str) -> CIVerdict:
        s, cfg = self.state, self.config
        pr = s.pr
        assert pr is not None
        snap = self._read(lambda: self.ports.github.checks(pr, head))
        now = self._now()
        entry = s.ci.setdefault(head, {"started_at": now, "observations": [], "run_ids": []})
        entry["observations"].append(
            {"at": now, "checks": [[c.name, c.bucket] for c in snap.checks]}
        )
        ids = set(entry["run_ids"]) | {c.run_id for c in snap.checks if c.run_id}
        entry["run_ids"] = sorted(ids | set(snap.run_ids))
        self._save()
        observations = [
            CIObservation(at=o["at"], checks=tuple((n, b) for n, b in o["checks"]))
            for o in entry["observations"]
        ]
        return ci_verdict(
            observations,
            now=now,
            started_at=entry["started_at"],
            settle_s=cfg.ci_settle_s,
            stable_polls=cfg.ci_stable_polls,
            register_deadline_s=cfg.ci_register_deadline_s,
            timeout_s=cfg.ci_timeout_s,
            required=cfg.required_checks,
        )

    def _head(self) -> str:
        head = self.state.head_sha
        if not head:
            raise InvariantViolation("head_sha 未知")
        return head

    def _h_ci_registered(self) -> None:
        head = self._head()
        self._restore_label()  # accept-head 退回重驗時
        while True:
            self._guard_live()
            verdict = self._observe_ci(head)
            if verdict.kind == "never_registered":
                self._halt(Status.BLOCKED, "ci_never_registered", detail=verdict.detail)
            if verdict.kind != "not_registered":
                entry = self.state.ci[head]
                names = sorted({n for n, _ in entry["observations"][-1]["checks"]})
                self._complete(
                    {"head": head, "names": names, "run_ids": entry["run_ids"]}, Phase.CI_GREEN
                )
                return
            self._wait("ci_pending")

    def _h_ci_green(self) -> None:
        s = self.state
        head = self._head()
        while True:
            self._guard_live()
            verdict = self._observe_ci(head)
            entry = s.ci[head]
            names = sorted({n for n, _ in entry["observations"][-1]["checks"]})
            evidence = {"head": head, "names": names, "run_ids": entry["run_ids"]}
            if verdict.kind == "green":
                if s.skip_review:
                    self._complete(evidence, Phase.CONVERGED, skip_review=False)
                    return
                bump = s.round == 0 or s.pending_round_bump
                self._complete(
                    evidence,
                    Phase.REVIEW_ROUND_N,
                    round=s.round + 1 if bump else s.round,
                    pending_round_bump=False,
                )
                return
            if verdict.kind == "failed":
                if s.ci_fix_count >= self.config.max_ci_fixes:
                    self._halt(
                        Status.BLOCKED,
                        "ci_fix_limit",
                        detail=(
                            f"已派修 {s.ci_fix_count} 次仍失敗：{', '.join(verdict.names)}；"
                            "請人類修復並推送，再 accept-head"
                        ),
                    )
                seq = s.fix_seq + 1
                fix = {"kind": "ci_fix", "findings": list(verdict.names), "seq": seq}
                self._complete(
                    {**evidence, "failed": list(verdict.names)},
                    Phase.FIXES_PUSHED,
                    fix=fix,
                    fix_seq=seq,
                    ci_fix_count=s.ci_fix_count + 1,
                )
                return
            if verdict.kind in ("timeout", "never_registered"):
                self._halt(Status.BLOCKED, f"ci_{verdict.kind}", detail=verdict.detail)
            self._wait("ci_pending")

    # -- review

    def _h_review(self) -> None:
        s, cfg = self.state, self.config
        head = self._head()
        rnd = s.round
        rk = str(rnd)
        jobs = s.reviewers.setdefault(rk, {})
        if (self._prev_pause or {}).get("reason") == "no_successful_voice":
            self._reset_failed_reviewers(jobs, rnd, head)  # 上次全部失敗，這次重跑就是重試
        for voice in cfg.voices:
            job_id = self.effect(
                f"dispatch:{rnd}:{voice}:{head}",
                lambda v=voice: self.ports.reviewers.dispatch(voice=v, round=rnd, head_sha=head),
            )
            jobs.setdefault(
                voice,
                {
                    "id": job_id,
                    "state": "running",
                    "result_present": False,
                    "reason": "",
                    "report_sha256": None,
                    "dispatched_at": self._now(),
                },
            )
        self._save()
        self._collect_reviews(jobs, rnd)
        successes = [v for v, j in jobs.items() if j["state"] == "success" and j["result_present"]]
        if not successes:
            self._halt(
                Status.WAITING_HUMAN,
                "no_successful_voice",
                detail=(
                    "沒有任何 reviewer 成功；排除原因後再執行一次 run 會重派失敗的聲部"
                    "（人類宣告不可用的聲部除外），或改流程"
                ),
            )
        agg = self._aggregate(rnd, head, jobs)
        # invariant 1：未收齊所有 reviewer 結果，不得彙整或貼 summary
        if not can_summarize(jobs, cfg.voices):
            raise InvariantViolation("仍有 reviewer 未回報，卻要貼 review summary")
        self._guard_live()
        comment_id = self._post_summary(rnd, head, jobs, agg)
        blocking = list(agg["blocking"])
        evidence = {
            "round": rnd,
            "head": head,
            "voices": {v: j["state"] for v, j in jobs.items()},
            "comment_id": comment_id,
            "blocking": blocking,
        }
        if not blocking:
            self._complete(evidence, Phase.CONVERGED, reviewed_head=head)
        elif rnd < cfg.max_rounds:
            self._start_fix(evidence, blocking, pending_round_bump=True)
        else:
            self._circuit_breaker(evidence, rnd, head, blocking)

    def _reset_failed_reviewers(self, jobs: dict[str, dict[str, Any]], rnd: int, head: str) -> None:
        """清掉失敗聲部的 job、dispatch effect 與 adapter 端紀錄，讓下面重新派出。

        人類宣告 ``unavailable`` 的聲部不重派。
        """
        failed = [voice for voice, job in jobs.items() if job["state"] == "failed"]
        if not failed:
            return
        self._guard_live()  # PR 已 merge／關閉或 head 變了就不必重派
        for voice in failed:
            job_id = str(jobs[voice]["id"])
            self.ports.reviewers.reset(job_id)
            self.state.effects.pop(f"dispatch:{rnd}:{voice}:{head}", None)
            del jobs[voice]
        self.state.record("redispatch", detail=f"round {rnd}: {', '.join(failed)}", now=self._now())
        self._save()

    def _start_fix(self, evidence: dict[str, Any], findings: list[str], **updates: Any) -> None:
        seq = self.state.fix_seq + 1
        fix = {"kind": "review_fix", "findings": findings, "seq": seq, "round": self.state.round}
        self._complete(evidence, Phase.FIXES_PUSHED, fix=fix, fix_seq=seq, **updates)

    def _circuit_breaker(
        self, evidence: dict[str, Any], rnd: int, head: str, blocking: list[str]
    ) -> None:
        ruling = self.state.rulings.get(str(rnd))
        # 裁決只涵蓋人類當時看到的那個 head 與那組 findings；任一不同就重新請人類裁決
        if ruling is None or (ruling.get("head_sha"), ruling.get("findings")) != (head, blocking):
            self._halt(
                Status.WAITING_HUMAN,
                "circuit_breaker",
                detail=f"第 {rnd} 輪結束仍有 blocking findings，不開第三輪；請人類裁決",
                request={
                    "round": rnd,
                    "head_sha": head,
                    "findings": blocking,
                    "choices": ["false_positive", "continue_fixing", "redesign"],
                },
            )
        choice = ruling["choice"]
        if choice == "false_positive":
            self._complete({**evidence, "ruling": ruling}, Phase.CONVERGED, reviewed_head=head)
        elif choice == "continue_fixing":
            self._start_fix({**evidence, "ruling": ruling}, blocking, skip_review=True)
        else:
            self._halt(Status.ABANDONED, "redesign", detail=ruling.get("statement", ""))

    def _collect_reviews(self, jobs: dict[str, dict[str, Any]], rnd: int) -> None:
        cfg = self.config
        while True:
            self._guard_live()
            for job in jobs.values():
                if self._terminal(job):
                    continue
                st = self._read(lambda j=job: self.ports.reviewers.poll(j["id"]))
                job.update(
                    {
                        "state": st.state,
                        "result_present": st.result_present,
                        "reason": st.reason,
                        "report_sha256": st.report_sha256,
                    }
                )
            self._save()
            out = outstanding_reviewers(jobs, cfg.voices)
            if not out:
                return
            oldest = min(jobs[voice]["dispatched_at"] for voice in out)
            if self._now() - oldest > cfg.reviewer_timeout_s:
                self._halt(
                    Status.WAITING_HUMAN,
                    "reviewer_outstanding",
                    detail=(
                        f"逾時仍未回報：{', '.join(out)}；不自動降級，請 mark-unavailable 或重試"
                    ),
                    request={"voices": out, "round": rnd},
                )
            self._wait("reviewers_pending")

    @staticmethod
    def _terminal(job: dict[str, Any]) -> bool:
        if job["state"] == "success":
            return bool(job["result_present"])
        if job["state"] == "failed":
            return True
        return job["state"] == "unavailable" and bool(str(job["reason"]).strip())

    def _aggregate(self, rnd: int, head: str, jobs: dict[str, dict[str, Any]]) -> dict[str, Any]:
        s = self.state
        rk = str(rnd)
        if rk in s.findings:
            return s.findings[rk]
        key = f"aggregate:{rnd}:{head}"
        payload = {
            "round": rnd,
            "head_sha": head,
            "pr": s.pr,
            "voices": {
                v: {k: j.get(k) for k in ("id", "state", "reason", "report_sha256")}
                for v, j in jobs.items()
            },
        }
        self._submit("aggregate", key, payload)
        res = self._collect(key)
        blocking = res.payload.get("blocking")
        deferred = res.payload.get("deferred", [])
        for name, value in (("blocking", blocking), ("deferred", deferred)):
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                self._halt(
                    Status.BLOCKED,
                    "invalid_data",
                    detail=f"{key} 的 payload.{name} 必須是字串陣列，收到 {value!r}",
                )
        agg = {
            "blocking": blocking,
            "deferred": deferred,
            "summary": str(res.payload.get("summary", "")),
        }
        s.findings[rk] = agg
        self._save()
        return agg

    def _post_summary(
        self, rnd: int, head: str, jobs: dict[str, dict[str, Any]], agg: dict[str, Any]
    ) -> str:
        s, gh = self.state, self.ports.github
        pr = s.pr
        assert pr is not None
        marker = f"<!-- pr-autopilot:pr-{pr}:round-{rnd}:{head} -->"
        lines = [marker, f"## Review summary — round {rnd}", f"head: `{head}`", "", agg["summary"]]
        blocking_lines = [f"- {f}" for f in agg["blocking"]] or ["- （無）"]
        deferred_lines = [f"- {f}" for f in agg["deferred"]] or ["- （無）"]
        lines += ["", "### Blocking", *blocking_lines]
        lines += ["", "### Deferred", *deferred_lines]
        unavailable = [
            f"- {v}: {j['state']} — {j['reason']}"
            for v, j in jobs.items()
            if j["state"] in ("failed", "unavailable")
        ]
        if unavailable:
            lines += ["", "### Voices unavailable", *unavailable]
        body = "\n".join(lines) + "\n"

        def probe() -> dict[str, str] | None:
            # 公開 repo 任何人都能貼含標記的留言：只認「自己」貼的（作者 == 目前登入的帳號）
            viewer = gh.viewer_login()
            for c in gh.list_comments(pr):
                if marker in c.body and (viewer is None or c.author == viewer):
                    return {"id": c.id}
            return None

        res = self.effect(
            f"comment:round-{rnd}:{head}", lambda: {"id": gh.post_comment(pr, body)}, probe=probe
        )
        return str(res["id"])

    # -- fixes

    def _h_fixes(self) -> None:
        s, git = self.state, self.ports.git
        fix = s.fix
        if fix is None:
            raise InvariantViolation("FIXES_PUSHED 但沒有 fix 請求")
        key = self._fix_key(fix)
        self._submit(
            str(fix["kind"]),
            key,
            {"findings": fix["findings"], "head_sha": s.head_sha, "round": s.round},
        )
        result = self._fix_result()
        if result is not None and not result.ok:
            # PR 已 merge 時 ok=false 不是死路：先處理 merge，沒 merge 才停在 agent_failed
            live = self._live()
            if live.state == "MERGED":
                self._external_merge(live)
                raise _Restart
        self._require_ok(key, result)
        live = self._live()
        if live.state == "MERGED":  # 先處理 merge：此時目前 checkout 的 HEAD 不代表任何事
            self._external_merge(live)
            raise _Restart
        self._require_checkout()
        local = self._read(git.head)
        expected = self._head()
        if local == expected:
            self._halt(Status.BLOCKED, "no_fix_commit", detail="agent 回報完成，但沒有新的 commit")
        if not self._read(git.is_clean):
            self._halt(Status.BLOCKED, "dirty_worktree", detail="修復後工作樹不乾淨")
        branch = s.branch
        push_key = f"push:{branch}:{local}"
        remote = self._read(lambda: git.remote_branch_sha(branch))
        if remote == local:
            # 前一次 run 的 push 已落地、但 done 還沒記錄就被中斷：遠端 head 是「我們自己推的」，
            # 不是 stale。仍要確認 PR 沒被 merge／關閉，然後以 probe 收尾，不再推第二次。
            live = self._live()
            if live.state == "MERGED":
                self._external_merge(live)
                raise _Restart
            if live.state == "CLOSED":
                self._abandon_closed()
            if push_key in s.effects:
                self.effect(push_key, lambda: git.push(branch), probe=lambda: local)
        else:
            live = self._guard_live()  # 已 merge → 改開新 PR；head 被動過 → stale
            self._push_checked(expected=expected, local=local)
            self.effect(
                push_key,
                lambda: git.push(branch),
                probe=lambda: local if git.remote_branch_sha(branch) == local else None,
            )
        remote = self._read(lambda: git.remote_branch_sha(branch))
        if remote != local:
            self._halt(Status.BLOCKED, "push_not_landed", detail=f"遠端 {remote}，本地 {local}")
        self._complete(
            {
                "kind": fix["kind"],
                "from_head": expected,
                "to_head": local,
                "findings": fix["findings"],
                "live_head": live.head_sha,
            },
            Phase.CI_REGISTERED,
            head_sha=local,
            fix=None,
        )

    # -- 收斂與 merge

    def _h_converged(self) -> None:
        s = self.state
        head = self._head()
        needs_human = s.reviewed_head != head
        if needs_human:
            request = {
                "reviewed_head": s.reviewed_head,
                "head_sha": head,
                # 沒有可沿用的已審 head（accept-head 之後）時，讓人類看整個 PR 的差異
                "diff_range": f"{s.reviewed_head or f'origin/{s.base}'}..{head}",
            }
            if not approvals.is_granted(s, "human_review", payload=request):
                self._need_approval(
                    "human_review", request, "此 head 沒有經過 mob review；需人類看過修正 diff"
                )
        self._complete(
            {"reviewed_head": s.reviewed_head, "head": head, "human_review": needs_human},
            Phase.MERGE_APPROVAL,
        )

    def _h_merge_approval(self) -> None:
        s, cfg, git = self.state, self.config, self.ports.git
        head = self._head()
        live = self._guard_live()
        if live.is_draft:
            self._halt(Status.BLOCKED, "pr_is_draft", detail="PR 仍是 draft；需人類決定是否 ready")
        if live.merge_state in ("DIRTY", "BEHIND"):
            self._halt(
                Status.BLOCKED, "needs_base_update", detail=f"mergeStateStatus={live.merge_state}"
            )
        self._recheck_ci(head)
        # 比的是 state 綁定的 PR head，不是目前 checkout 的 HEAD；讀不到該 commit 就停在 blocked
        self._read(git.fetch)
        infra = classify_paths(self._read(lambda: git.changed_paths(cfg.base, head)))
        for kind in infra:  # merge 核准不涵蓋 apply／migration：各自要人類明確核准
            infra_request = {"head_sha": head, "infra": infra, "kind": kind}
            if not approvals.is_granted(s, kind, payload=infra_request):
                self._need_approval(
                    kind,
                    infra_request,
                    f"此 PR 改到需要 {kind} 的檔案；需人類核准後才進 merge 核准",
                )
        request = {
            "head_sha": head,
            "ci_run_ids": s.ci[head]["run_ids"],
            "infra": infra,
            "round": s.round,
            "reviewed_head": s.reviewed_head,
        }
        if not approvals.is_granted(s, "merge", payload=request, require_extras=("version_bump",)):
            detail = "需人類核准 merge，並提供 version_bump 決定（none|patch|minor|major）"
            if approvals.is_granted(s, "merge", payload=request):
                detail = "merge 核准缺少 version_bump 決定"
            self._need_approval("merge", request, detail)
        evidence: dict[str, Any] = {
            "head": head,
            "approval": s.approvals["merge"],
            "infra": infra,
        }
        if cfg.merge_mode == "auto" and self.ports.merger.auto:
            evidence["mode"] = "auto"
        else:
            pr = s.pr
            assert pr is not None
            evidence["mode"] = "manual"
            evidence["instruction"] = self.ports.merger.instruction(pr, head)
        self._complete(evidence, Phase.MERGED)

    def _recheck_ci(self, head: str) -> None:
        """核准前再即時看一次 CI：review 期間 head 的結論可能已改變。"""
        while True:
            verdict = self._observe_ci(head)
            if verdict.kind == "green":
                return
            if verdict.kind in ("failed", "timeout", "never_registered"):
                self._halt(Status.BLOCKED, "ci_not_green", detail=verdict.detail)
            self._wait("ci_pending")

    def _h_merged(self) -> None:
        s, cfg = self.state, self.config
        pr = s.pr
        assert pr is not None
        live = self._live()
        if live.state == "CLOSED":
            self._abandon_closed()
        if live.state == "OPEN":
            self._merge_open(live)
            raise _Restart
        try:
            merge_sha = require_merge_sha(live.merge_commit)
        except ValueError as exc:
            self._halt(Status.BLOCKED, "merge_sha_missing", detail=str(exc))
        s.merge_commit = merge_sha
        s.merged_at = live.merged_at
        self._remove_label()
        # merge 已經發生、無法撤銷：核准綁的是 head，若實際被 merge 的 head 不同就**大聲記錄**
        approval = s.approvals.get("merge")
        approved = approval.get("head_sha") if approval else None
        merged_head = live.head_sha
        if approved is not None and merged_head != approved:
            s.record(
                "warn",
                detail=f"merge 的 head {merged_head} 與核准的 head {approved} 不同",
                now=self._now(),
            )
        self._complete(
            {
                "merge_commit": merge_sha,
                "merged_at": live.merged_at,
                "merged_mid_review": s.merged_mid_review,
                "mode": cfg.merge_mode,
                "approved_head": approved,
                "merged_head": merged_head,
                "head_matches_approval": None if approved is None else merged_head == approved,
            },
            Phase.RETRO_WRITTEN,
            merge_commit=merge_sha,
            merged_at=live.merged_at,
        )

    def _merge_open(self, live: PRView) -> NoReturn | None:
        s, cfg = self.state, self.config
        pr = s.pr
        assert pr is not None
        head = self._head()
        if live.head_sha != head:
            self._stale(head, live.head_sha)
        if not approvals.is_granted(s, "merge", require_extras=("version_bump",)):
            self._need_approval("merge", {"head_sha": head}, "merge 核准已失效（head 變動）")
        merger = self.ports.merger
        # 有 Review Gate 的 repo 以此 label 擋 merge：請求 merge 之前就要撤掉，否則兩邊互等
        self._remove_label()
        if cfg.merge_mode == "auto" and merger.auto:
            gh = self.ports.github
            key = f"merge:{pr}:{head}"
            sent = (s.effects.get(key) or {}).get("status") == "done"
            self.effect(
                key,
                lambda: merger.merge(pr, head),
                probe=lambda: {"merged": True} if gh.view_pr(pr).state == "MERGED" else None,
            )
            if sent:  # 指令送過了、PR 仍 OPEN（merge queue、狀態延遲）：輪詢，不重送也不空轉
                self._wait("merge_pending")
            return None
        instruction = merger.instruction(pr, head)
        self._halt(
            Status.WAITING_HUMAN,
            "awaiting_manual_merge",
            detail=instruction,
            request={"instruction": instruction, "head_sha": head},
        )

    # -- merge 之後

    def _h_retro(self) -> None:
        s = self.state
        pr = s.pr
        assert pr is not None
        found = self._find_retro(pr)
        if found is None:
            key = f"retro:pr-{pr}"
            self._submit(
                "retro",
                key,
                {"pr": pr, "project": s.repo.split("/")[-1], "merge_commit": s.merge_commit},
                effect_key=key,
            )
            self._collect(key)
            found = self._find_retro(pr)
            if found is None:
                self._halt(
                    Status.BLOCKED, "retro_not_found", detail="agent 回報完成，但讀不回 retro"
                )
        self._complete({"retro_id": found, "pr": pr}, Phase.FOLLOWUPS_FILED)

    def _find_retro(self, pr: int) -> str | None:
        try:
            found: str | None = self._read(lambda: self.ports.retro.find(pr))
        except RetroUnavailable as exc:
            self._halt(Status.BLOCKED, "retro_unavailable", detail=str(exc))
        return found

    def _h_followups(self) -> None:
        s, cfg, gh = self.state, self.config, self.ports.github
        pr = s.pr
        assert pr is not None
        deferred: list[str] = []
        for rk in sorted(s.findings):
            deferred += [d for d in s.findings[rk]["deferred"] if d not in deferred]
        deferred += [c for c in s.carryover if c not in deferred]
        if not deferred:
            self._complete({"issue": None, "reason": "沒有需追蹤的延後項目"}, Phase.CLEANED)
            return
        merge_sha = require_merge_sha(s.merge_commit)  # invariant：沒有已核實的 merge SHA 不建票
        source = f"來源：PR #{pr}（merge commit {merge_sha}）"
        body = source + "\n\n" + "\n".join(f"- {d}" for d in deferred) + "\n"
        title = deferred[0][:80]

        def probe() -> dict[str, int] | None:
            viewer = gh.viewer_login()  # 同上：第三方 issue 即使首行相同也不算數
            for issue in gh.list_issues(s.merged_at):
                if issue.body.startswith(source) and (viewer is None or issue.author == viewer):
                    return {"number": issue.number}
            return None

        res = self.effect(
            f"issue:pr-{pr}",
            lambda: {"number": gh.create_issue(title=title, body=body, labels=cfg.deferred_labels)},
            probe=probe,
        )
        self._complete({"issue": res["number"], "source": source}, Phase.CLEANED)

    def _h_cleaned(self) -> None:
        s = self.state
        branch = s.branch
        cleaner = self.ports.cleaner
        report = self._read(cleaner.report)
        outcome = "gone"
        detail = ""
        hint = ""
        if branch in report.safe:
            removals = self._read(lambda: cleaner.inventory(branch))
            request = {
                "branches": [branch],
                "worktrees": [{"path": w.path, "ignored": list(w.ignored)} for w in removals],
            }
            if not approvals.is_granted(s, "destructive_cleanup", payload=request):
                self._need_approval(
                    "destructive_cleanup", request, _cleanup_detail(branch, removals)
                )

            def probe() -> dict[str, Any] | None:
                rep = cleaner.report()
                present = (*rep.safe, *rep.keep, *rep.blocked, *rep.review)
                if branch in present:
                    return None
                return {
                    "deleted": [branch],
                    "kept": [],
                    "ok": True,
                    "detail": "probe：分支已不存在",
                }

            def do() -> dict[str, Any]:
                res = cleaner.apply([branch])
                return {
                    "deleted": list(res.deleted),
                    "kept": list(res.kept),
                    "ok": res.ok,
                    "detail": res.detail,
                }

            key = f"cleanup:{branch}"
            cached = s.effects.get(key, {})
            if cached.get("status") == "done" and not cached["result"]["ok"]:
                del s.effects[key]  # 失敗的清理不算做過：人類排除問題後重跑要能再執行
            result = self.effect(key, do, probe=probe)
            if not result["ok"]:
                self._halt(Status.BLOCKED, "cleanup_failed", detail=str(result["detail"]))
            outcome = "deleted" if branch in result["deleted"] else "kept"
            detail = str(result["detail"])
        elif branch in (*report.keep, *report.blocked, *report.review):
            outcome = "kept"
            hint = (
                "呼叫端所在分支與被 lock 的 worktree 一律保留；"
                "請從主 repo 目錄執行 /clean-wt 完成清理"
            )
        s.evidence.setdefault(Phase.CLEANED.value, []).append(
            {"outcome": outcome, "detail": detail, "hint": hint, "branch": branch}
        )
        s.status = Status.DONE
        s.pause = None
        s.record("done", detail=f"cleanup:{outcome}", now=self._now())
        self._save()


def _cleanup_detail(branch: str, removals: tuple[WorktreeRemoval, ...]) -> str:
    """給人類看的清理清單：核准前要看得到實際會消失的東西。"""
    lines = [f"clean_wt.sh --apply --only {branch}（只刪此 PR 的分支）", f"分支：{branch}"]
    if not removals:
        lines.append("worktree：無")
    for w in removals:
        lines.append(f"worktree：{w.path}（{len(w.ignored)} 個 ignored 檔案會一併刪除）")
        lines.extend(f"  {name}" for name in w.ignored)
    return "\n".join(lines)


def _pr_ref(view: PRView | None) -> dict[str, Any] | None:
    """effect 結果必須是可 JSON 序列化的純資料。"""
    if view is None:
        return None
    return {"number": view.number, "url": view.url}
