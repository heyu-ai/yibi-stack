"""autopilot 的 port 介面、資料型別與跨層共用的例外。

runner 只依賴這裡的 Protocol；真實的 gh／git／檔案實作在 ``adapters``，測試用的記憶體
實作在 tests/fakes.py。所有型別都是純資料，不含任何 I/O。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

# ----------------------------------------------------------------- 例外


class GhError(Exception):
    """gh（或其他外部指令）失敗；保留 stderr 與 exit code 供分類。"""

    def __init__(self, message: str, *, stderr: str = "", returncode: int = 1) -> None:
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode

    def __str__(self) -> str:
        base = str(self.args[0]) if self.args else ""
        return f"{base}: {self.stderr}" if self.stderr else base


class GhDataError(GhError):
    """指令執行了，但輸出格式或內容不能用；訊息會引用 PR 資料，永遠不重試。"""


class AgentResultError(ValueError):
    """agent 寫的結果檔無法解讀；由人類修正檔案後重跑。"""


class UsageLimitReached(Exception):  # noqa: N818 - 對外名稱已在文件與測試中固定
    """撞到額度上限（Claude usage limit 或 GitHub 主要 rate limit）；不重試，改暫停。"""

    def __init__(self, message: str, resets_at: str | None = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


class HeadMovedError(Exception):
    """讀取期間或讀取前，PR 的 head 已不是預期的那個。"""

    def __init__(self, expected: str, actual: str) -> None:
        super().__init__(f"PR head 已變動：預期 {expected}，實際 {actual}")
        self.expected = expected
        self.actual = actual


class LabelMissing(Exception):  # noqa: N818
    """repo 沒有定義該 label（對應 review-label.sh 的 exit 10；不是失敗）。"""


class FollowupConflict(Exception):  # noqa: N818
    """follow-up 的修復差異無法乾淨套用到最新的 base 分支。"""


class CleanupError(Exception):
    """clean-wt 無法產生可信的報告或執行失敗。"""


class RetroUnavailable(Exception):  # noqa: N818
    """無法確認 retro 是否存在；絕不可解讀成「沒有 retro」。"""


class ManualMergeOnly(Exception):  # noqa: N818
    """ManualMerger 不執行 merge：由人類執行。"""


# ------------------------------------------------------------- 資料型別


@dataclass(frozen=True)
class ShellResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class PRView:
    number: int
    state: str  # OPEN | MERGED | CLOSED
    head_sha: str
    head_ref: str
    base_ref: str
    is_draft: bool = False
    merge_state: str = "CLEAN"
    merge_commit: str | None = None
    url: str = ""
    merged_at: str | None = None
    head_owner: str | None = None  # head repository 的 owner login（fork 的同名分支靠它區分）


@dataclass(frozen=True)
class CheckRun:
    name: str
    bucket: str  # pass | fail | pending | skipping | cancel
    run_id: str | None = None


@dataclass(frozen=True)
class ChecksSnapshot:
    head_sha: str
    checks: tuple[CheckRun, ...] = ()
    run_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Comment:
    id: str
    body: str
    author: str = ""  # 留言者的 login；probe 必須驗證作者，公開 repo 任何人都能貼含標記的留言


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    author: str = ""


@dataclass(frozen=True)
class JobStatus:
    state: str  # running | success | failed | unavailable
    result_present: bool = True
    reason: str = ""
    report_sha256: str | None = None


@dataclass(frozen=True)
class WorkRequest:
    kind: str  # implement | ci_fix | review_fix | aggregate | retro
    key: str
    payload: dict[str, object]


@dataclass(frozen=True)
class WorkResult:
    ok: bool
    payload: dict[str, object]


@dataclass(frozen=True)
class CleanupReport:
    safe: tuple[str, ...] = ()
    keep: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    review: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorktreeRemoval:
    """清理會移除的一個 worktree，以及會一併消失的 ignored 檔案。"""

    path: str
    ignored: tuple[str, ...] = ()


@dataclass(frozen=True)
class CleanupResult:
    deleted: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    ok: bool = True
    detail: str = ""


# ---------------------------------------------------------------- Protocol


class Shell(Protocol):
    def run(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout: float = 60.0,
        input: str | None = None,  # noqa: A002 - 與 subprocess.run 的參數同名
    ) -> ShellResult: ...


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class GitHub(Protocol):
    def view_pr(self, pr: int) -> PRView: ...

    def find_pr_by_head(self, branch: str) -> PRView | None: ...

    def create_pr(self, *, branch: str, base: str, title: str, body: str) -> PRView: ...

    def checks(self, pr: int, head_sha: str) -> ChecksSnapshot: ...

    def viewer_login(self) -> str | None:
        """目前登入帳號；None 代表此實作沒有「作者」的概念（記憶體 fake、dry-run）。"""
        ...

    def list_comments(self, pr: int) -> list[Comment]: ...

    def post_comment(self, pr: int, body: str) -> str: ...

    def list_issues(self, since: str | None = None) -> list[Issue]: ...

    def create_issue(self, *, title: str, body: str, labels: tuple[str, ...]) -> int: ...

    def set_label(self, pr: int, label: str, present: bool) -> None: ...


class Git(Protocol):
    def current_branch(self) -> str: ...

    def head(self) -> str: ...

    def is_clean(self) -> bool: ...

    def fetch(self) -> None: ...

    def remote_branch_sha(self, branch: str) -> str | None: ...

    def push(self, branch: str) -> None: ...

    def commits_ahead(self, base: str) -> int: ...

    def changed_paths(self, base: str, head: str) -> list[str]:
        """``origin/<base>...<head>`` 改到的路徑；讀不到 head 時丟例外，不回空清單。"""
        ...

    def diff_paths(self, since_ref: str, until_ref: str) -> list[str]: ...

    def local_branch_sha(self, name: str) -> str | None: ...

    def is_ancestor(self, ancestor: str, descendant: str) -> bool: ...

    def followup_branch_sha(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str
    ) -> str | None:
        """已完整建好本次 follow-up 的分支回傳其 SHA；不存在回 None；同名但非本次的分支丟例外。"""
        ...

    def create_followup_branch(
        self, *, name: str, from_ref: str, source_ref: str, since_ref: str, paths: list[str]
    ) -> str: ...


class Reviewers(Protocol):
    def dispatch(self, *, voice: str, round: int, head_sha: str) -> str: ...

    def poll(self, job_id: str) -> JobStatus: ...

    def reset(self, job_id: str) -> None:
        """忘掉一個**已結束且失敗**的 job，讓下一次 dispatch 真的重跑。"""
        ...


class AgentWork(Protocol):
    def submit(self, request: WorkRequest) -> str: ...

    def collect(self, key: str) -> WorkResult | None: ...


class RetroStore(Protocol):
    def find(self, pr: int) -> str | None: ...


class Cleaner(Protocol):
    def report(self) -> CleanupReport: ...

    def inventory(self, branch: str) -> tuple[WorktreeRemoval, ...]:
        """唯讀；讀不到時丟 ``CleanupError``，不回空清單。"""
        ...

    def apply(self, only: list[str]) -> CleanupResult: ...


class Merger(Protocol):
    auto: bool

    def instruction(self, pr: int, head_sha: str) -> str: ...

    def merge(self, pr: int, head_sha: str) -> None: ...


class Handover(Protocol):
    def write(self, pr: int | None, text: str) -> str: ...


@dataclass
class Ports:
    """runner 需要的全部外部能力；測試與正式環境各自組裝。"""

    github: GitHub
    git: Git
    reviewers: Reviewers
    agent: AgentWork
    retro: RetroStore
    cleaner: Cleaner
    merger: Merger
    clock: Clock
    handover: Handover
