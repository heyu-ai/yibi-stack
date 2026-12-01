"""runner 的設定：全部是不可變的純資料，由 CLI 組裝、測試直接建構。"""

from __future__ import annotations

from dataclasses import dataclass

from .retry import RetryPolicy


@dataclass(frozen=True)
class Config:
    repo: str
    branch: str
    base: str = "main"
    pr: int | None = None
    pr_title: str = ""
    pr_body: str = ""
    voices: tuple[str, ...] = ("claude", "codex")
    required_checks: tuple[str, ...] = ()
    poll_interval_s: float = 30.0
    # 單次 run() 最多花多少秒在輪詢等待；超過就回傳 waiting_external，由呼叫端稍後再跑
    poll_budget_s: float = 600.0
    ci_settle_s: float = 60.0
    ci_stable_polls: int = 2
    ci_register_deadline_s: float = 600.0
    ci_timeout_s: float = 7200.0
    reviewer_timeout_s: float = 3600.0
    retry: RetryPolicy = RetryPolicy()
    merge_mode: str = "manual"  # manual（預設，只觀察）| auto
    max_rounds: int = 2
    max_ci_fixes: int = 3  # CI 紅燈自動派修的次數上限
    review_label: str = "review-in-progress"
    # review 阻擋用的 CI check 名稱：label 貼著時它本來就紅，擋 merge 交給 branch protection
    review_gate_check: str = "Review Gate"
    deferred_labels: tuple[str, ...] = ()
    resume_command: str = "python3 -m pr_autopilot"
