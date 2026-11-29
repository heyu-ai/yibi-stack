"""PR Autopilot 資料模型：run state、gateway 快照、policy。"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


class Phase(StrEnum):
    PREFLIGHT = "PREFLIGHT"
    IMPLEMENT = "IMPLEMENT"
    PUSH = "PUSH"
    CI_REGISTERED = "CI_REGISTERED"
    CI_GREEN = "CI_GREEN"
    REVIEW_ROUND = "REVIEW_ROUND_N"  # 實際輪次存在 RunState.round
    FIXES_PUSHED = "FIXES_PUSHED"
    CONVERGED = "CONVERGED"
    MERGE_APPROVAL = "MERGE_APPROVAL"
    MERGED = "MERGED"
    RETRO_WRITTEN = "RETRO_WRITTEN"
    FOLLOWUPS_FILED = "FOLLOWUPS_FILED"
    CLEANED = "CLEANED"


PHASE_ORDER: tuple[Phase, ...] = tuple(Phase)


class Status(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"
    NEEDS_HUMAN = "needs_human"
    PAUSED = "paused"
    DONE = "done"


class JobStatus(StrEnum):
    DISPATCHED = "dispatched"
    DONE = "done"
    FAILED = "failed"
    MISSING = "missing"
    WAIVED = "waived"


class Severity(StrEnum):
    CRITICAL = "critical"
    IMPORTANT = "important"
    NIT = "nit"


class FindingStatus(StrEnum):
    OPEN = "open"
    FIXED = "fixed"
    DEFERRED = "deferred"
    FOLLOWUP = "followup"


class Finding(BaseModel):
    id: str
    severity: Severity
    title: str
    voice: str = ""
    evidence: str = ""
    status: FindingStatus = FindingStatus.OPEN

    @property
    def blocking(self) -> bool:
        return self.severity in (Severity.CRITICAL, Severity.IMPORTANT) and bool(self.evidence)


class ReviewerJob(BaseModel):
    status: JobStatus = JobStatus.DISPATCHED
    dispatched_at: float = 0.0


class CIRun(BaseModel):
    head_sha: str
    run_ids: list[str] = Field(default_factory=list)
    check_names: list[str] = Field(default_factory=list)
    conclusion: str = ""  # "" | pass | fail


class EffectRecord(BaseModel):
    """冪等 ledger：intent 先於副作用、done 後於副作用。"""

    status: str  # "intent" | "done"
    ref: str = ""


class Approval(BaseModel):
    head_sha: str
    at: float
    by: str = "human"
    scope: str = ""


class Followup(BaseModel):
    key: str
    pr: int | None = None
    finding_ids: list[str] = Field(default_factory=list)


class PauseInfo(BaseModel):
    reason: str
    handover_path: str = ""
    at: float = 0.0


class RunState(BaseModel):
    schema_version: int = SCHEMA_VERSION
    pr: int
    repo: str
    branch: str = ""
    base: str = "main"
    phase: Phase = Phase.PREFLIGHT
    round: int = 0
    status: Status = Status.ACTIVE
    status_reason: str = ""
    phase_entered_at: float = 0.0
    head_sha: str = ""
    evidence: dict[str, dict[str, Any]] = Field(default_factory=dict)
    voices: list[str] = Field(default_factory=list)  # 本次可用的 reviewer（空 = 用 policy 預設）
    reviewers: dict[str, dict[str, ReviewerJob]] = Field(default_factory=dict)
    findings: list[Finding] = Field(default_factory=list)
    ci_runs: list[CIRun] = Field(default_factory=list)
    ci_fix_count: int = 0
    effects: dict[str, EffectRecord] = Field(default_factory=dict)
    approvals: dict[str, Approval] = Field(default_factory=dict)
    merged_during_review: bool = False
    followup: Followup | None = None
    pause: PauseInfo | None = None
    created_issues: dict[str, int] = Field(default_factory=dict)
    cleanup_items: list[str] = Field(default_factory=list)
    history: list[tuple[str, float]] = Field(default_factory=list)


class PRSnapshot(BaseModel):
    """`fetch_pr` 回傳的即時 PR 狀態。"""

    number: int
    state: str  # OPEN | MERGED | CLOSED
    head_sha: str
    branch: str
    base: str = "main"
    is_draft: bool = False
    mergeable: str = "MERGEABLE"
    merge_commit: str = ""
    files: list[str] = Field(default_factory=list)


class CheckSnapshot(BaseModel):
    name: str
    bucket: str  # pass | fail | pending | skipping | cancel
    run_id: str = ""
    head_sha: str = ""


class JobSnapshot(BaseModel):
    key: str
    status: JobStatus
    findings: list[Finding] = Field(default_factory=list)
    new_head: str = ""
    usage_limit: bool = False


_DEFAULT_GATED: dict[str, tuple[str, ...]] = {
    "terraform_apply": (".tf", ".tfvars", ".tf.json", ".tfvars.json", ".tofu"),
    "db_migration": ("/migrations/", "alembic/versions/"),
}


class Policy(BaseModel):
    reviewers: tuple[str, ...] = ("claude", "codex", "gemini")
    max_review_rounds: int = 2
    max_ci_fixes: int = 3
    ci_registration_timeout_s: float = 600.0
    reviewer_timeout_s: float = 3600.0
    transient_attempts: int = 5
    backoff_base_s: float = 1.0
    backoff_cap_s: float = 30.0
    gated_paths: dict[str, tuple[str, ...]] = Field(default_factory=lambda: dict(_DEFAULT_GATED))
