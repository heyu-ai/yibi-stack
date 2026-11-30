"""測試用 fake：FakeGateway（含副作用計數與 fault injection）、CrashingStore、FakeClock。

注意：fake 的 `create_*` 刻意不去重——重複副作用要能被計數看見，冪等是 runner 的責任。
"""

from __future__ import annotations

from typing import Any

from tasks.pr_autopilot.errors import AutopilotError
from tasks.pr_autopilot.models import (
    CheckSnapshot,
    Finding,
    JobSnapshot,
    JobStatus,
    PRSnapshot,
    RunState,
    Severity,
)
from tasks.pr_autopilot.store import StateStore

PR = 42
REPO = "acme/widgets"
BRANCH = "feat/x"


class Crash(BaseException):
    """模擬行程被殺；繼承 BaseException，runner 的 `except Exception` 吞不掉。"""


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s

    def advance(self, s: float) -> None:
        self.t += s


def default_review_script() -> dict[tuple[int, str], list[Finding]]:
    return {
        (1, "codex"): [
            Finding(
                id="F1",
                severity=Severity.IMPORTANT,
                title="漏掉空輸入檢查",
                voice="codex",
                evidence="a.py:10",
            )
        ],
        (1, "claude"): [Finding(id="N1", severity=Severity.NIT, title="命名", voice="claude")],
    }


class FakeGateway:
    def __init__(self) -> None:
        self.pr_state = "OPEN"
        self.is_draft = False
        self.files: list[str] = ["a.py"]
        self.merge_commit = ""
        self.merge_commit_value = "mc1"  # merge 後 API 回傳的 merge commit；設空字串可模擬尚未就緒
        self.remote: dict[str, str] = {BRANCH: "h0"}
        self.local = "h0"
        self.branch = BRANCH
        self.latency = 1  # job 被 poll 幾次後才完成
        self.never_complete: set[str] = set()
        self.review_script = default_review_script()
        self.register_after: dict[str, int] = {}  # sha -> 幾次 poll 後才有 checks
        self.bucket: dict[str, str] = {}  # sha -> bucket（預設 pass）
        self.checks_head_override: str | None = None  # 回傳別的 SHA 的 checks
        self.retro_done = False
        self.cleanup_pending = [BRANCH]
        # 觀測
        self.calls: list[str] = []
        self.pushes: list[tuple[str, str]] = []
        self.comments: list[str] = []
        self.issues: list[tuple[str, str]] = []
        self.followups: list[dict[str, Any]] = []
        self.dispatches: dict[str, int] = {}
        self.cleanup_applied: list[list[str]] = []
        self.fix_n = 0
        self.omit_new_head = False  # agent 回報時沒帶 --new-head
        self.fix_noop = False  # fix job 完成了，但本機沒有新 commit
        self.descendant = True  # is_ancestor(st.head_sha, source) 的結果
        self.local_after_fix = ""  # fix 完成後本機 HEAD 實際停在哪（模擬 checkout 被切走）
        # fault injection
        self.effect_count = 0
        self.crash_after_effect: int | None = None
        self.crash_before_effect: int | None = None
        self.raise_on: dict[str, list[Exception]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._polls: dict[str, int] = {}

    # ---- helpers ----
    def _call(self, name: str) -> None:
        self.calls.append(name)
        q = self.raise_on.get(name)
        if q:
            raise q.pop(0)

    def _effect_begin(self) -> None:
        self.effect_count += 1
        if self.crash_before_effect == self.effect_count:
            raise Crash(f"before effect #{self.effect_count}")

    def _effect_end(self) -> None:
        if self.crash_after_effect == self.effect_count:
            raise Crash(f"after effect #{self.effect_count}")

    def merge(self) -> None:
        self.pr_state = "MERGED"
        self.merge_commit = self.merge_commit_value

    def external_push(self, sha: str) -> None:
        self.remote[self.branch] = sha

    # ---- 唯讀 ----
    def current_branch(self) -> str:
        self._call("current_branch")
        return self.branch

    def local_head(self) -> str:
        self._call("local_head")
        return self.local

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        self._call("is_ancestor")
        return self.descendant

    def remote_head(self, branch: str) -> str | None:
        self._call("remote_head")
        return self.remote.get(branch)

    def fetch_pr(self, pr: int) -> PRSnapshot:
        self._call("fetch_pr")
        return PRSnapshot(
            number=pr,
            state=self.pr_state,
            head_sha=self.remote[BRANCH],
            branch=BRANCH,
            is_draft=self.is_draft,
            merge_commit=self.merge_commit,
            files=list(self.files),
        )

    def list_checks(self, pr: int, head_sha: str) -> list[CheckSnapshot]:
        self._call("list_checks")
        self._polls[head_sha] = self._polls.get(head_sha, 0) + 1
        if self._polls[head_sha] <= self.register_after.get(head_sha, 0):
            return []
        sha = self.checks_head_override or head_sha
        return [
            CheckSnapshot(
                name="check",
                bucket=self.bucket.get(sha, "pass"),
                run_id=f"run-{sha}",
                head_sha=sha,
            )
        ]

    def find_comment(self, pr: int, marker: str) -> int | None:
        self._call("find_comment")
        for i, body in enumerate(self.comments):
            if marker in body:
                return i + 1
        return None

    def find_issue(self, marker: str) -> int | None:
        self._call("find_issue")
        for i, (_, body) in enumerate(self.issues):
            if marker in body:
                return 100 + i
        return None

    def find_followup(self, key: str) -> int | None:
        self._call("find_followup")
        for i, f in enumerate(self.followups):
            if f["key"] == key:
                return 900 + i
        return None

    def retro_exists(self, pr: int) -> bool:
        self._call("retro_exists")
        return self.retro_done

    def cleanup_report(self, pr: int) -> list[str]:
        self._call("cleanup_report")
        return list(self.cleanup_pending)

    def job(self, key: str) -> JobSnapshot | None:
        self._call("job")
        spec = self._jobs.get(key)
        if spec is None:
            return None
        if key in self.never_complete:
            return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
        self._polls[key] = self._polls.get(key, 0) + 1
        if self._polls[key] <= self.latency:
            return JobSnapshot(key=key, status=JobStatus.DISPATCHED)
        return self._finish(key, spec)

    def _finish(self, key: str, spec: dict[str, Any]) -> JobSnapshot:
        kind = spec["kind"]
        if kind == "implement":
            self.local = "h1"
            return JobSnapshot(key=key, status=JobStatus.DONE, new_head="h1")
        if kind in ("fix", "cifix"):
            if not spec.get("_done"):
                self.fix_n += 1
                spec["_done"] = True
                spec["_head"] = f"h{1 + self.fix_n}"
                if not self.fix_noop:
                    self.local = self.local_after_fix or spec["_head"]
            head = "" if self.omit_new_head else spec["_head"]
            return JobSnapshot(key=key, status=JobStatus.DONE, new_head=head)
        if kind == "review":
            fs = self.review_script.get((spec["round"], spec["voice"]), [])
            return JobSnapshot(key=key, status=JobStatus.DONE, findings=list(fs))
        if kind == "retro":
            self.retro_done = True
            return JobSnapshot(key=key, status=JobStatus.DONE)
        raise AssertionError(f"unknown job kind {kind}")

    # ---- 副作用 ----
    def push(self, branch: str, sha: str) -> None:
        self._call("push")
        self._effect_begin()
        self.remote[branch] = sha
        self.pushes.append((branch, sha))
        self._effect_end()

    def post_comment(self, pr: int, body: str) -> int:
        self._call("post_comment")
        self._effect_begin()
        self.comments.append(body)
        n = len(self.comments)
        self._effect_end()
        return n

    def create_issue(self, title: str, body: str) -> int:
        self._call("create_issue")
        self._effect_begin()
        self.issues.append((title, body))
        n = 99 + len(self.issues)
        self._effect_end()
        return n

    def create_followup(
        self, key: str, base_ref: str, source_ref: str, findings: list[Finding]
    ) -> int:
        self._call("create_followup")
        self._effect_begin()
        self.followups.append(
            {"key": key, "base_ref": base_ref, "source_ref": source_ref, "findings": findings}
        )
        n = 899 + len(self.followups)
        self._effect_end()
        return n

    def dispatch_job(self, key: str, spec: dict[str, Any]) -> None:
        self._call("dispatch_job")
        self._effect_begin()
        self.dispatches[key] = self.dispatches.get(key, 0) + 1
        self._jobs[key] = dict(spec)
        self._effect_end()

    def cleanup_apply(self, items: list[str]) -> list[str]:
        self._call("cleanup_apply")
        self._effect_begin()
        self.cleanup_applied.append(list(items))
        self.cleanup_pending = [i for i in self.cleanup_pending if i not in items]
        self._effect_end()
        return list(items)

    def effect_calls(self) -> dict[str, int]:
        """各類副作用實際發生次數（重複即代表冪等失效）。"""
        return {
            "push": len(self.pushes),
            "comment": len(self.comments),
            "issue": len(self.issues),
            "followup": len(self.followups),
            "dispatch": sum(self.dispatches.values()),
            "cleanup": len(self.cleanup_applied),
        }


class CrashingStore(StateStore):
    """在第 N 次 save 前／後丟 Crash，模擬 persist 前後被殺。"""

    def __init__(self, root: Any) -> None:
        super().__init__(root, durable=False)  # 掃描數百次 resume，略過 fsync 以免過慢
        self.saves = 0
        self.crash_before_save: int | None = None
        self.crash_after_save: int | None = None
        self.crash_after_phase: str | None = None
        self._seen_phase: str | None = None

    def save(self, state: RunState) -> None:
        self.saves += 1
        if self.crash_before_save == self.saves:
            raise Crash(f"before save #{self.saves}")
        super().save(state)
        if self.crash_after_save == self.saves:
            raise Crash(f"after save #{self.saves}")
        if self.crash_after_phase and str(state.phase) == self.crash_after_phase:
            self.crash_after_phase = None  # 只崩一次
            raise Crash(f"after phase {state.phase} persisted")


__all__ = ["AutopilotError", "Crash", "CrashingStore", "FakeClock", "FakeGateway"]
