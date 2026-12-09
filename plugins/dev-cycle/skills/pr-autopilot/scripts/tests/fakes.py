"""測試用的記憶體 fake world。

同時實作 autopilot 的所有 ports，並提供故障注入：

- ``world.fault(point, exc, times=1, after_effect=False)``：在指定 port 呼叫丟出例外；
  ``after_effect=True`` 代表「副作用已落地才丟例外」（例如 504 但留言其實已送出）。
- ``world.on(point, fn, nth=1)``：在第 n 次呼叫該 port 之前，由「外部行為者」改動世界
  （例如另一個人 push、PR 被人 merge）。
- ``world.counts``：每種不可逆副作用實際發生的次數，用來斷言「恰好一次」。
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pr_autopilot import approvals
from pr_autopilot.config import Config
from pr_autopilot.ports import (
    CheckRun,
    ChecksSnapshot,
    CleanupReport,
    CleanupResult,
    Comment,
    FollowupConflict,
    GhError,
    Issue,
    JobStatus,
    Ports,
    PRView,
    WorkRequest,
    WorkResult,
    WorktreeRemoval,
)
from pr_autopilot.retry import RetryPolicy
from pr_autopilot.state import StateStore


class SimulatedCrash(BaseException):  # noqa: N818 - 刻意繼承 BaseException，避免被 except Exception 吞掉
    """測試用的行程中斷；繼承 BaseException，不會被 runner 的 except Exception 攔截。"""


class FakeClock:
    def __init__(self) -> None:
        self.t = 1_000_000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


@dataclass
class _Fault:
    point: str
    exc: BaseException
    times: int
    after_effect: bool


@dataclass
class _Trigger:
    point: str
    fn: Callable[[FakeWorld], None]
    nth: int
    when: Callable[[FakeWorld], bool] | None = None
    fired: bool = False


PR_NUMBER = 101
BRANCH = "feat/x"
REPO = "acme/widgets"
VIEWER = "autopilot"  # 目前登入的 gh 帳號；autopilot 自己貼的留言與建的 issue 都是這個作者


def make_config(**over: Any) -> Config:
    base: dict[str, Any] = {
        "repo": REPO,
        "branch": BRANCH,
        "base": "main",
        "pr_title": "feat: x",
        "pr_body": "## Review Contract\n### Goal\nship x\n",
        "voices": ("claude", "codex"),
        "poll_interval_s": 30.0,
        "ci_settle_s": 60.0,
        "ci_stable_polls": 2,
        "ci_register_deadline_s": 600.0,
        "ci_timeout_s": 7200.0,
        "reviewer_timeout_s": 3600.0,
        "poll_budget_s": 1e9,  # 預設不因輪詢預算提早回傳；專屬測試才縮小
        "retry": RetryPolicy(max_attempts=4, base=1.0, factor=2.0, cap=30.0),
    }
    base.update(over)
    return Config(**base)


# ---------------------------------------------------------------- the world


class FakeWorld:
    def __init__(self, tmp: Path, *, pr_exists: bool = False, commits: int = 1) -> None:
        self.tmp = tmp
        self.clock = FakeClock()
        self.counts: Counter[str] = Counter()
        self.log: list[str] = []
        self.calls: Counter[str] = Counter()
        self._faults: list[_Fault] = []
        self._triggers: list[_Trigger] = []

        self.branch = BRANCH
        self.base = "main"
        self.clean = True
        self.parent: dict[str, str | None] = {"b0": None}
        self.origin_main = "b0"
        self.local_head = "b0"
        self.fetched_main = "b0"
        self.remote_branch: dict[str, str] = {}
        self.local_branches: set[str] = {BRANCH}
        self.changed_paths: list[str] = ["src/x.py"]
        self.changed_paths_by_head: dict[str, list[str]] = {}
        self.commit_seq = 0
        for _ in range(commits):
            self.local_head = self._commit(self.local_head)

        self.prs: dict[int, dict[str, Any]] = {}
        self.issues: list[Issue] = []
        self.retros: dict[int, str] = {}
        self.human_merge_pending = False
        self.merge_instruction_given = False

        # CI：依 head SHA 取劇本；每呼叫一次推進一格，最後一格重複。
        self.ci_default: list[list[tuple[str, str]]] = [
            [],
            [("lint", "pending")],
            [("lint", "pending"), ("test", "pending")],
            [("lint", "pass"), ("test", "pending")],
            [("lint", "pass"), ("test", "pass")],
        ]
        self.ci_by_head: dict[str, list[list[tuple[str, str]]]] = {}
        self._ci_pos: Counter[str] = Counter()

        # reviewers：每個 (voice, round) 的 poll 劇本
        self.review_plan: dict[int, dict[str, Any]] = {
            1: {"blocking": ["F1: 缺少錯誤處理"], "deferred": ["D1: 命名不一致"]},
            2: {"blocking": [], "deferred": []},
        }
        self.reviewer_plan: dict[tuple[str, int], list[JobStatus]] = {}
        self._reviewer_pos: Counter[str] = Counter()
        self.job_heads: dict[str, str] = {}

        self.agent_latency_polls = 1
        self._agent_polls: Counter[str] = Counter()
        self.agent_done: dict[str, WorkResult] = {}
        self.agent_requests: dict[str, WorkRequest] = {}

        self.cleanup_safe: set[str] = set()
        self.cleanup_keep: set[str] = set()
        self.cleanup_worktrees: dict[str, list[tuple[str, list[str]]]] = {}
        self.handovers: list[str] = []
        self.branch_heads: dict[str, str] = {}
        self.followup: dict[str, Any] | None = None

        if pr_exists:
            self.remote_branch[BRANCH] = self.local_head
            self._new_pr(BRANCH, self.local_head)

        self.github = _GitHub(self)
        self.git = _Git(self)
        self.reviewers = _Reviewers(self)
        self.agent = _Agent(self)
        self.retro = _Retro(self)
        self.cleaner = _Cleaner(self)
        self.merger = _Merger(self, auto=False)
        self.handover = _Handover(self)

    # -- helpers
    def _commit(self, parent: str) -> str:
        self.commit_seq += 1
        sha = f"c{self.commit_seq}"
        self.parent[sha] = parent
        return sha

    def _new_pr(self, branch: str, head: str, *, number: int | None = None) -> int:
        number = number or (PR_NUMBER + len(self.prs))
        self.prs[number] = {
            "number": number,
            "state": "OPEN",
            "head": head,
            "head_ref": branch,
            "base_ref": "main",
            "draft": False,
            "merge_state": "CLEAN",
            "merge_commit": None,
            "comments": [],
            "labels": set(),
        }
        return number

    @property
    def pr(self) -> dict[str, Any]:
        return self.prs[PR_NUMBER]

    def ports(self, *, auto_merge: bool = False) -> Ports:
        self.merger = _Merger(self, auto=auto_merge)
        return Ports(
            github=self.github,
            git=self.git,
            reviewers=self.reviewers,
            agent=self.agent,
            retro=self.retro,
            cleaner=self.cleaner,
            merger=self.merger,
            clock=self.clock,
            handover=self.handover,
        )

    # -- fault / trigger plumbing
    def fault(
        self, point: str, exc: BaseException, *, times: int = 1, after_effect: bool = False
    ) -> None:
        self._faults.append(_Fault(point, exc, times, after_effect))

    def on(
        self,
        point: str,
        fn: Callable[[FakeWorld], None],
        *,
        nth: int = 1,
        when: Callable[[FakeWorld], bool] | None = None,
    ) -> None:
        """在 ``point`` 被呼叫前觸發外部行為者。

        預設在第 nth 次呼叫觸發；給 ``when`` 則在第一次 ``when(world)`` 為真的呼叫觸發。
        """
        self._triggers.append(_Trigger(point, fn, nth, when))

    def call(self, point: str, effect: Callable[[], Any]) -> Any:
        self.calls[point] += 1
        for trig in self._triggers:
            if trig.point != point or trig.fired:
                continue
            due = trig.when(self) if trig.when is not None else self.calls[point] == trig.nth
            if due:
                trig.fired = True
                trig.fn(self)
        fault = next((f for f in self._faults if f.point == point and f.times > 0), None)
        if fault and not fault.after_effect:
            fault.times -= 1
            raise fault.exc
        result = effect()
        if fault and fault.after_effect:
            fault.times -= 1
            raise fault.exc
        return result

    # -- external actors
    def external_push(self) -> str:
        """另一個人把 commit 推到 PR 分支（遠端 head 前進，本地不知道）。"""
        sha = self._commit(self.pr["head"])
        self.pr["head"] = sha
        self.remote_branch[BRANCH] = sha
        self.log.append(f"external_push:{sha}")
        return sha

    def inject_comment(self, pr: int, body: str, author: str) -> None:
        """第三方（公開 repo 任何人）貼的留言；不計入 autopilot 的 counts。"""
        self.prs[pr]["comments"].append(
            {"id": f"x{len(self.prs[pr]['comments'])}", "body": body, "author": author}
        )

    def inject_issue(self, body: str, author: str) -> None:
        self.issues.append(
            Issue(number=800 + len(self.issues), title="spoof", body=body, author=author)
        )

    def external_merge(self) -> None:
        self.origin_main = self._commit(self.origin_main)
        self.pr["state"] = "MERGED"
        self.pr["merge_commit"] = self.origin_main
        self.log.append("external_merge")

    def human_merge(self) -> None:
        if self.pr["state"] == "OPEN":
            self.counts["human_merge"] += 1
            self.external_merge()

    def summary(self) -> dict[str, int]:
        keys = (
            "push",
            "pr_create",
            "label_add",
            "label_remove",
            "comment",
            "issue_create",
            "retro_write",
            "merge",
            "cleanup_delete",
            "followup_branch",
            "push_to_base",
        )
        return {k: self.counts[k] for k in keys}


# ----------------------------------------------------------------- facades


class _GitHub:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def _view(self, pr: dict[str, Any]) -> PRView:
        return PRView(
            number=pr["number"],
            state=pr["state"],
            head_sha=pr["head"],
            head_ref=pr["head_ref"],
            base_ref=pr["base_ref"],
            is_draft=pr["draft"],
            merge_state=pr["merge_state"],
            merge_commit=pr["merge_commit"],
            url=f"https://github.com/{REPO}/pull/{pr['number']}",
        )

    def view_pr(self, pr: int) -> PRView:
        def effect() -> PRView:
            if self.w.merge_instruction_given and self.w.human_merge_pending:
                self.w.human_merge_pending = False
                self.w.human_merge()
            if pr not in self.w.prs:
                raise GhError("Could not resolve to a PullRequest", stderr="GraphQL: not found")
            return self._view(self.w.prs[pr])

        return self.w.call("github.view_pr", effect)  # type: ignore[no-any-return]

    def find_pr_by_head(self, branch: str) -> PRView | None:
        def effect() -> PRView | None:
            matches = [
                p for p in self.w.prs.values() if p["head_ref"] == branch and p["state"] != "CLOSED"
            ]
            if not matches:
                return None
            return self._view(max(matches, key=lambda p: p["number"]))

        return self.w.call("github.find_pr_by_head", effect)  # type: ignore[no-any-return]

    def create_pr(self, *, branch: str, base: str, title: str, body: str) -> PRView:
        def effect() -> PRView:
            if any(p["head_ref"] == branch and p["state"] == "OPEN" for p in self.w.prs.values()):
                raise GhError("a pull request already exists", stderr="already exists")
            head = self.w.remote_branch.get(branch)
            if head is None:
                raise GhError("head branch not on remote", stderr="Head sha can't be blank")
            self.w.counts["pr_create"] += 1
            n = self.w._new_pr(branch, head)
            return self._view(self.w.prs[n])

        return self.w.call("github.create_pr", effect)  # type: ignore[no-any-return]

    def checks(self, pr: int, head_sha: str) -> ChecksSnapshot:
        def effect() -> ChecksSnapshot:
            script = self.w.ci_by_head.get(head_sha, self.w.ci_default)
            pos = self.w._ci_pos[head_sha]
            self.w._ci_pos[head_sha] += 1
            row = script[min(pos, len(script) - 1)]
            runs = tuple(
                CheckRun(name=n, bucket=b, run_id=f"run-{head_sha}-{n}" if b != "pending" else None)
                for n, b in row
            )
            return ChecksSnapshot(head_sha=head_sha, checks=runs)

        return self.w.call("github.checks", effect)  # type: ignore[no-any-return]

    def list_comments(self, pr: int) -> list[Comment]:
        def effect() -> list[Comment]:
            return [
                Comment(id=c["id"], body=c["body"], author=c.get("author", ""))
                for c in self.w.prs[pr]["comments"]
            ]

        return self.w.call("github.list_comments", effect)  # type: ignore[no-any-return]

    def viewer_login(self) -> str | None:
        return VIEWER

    def post_comment(self, pr: int, body: str) -> str:
        def effect() -> str:
            self.w.counts["comment"] += 1
            cid = f"cm{self.w.counts['comment']}"
            self.w.prs[pr]["comments"].append({"id": cid, "body": body, "author": VIEWER})
            return cid

        return self.w.call("github.post_comment", effect)  # type: ignore[no-any-return]

    def list_issues(self, since: str | None = None) -> list[Issue]:
        return self.w.call("github.list_issues", lambda: list(self.w.issues))  # type: ignore[no-any-return]

    def create_issue(self, *, title: str, body: str, labels: tuple[str, ...]) -> int:
        def effect() -> int:
            self.w.counts["issue_create"] += 1
            n = 900 + self.w.counts["issue_create"]
            self.w.issues.append(Issue(number=n, title=title, body=body, author=VIEWER))
            return n

        return self.w.call("github.create_issue", effect)  # type: ignore[no-any-return]

    def set_label(self, pr: int, label: str, present: bool) -> None:
        def effect() -> None:
            labels = self.w.prs[pr]["labels"]
            if present and label not in labels:
                labels.add(label)
                self.w.counts["label_add"] += 1
            if not present and label in labels:
                labels.discard(label)
                self.w.counts["label_remove"] += 1

        self.w.call("github.set_label", effect)


class _Git:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def current_branch(self) -> str:
        return self.w.branch

    def head(self) -> str:
        return self.w.local_head

    def is_clean(self) -> bool:
        return self.w.clean

    def fetch(self) -> None:
        def effect() -> None:
            self.w.counts["fetch"] += 1
            self.w.fetched_main = self.w.origin_main

        self.w.call("git.fetch", effect)

    def remote_branch_sha(self, branch: str) -> str | None:
        return self.w.call("git.remote_branch_sha", lambda: self.w.remote_branch.get(branch))  # type: ignore[no-any-return]

    def push(self, branch: str) -> None:
        def effect() -> None:
            if branch in ("main", self.w.base):
                self.w.counts["push_to_base"] += 1
                raise AssertionError("autopilot 試圖推到 base 分支")
            self.w.counts["push"] += 1
            head = self.w.branch_heads.get(branch, self.w.local_head)
            self.w.remote_branch[branch] = head
            for p in self.w.prs.values():
                if p["head_ref"] == branch and p["state"] == "OPEN":
                    p["head"] = head

        self.w.call("git.push", effect)

    def commits_ahead(self, base: str) -> int:
        n, cur = 0, self.w.local_head
        while cur is not None and cur != self.w.origin_main and cur in self.w.parent:
            n += 1
            cur = self.w.parent[cur]
        return n

    def changed_paths(self, base: str, head: str) -> list[str]:
        if head not in self.w.parent:  # 真實 adapter：讀不到的 commit 是錯誤，不是空清單
            raise GhError("git diff 失敗", stderr=f"fatal: bad revision {head}")
        return list(self.w.changed_paths_by_head.get(head, self.w.changed_paths))

    def diff_paths(self, since_ref: str, until_ref: str) -> list[str]:
        return list(self.w.changed_paths)

    def local_branch_sha(self, name: str) -> str | None:
        if name == self.w.branch:  # 目前 checkout 的分支：ref 就是 HEAD
            return self.w.local_head
        return self.w.branch_heads.get(name)

    def followup_branch_sha(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str
    ) -> str | None:
        done = self.w.followup
        if done and done["name"] == name and done["source"] == source_ref:
            return self.w.branch_heads.get(name)
        if name in self.w.branch_heads:
            raise FollowupConflict(f"本機已有同名分支 {name}")
        return None

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        cur: str | None = (
            self.w.origin_main if descendant == f"origin/{self.w.base}" else descendant
        )
        while cur is not None:
            if cur == ancestor:
                return True
            cur = self.w.parent.get(cur)
        return False

    def create_followup_branch(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str, paths: list[str]
    ) -> str:
        def effect() -> str:
            self.followup_branch_sha(
                name=name, from_ref=from_ref, source_ref=source_ref, since_ref=since_ref
            )
            if from_ref != f"origin/{self.w.base}":  # 真實 adapter 的行為
                raise ValueError(f"follow-up 必須從 origin/{self.w.base} 建立，收到 {from_ref!r}")
            if self.w.fetched_main != self.w.origin_main:
                raise AssertionError("follow-up 從過期的 origin/main 建立（沒有先 fetch）")
            # 真實 adapter 以獨立 worktree 建立，不動目前 checkout；fake 同樣不切換 branch／local_head
            self.w.counts["followup_branch"] += 1
            sha = self.w._commit(self.w.fetched_main)
            self.w.local_branches.add(name)
            self.w.branch_heads[name] = sha
            self.w.followup = {
                "name": name,
                "paths": list(paths),
                "head": sha,
                "source": source_ref,
                "since": since_ref,
            }
            return sha

        return self.w.call("git.create_followup_branch", effect)  # type: ignore[no-any-return]


class _Reviewers:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def dispatch(self, *, voice: str, round: int, head_sha: str) -> str:
        def effect() -> str:
            job = f"job-{voice}-{round}-{head_sha}"
            if job not in self.w.job_heads:
                self.w.counts[f"dispatch:{voice}"] += 1
                self.w.job_heads[job] = head_sha
            return job

        return self.w.call("reviewers.dispatch", effect)  # type: ignore[no-any-return]

    def poll(self, job_id: str) -> JobStatus:
        def effect() -> JobStatus:
            _, voice, rnd, _head = job_id.split("-", 3)
            plan = self.w.reviewer_plan.get(
                (voice, int(rnd)),
                [JobStatus(state="running"), JobStatus(state="success", result_present=True)],
            )
            pos = self.w._reviewer_pos[job_id]
            self.w._reviewer_pos[job_id] += 1
            return plan[min(pos, len(plan) - 1)]

        return self.w.call("reviewers.poll", effect)  # type: ignore[no-any-return]

    def reset(self, job_id: str) -> None:
        def effect() -> None:
            self.w.job_heads.pop(job_id, None)
            self.w._reviewer_pos.pop(job_id, None)

        self.w.call("reviewers.reset", effect)


class _Agent:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def submit(self, request: WorkRequest) -> str:
        def effect() -> str:
            if request.key not in self.w.agent_requests:
                self.w.counts[f"agent_submit:{request.kind}"] += 1
                self.w.agent_requests[request.key] = request
            return request.key

        return self.w.call("agent.submit", effect)  # type: ignore[no-any-return]

    def collect(self, key: str) -> WorkResult | None:
        def effect() -> WorkResult | None:
            if key in self.w.agent_done:
                return self.w.agent_done[key]
            self.w._agent_polls[key] += 1
            if self.w._agent_polls[key] <= self.w.agent_latency_polls:
                return None
            req = self.w.agent_requests[key]
            result = self._perform(req)
            self.w.agent_done[key] = result
            return result

        return self.w.call("agent.collect", effect)  # type: ignore[no-any-return]

    def _perform(self, req: WorkRequest) -> WorkResult:
        w = self.w
        if req.kind in ("implement", "ci_fix", "review_fix"):
            w.local_head = w._commit(w.local_head)
            w.counts[f"agent_work:{req.kind}"] += 1
            return WorkResult(ok=True, payload={"head_sha": w.local_head})
        if req.kind == "aggregate":
            rnd = int(req.payload["round"])
            plan = w.review_plan.get(rnd, {"blocking": [], "deferred": []})
            return WorkResult(
                ok=True,
                payload={
                    "blocking": list(plan["blocking"]),
                    "deferred": list(plan["deferred"]),
                    "summary": f"round {rnd} summary",
                },
            )
        if req.kind == "retro":
            pr = int(req.payload["pr"])
            w.counts["retro_write"] += 1
            w.retros[pr] = f"retro-{pr}"
            return WorkResult(ok=True, payload={"retro_id": f"retro-{pr}"})
        raise AssertionError(f"unknown work kind {req.kind}")


class _Retro:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def find(self, pr: int) -> str | None:
        return self.w.call("retro.find", lambda: self.w.retros.get(pr))  # type: ignore[no-any-return]


class _Cleaner:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def report(self) -> CleanupReport:
        def effect() -> CleanupReport:
            safe = sorted(b for b in self.w.cleanup_safe if b in self.w.local_branches)
            return CleanupReport(safe=tuple(safe), keep=tuple(sorted(self.w.cleanup_keep)))

        return self.w.call("cleaner.report", effect)  # type: ignore[no-any-return]

    def inventory(self, branch: str) -> tuple[WorktreeRemoval, ...]:
        def effect() -> tuple[WorktreeRemoval, ...]:
            return tuple(
                WorktreeRemoval(path=path, ignored=tuple(ignored))
                for path, ignored in self.w.cleanup_worktrees.get(branch, [])
            )

        return self.w.call("cleaner.inventory", effect)  # type: ignore[no-any-return]

    def apply(self, only: list[str]) -> CleanupResult:
        def effect() -> CleanupResult:
            deleted, kept = [], []
            for b in only:
                if b in self.w.cleanup_safe and b in self.w.local_branches:
                    self.w.local_branches.discard(b)
                    self.w.counts["cleanup_delete"] += 1
                    deleted.append(b)
                else:
                    kept.append(b)
            return CleanupResult(deleted=tuple(deleted), kept=tuple(kept))

        return self.w.call("cleaner.apply", effect)  # type: ignore[no-any-return]


class _Merger:
    def __init__(self, w: FakeWorld, *, auto: bool) -> None:
        self.w = w
        self.auto = auto

    def instruction(self, pr: int, head_sha: str) -> str:
        self.w.merge_instruction_given = True
        self.w.counts["merge_instruction"] += 1
        return f"! gh pr merge {pr} --squash --delete-branch  # head {head_sha}"

    def merge(self, pr: int, head_sha: str) -> None:
        def effect() -> None:
            if self.w.prs[pr]["head"] != head_sha:
                raise AssertionError("merge 的 head 與核准不符")
            self.w.counts["merge"] += 1
            self.w.external_merge()

        self.w.call("merger.merge", effect)


class _Handover:
    def __init__(self, w: FakeWorld) -> None:
        self.w = w

    def write(self, pr: int | None, text: str) -> str:
        path = self.w.tmp / f"handover-{pr}.md"
        path.write_text(text, encoding="utf-8")
        self.w.handovers.append(text)
        return str(path)


# ------------------------------------------------------------- human actor


def auto_human(store: StateStore, world: FakeWorld, *, version_bump: str = "patch") -> str:
    """模擬人類：依 state.pause 的請求做出對應動作，回傳做了什麼。"""
    with store.lock():
        state = store.load()
        assert state is not None and state.pause is not None, "沒有等待中的請求"
        pause = state.pause
        reason = pause["reason"]
        if reason == "approval_required":
            extras = {"version_bump": version_bump} if pause["kind"] == "merge" else None
            state = approvals.grant(
                state,
                pause["kind"],
                statement=f"我看過了，同意 {pause['kind']}",
                payload=pause["request"],
                extras=extras,
                now=world.clock.now(),
            )
            store.save(state)
            return f"approve:{pause['kind']}"
        if reason == "awaiting_manual_merge":
            world.merge_instruction_given = True
            world.human_merge_pending = True
            return "manual_merge"
    raise AssertionError(f"auto_human 不處理的暫停原因：{reason}")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
