"""PR Autopilot 例外階層：區分暫時性、永久性與 usage limit。"""

from __future__ import annotations

import re


class AutopilotError(RuntimeError):
    """Autopilot 所有已知錯誤的基底。"""


class TransientError(AutopilotError):
    """可重試的暫時性失敗（GitHub 5xx、逾時）。"""


class PermanentError(AutopilotError):
    """不可重試的失敗（認證、404、格式錯誤）。"""


class UsageLimitError(AutopilotError):
    """Claude usage limit：不可重試，必須暫停並交班。"""

    def __init__(self, message: str, resume_hint: str = "") -> None:
        super().__init__(message)
        self.resume_hint = resume_hint


class ApprovalRequired(AutopilotError):
    """需要人類核准才能執行的動作。"""

    def __init__(self, gate: str, message: str = "") -> None:
        super().__init__(message or f"需要人類核准：{gate}")
        self.gate = gate


class StateCorruptError(AutopilotError):
    """State 檔損毀或 schema 不符；不得自動重置。"""


class RunnerBusyError(AutopilotError):
    """同一 PR 已有另一個 runner 持有鎖。"""


_TRANSIENT_RE = re.compile(
    r"\bHTTP 50[234]\b|\b50[234]\b.*(gateway|unavailable|timeout)|bad gateway|"
    r"service unavailable|gateway time-?out|timed out|timeout|connection reset|"
    r"secondary rate limit|EOF",
    re.IGNORECASE,
)
_USAGE_RE = re.compile(r"usage limit|limit reached.*(resets|reset)", re.IGNORECASE)


def classify_error_text(text: str) -> AutopilotError:
    """把 gh／agent 的 stderr 文字分類成具體例外（供 gateway 使用）。"""
    if _USAGE_RE.search(text):
        return UsageLimitError(text.strip())
    if _TRANSIENT_RE.search(text):
        return TransientError(text.strip())
    return PermanentError(text.strip())
