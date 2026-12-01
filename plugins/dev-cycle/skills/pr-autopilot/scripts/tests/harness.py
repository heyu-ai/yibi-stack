"""測試驅動器：模擬「行程被殺掉再重啟」與「人類／agent 在 runner 外做事」。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fakes import FakeWorld, SimulatedCrash, auto_human
from pr_autopilot.config import Config
from pr_autopilot.runner import Runner, RunResult
from pr_autopilot.state import StateStore, Status

Human = Callable[[StateStore, FakeWorld], str]


def new_store(tmp: Path, *, durable: bool = False) -> StateStore:
    """測試預設不 fsync（crash sweep 會存檔上萬次）；原子性靠 os.replace，fsync 另有專屬測試。"""
    return StateStore(tmp / "state" / "pr.json", durable=durable)


class Recorder:
    """收集 runner 回報的所有邊界事件名稱（不中斷）。"""

    def __init__(self) -> None:
        self.events: list[str] = []

    def __call__(self, name: str) -> None:
        self.events.append(name)


class CrashAt:
    """在第 index 個邊界事件丟 SimulatedCrash（index 從 0 起算）。"""

    def __init__(self, index: int) -> None:
        self.index = index
        self.seen = 0
        self.fired_on: str | None = None

    def __call__(self, name: str) -> None:
        if self.seen == self.index:
            self.seen += 1
            self.fired_on = name
            raise SimulatedCrash(name)
        self.seen += 1


class CrashOnFirst:
    """第一次看到名稱符合 predicate 的事件時中斷。"""

    def __init__(self, predicate: Callable[[str], bool]) -> None:
        self.predicate = predicate
        self.fired_on: str | None = None

    def __call__(self, name: str) -> None:
        if self.fired_on is None and self.predicate(name):
            self.fired_on = name
            raise SimulatedCrash(name)


def run_once(
    world: FakeWorld,
    store: StateStore,
    config: Config,
    *,
    hooks: Callable[[str], None] | None = None,
    auto_merge: bool = False,
) -> RunResult:
    return Runner(store, world.ports(auto_merge=auto_merge), config, hooks=hooks).run()


def drive(
    world: FakeWorld,
    store: StateStore,
    config: Config,
    *,
    hooks: Callable[[str], None] | list[Callable[[str], None]] | None = None,
    auto_merge: bool = False,
    human: Human = auto_human,
    max_runs: int = 120,
    stop_on: Callable[[RunResult], bool] | None = None,
) -> list[str]:
    """反覆執行 runner 直到 done；每次重啟都是全新的 Runner（等同行程重啟）。

    runner 回報 waiting_human 時由 ``human`` 處理；waiting_agent／waiting_external／paused
    直接重跑。回傳執行軌跡（供斷言與除錯）。

    SimulatedCrash 會被當成「行程被殺」：記錄後以全新 Runner 重啟。``hooks`` 若是單一
    callable，只在第一次崩潰前生效（重啟後不再中斷）；若是 list，依序給每次「重啟」使用，
    用來模擬連續多次被殺。
    """
    trace: list[str] = []
    queue: list[Callable[[str], None]] = (
        list(hooks) if isinstance(hooks, list) else ([hooks] if hooks is not None else [])
    )
    active_hooks = queue.pop(0) if queue else None
    for _ in range(max_runs):
        try:
            res = run_once(world, store, config, hooks=active_hooks, auto_merge=auto_merge)
        except SimulatedCrash as crash:
            trace.append(f"crash:{crash}")
            active_hooks = queue.pop(0) if queue else None
            continue
        trace.append(f"{res.phase.value}:{res.status.value}")
        if stop_on is not None and stop_on(res):
            return trace
        if res.status is Status.DONE:
            return trace
        if res.status is Status.WAITING_HUMAN:
            trace.append(human(store, world))
            continue
        if res.status in (
            Status.WAITING_AGENT,
            Status.WAITING_EXTERNAL,
            Status.PAUSED_USAGE_LIMIT,
        ):
            continue
        raise AssertionError(f"runner 停在無法自動處理的狀態：{res} trace={trace}")
    raise AssertionError(f"超過 {max_runs} 次執行仍未完成：{trace}")
