"""測試共用 helper（模組層函式；專案規範不使用 conftest／自訂 fixture）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tasks.pr_autopilot.models import Phase, Policy, RunState, Status
from tasks.pr_autopilot.runner import Autopilot, StepResult
from tasks.pr_autopilot.tests.fakes import (
    PR,
    REPO,
    Crash,
    CrashingStore,
    FakeClock,
    FakeGateway,
)


class World:
    """一次測試所需的全部物件；`restart()` 模擬行程被殺後重啟（新 Autopilot、同一份磁碟與遠端）。"""

    def __init__(
        self,
        root: Path,
        gw: FakeGateway | None = None,
        policy: Policy | None = None,
    ) -> None:
        self.root = root
        self.gw = gw or FakeGateway()
        self.store = CrashingStore(root / "state")
        self.clock = FakeClock()
        self.policy = policy or Policy()
        self.handover_dir = root / "handover"
        self.ap = self._new_ap()

    def _new_ap(self) -> Autopilot:
        return Autopilot(
            self.gw,
            self.store,
            repo=REPO,
            policy=self.policy,
            now=self.clock.now,
            sleep=self.clock.sleep,
            handover_dir=self.handover_dir,
        )

    def restart(self) -> None:
        self.ap = self._new_ap()

    def state(self) -> RunState:
        return self.store.load(REPO, PR)

    def crash_and_restart(self) -> None:
        """清掉已觸發的崩潰設定（每次只崩一次）並重啟 runner。"""
        self.store.crash_before_save = None
        self.store.crash_after_save = None
        self.store.crash_after_phase = None
        self.gw.crash_after_effect = None
        self.gw.crash_before_effect = None
        self.restart()


def step_until(w: World, pred: Callable[[RunState], bool], max_steps: int = 400) -> RunState:
    """單步推進直到 pred(state) 成立；等待中則推進時鐘。"""
    try:
        w.ap.init(PR)
    except Crash:
        w.crash_and_restart()
        w.ap.init(PR)
    for _ in range(max_steps):
        st = w.state()
        if pred(st):
            return st
        try:
            res = w.ap.step(PR)
        except Crash:
            w.crash_and_restart()
            continue
        if res.status == Status.WAITING:
            w.clock.advance(30)
        elif res.status in (Status.NEEDS_HUMAN, Status.PAUSED, Status.DONE) and not pred(w.state()):
            raise AssertionError(f"卡住：{res.status} {res.reason} @ {res.phase}")
    raise AssertionError("step_until 超過步數上限")


def human_action(w: World, res: StepResult) -> bool:
    """模擬人類對 runner 回報的處置；回傳是否有處置。"""
    r = res.reason
    if r.startswith("awaiting_approval:"):
        w.ap.approve(PR, r.split(":", 1)[1])
        return True
    if r == "awaiting_merge":
        w.gw.merge()
        return True
    return False


def drive(w: World, max_iter: int = 400, human: bool = True) -> StepResult:
    """一路跑到 DONE；遇 Crash 以「重啟」繼續（每次崩潰只發生一次）。"""
    res: StepResult | None = None
    for _ in range(max_iter):
        try:
            res = w.ap.run(PR)
            if res.status != Status.DONE and human and human_action(w, res):
                continue
        except Crash:
            w.crash_and_restart()
            continue
        if res.status == Status.DONE:
            return res
        if res.reason == "awaiting_merge":
            return res  # 只有人類能 merge；human=False 時回報給測試
        if res.status == Status.WAITING:
            w.clock.advance(30)
            continue
        return res
    raise AssertionError(f"drive 超過上限，最後結果：{res}")


def phases_visited(st: RunState) -> list[str]:
    return [p for p, _ in st.history]


ALL_PHASES = list(Phase)
