"""暫時性錯誤的分類與指數退避；非冪等寫入重試前先 probe。

分類字串的來源與信心（見 references/state-machine.md §7）：

- 只比對 ``GhError.stderr``；其他例外與 ``GhDataError``（輸出格式問題）一律 fatal。
- GitHub 暫時性錯誤採 ``gh`` 的 ``HTTP <code>:`` 輸出格式（推論，未在本機人為製造 504 驗證）。
- usage limit 的偵測字串在 repo 內沒有既有實作可沿用，**預設值屬假設**，撞到真實額度時再校正。
- GitHub 主要 rate limit（``API rate limit exceeded``）要等到重置時間，原地退避沒有意義，
  因此歸為 usage_limit（暫停＋交班）；次要 rate limit（secondary）才是可退避的暫時性錯誤。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from .ports import GhDataError, GhError, UsageLimitReached

T = TypeVar("T")

_USAGE_LIMIT = re.compile(
    r"usage limit|hit your (usage )?limit|limit will reset|api rate limit exceeded",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(
    r"HTTP 50[234]\b|bad gateway|gateway time-?out|service unavailable|"
    r"tls handshake timeout|connection reset|could not resolve host|"
    # 不比對單獨的 "timeout"：分支名與檔名（如 fix/request-timeout）會出現在 stderr
    r"timed out|(?:i/o|handshake|request|connection|operation) timeout|timeout exceeded|"
    r"secondary rate limit|temporary failure|unexpected eof",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base: float = 1.0
    factor: float = 2.0
    cap: float = 60.0

    def delay(self, failures: int) -> float:
        """第 ``failures`` 次連續失敗後要等多久（從 1 起算）。"""
        return min(self.cap, self.base * self.factor ** (failures - 1))


class RetriesExhausted(Exception):  # noqa: N818
    def __init__(self, attempts: int, last: BaseException) -> None:
        super().__init__(f"重試 {attempts} 次後仍失敗：{last}")
        self.attempts = attempts
        self.last = last


def classify(exc: BaseException) -> str:
    """回傳 ``transient``｜``usage_limit``｜``fatal``。

    只看外部指令的 ``GhError.stderr``：例外訊息常帶分支名、檔案路徑或 PR 資料，拿來比對會把
    格式錯誤判成暫時性錯誤。
    """
    if isinstance(exc, UsageLimitReached):
        return "usage_limit"
    if not isinstance(exc, GhError) or isinstance(exc, GhDataError):
        return "fatal"
    text = exc.stderr
    if _USAGE_LIMIT.search(text):
        return "usage_limit"
    if _TRANSIENT.search(text):
        return "transient"
    return "fatal"


def call_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy,
    sleep: Callable[[float], None],
    probe: Callable[[], T | None] | None = None,
) -> T:
    """執行 ``fn``，暫時性錯誤時退避重試。

    ``probe`` 是「這次寫入其實已經落地了嗎？」的唯讀查詢，回傳非 None 代表已落地。
    504 之類的錯誤發生時寫入可能已經成功，所以每次暫時性失敗之後，都先 probe 取得確切答案，
    才決定要不要再寫一次；probe 自己遇到暫時性錯誤時，重試的是 probe，不是寫入。
    """
    attempts = 0
    failures = 0
    probing = False
    while True:
        attempts += 1
        try:
            if probing:
                assert probe is not None
                found = probe()
                if found is not None:
                    return found
                probing = False  # 確定沒落地：直接重寫，不算一次嘗試
                attempts -= 1
                continue
            return fn()
        except Exception as exc:
            kind = classify(exc)
            if kind == "usage_limit":
                if isinstance(exc, UsageLimitReached):
                    raise
                raise UsageLimitReached(str(exc)) from exc
            if kind == "fatal":
                raise
            failures += 1
            if attempts >= policy.max_attempts:
                raise RetriesExhausted(attempts, exc) from exc
            sleep(policy.delay(failures))
            probing = probe is not None
