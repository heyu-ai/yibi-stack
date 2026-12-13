#!/usr/bin/env python3
"""Red-first 檢查：證明這個分支的測試真的抓得到這次的產品碼改動。

移植說明
--------
本檔自 `heyu-ai/yibi-story-engine` 的 `scripts/red-first-check.py` 移植；該檔又是自
`heyu-ai/yibi-mvp@f15e3262a` 移植而來。判定邏輯（暫存 worktree 內跑兩次、feat／fix 必須轉紅、
refactor／perf 必須維持綠、`[WEAK-RED]`、`Red-first-exempt:`、UNCHECKED 與 SKIP 分開、逾時、
symlink／`_inside` 防線、清理）沒有改，只換了 stack 對應與 repo 專屬常數：

- story-engine 有三個 stack（engine 的 pytest、lab-web 的 vitest、根目錄 scripts/ 的 pytest）；
  yibi-stack 只有一個 pytest stack（`pytest`），在 repo 根目錄以 `uv run pytest` 執行，與
  `make test`、CI 的 `uv run pytest --tb=short` 同一套設定（`pyproject.toml` 的 testpaths、pythonpath、addopts）。
  stack 的 `root` 因此是空字串（repo 根目錄），測試檔引數就是 repo 相對路徑（`_rel`）。
- 拿掉三個只服務 story-engine 特定 stack 的機制：vitest 的輸出分類與子字串 filter 排除
  （`substring_filter`）、scripts stack 的 `best_effort`（判定不了時降成未檢查），以及「Diff Coverage
  有量 engine/src」的分支（`diff_coverage`）。yibi-stack 的 CI 沒有 Diff Coverage，相關訊息改成直說沒有。
- `ENV_FILES` 為空：yibi-stack 的測試不讀 gitignored 的 `.env`。
- 唯一的判定路徑改動：`revert_to_base` 還原 base 的 `100755` 檔時補上執行權限。story-engine 不還原 `.sh`，
  所以沒有這一步；yibi-stack 的 `.sh` 是產品碼、測試常直接執行它，不補的話 base 上是 PermissionError。
- 下文提到的 issue、PR 編號（#2017、#2091 等）都指 yibi-mvp，不是本 repo。

本機入口：`make red-first-check-self-test`（也由 `scripts/tests/test_red_first_check.py` 在 `make ci` 與
CI 的 pytest 內執行）、`make red-first-check-mutation`（逐層 mutation，不在 CI 內）。呼叫端是
`plugins/dev-cycle/skills/pr-cycle-deep/scripts/red-first.sh`。

為什麼存在
----------
`spectra-apply` 在 `tdd: true` 下早就寫明「每個 task 先寫會失敗的測試」，但 yibi-mvp
2026-08-25 ~ 09-25 的 transcript 實測：158 個有改程式碼的 session 只有 12 個（8%）出現「改測試 →
測試失敗 → 改產品碼 → 測試通過」的序列，55% 只改產品碼沒動測試。散文要求對這一族無效，
所以改成會失敗的檢查。

判定方式
--------
不檢查「先寫了哪個檔」（commit 順序可以事後整理，沒有資訊量），而是檢查結果。兩次測試都在
**暫存 worktree** 裡執行，檢查對象是已 commit 的 HEAD，使用者的工作樹從頭到尾不被改寫：

1. 在暫存 worktree（detached 在 HEAD）跑本分支改到的測試檔，必須全綠。這是正向對照，排除
   「依賴沒裝」造成的假紅——少了它，任何環境故障都會被誤判成 RED 而放行。
   在這一步之前先執行 stack 的 `setup`：`npm ci --prefix plugins/sdd`（與 `make sdd-parser-deps` 同一個指令；
   `plugins/sdd/scripts/tests` 的 vitest trace 測試需要它的 typescript，暫存 worktree 沒有 node_modules）。
   失敗是 exit 2。
2. 在同一個暫存 worktree 內，把產品碼（見下方「產品碼」）換成 merge-base 的版本，測試維持分支版本，再跑一次。
   - `feat` / `fix`：必須轉紅。仍然全綠代表這些測試在舊程式碼上也會過，抓不到這次的改動。
   - `refactor` / `perf`：必須維持綠。轉紅代表測試的期望值變了，不是純重構。
3. 刪除暫存 worktree。

**為什麼用暫存 worktree 而不是就地改寫**（yibi-mvp PR #2017 R1 mob review）：
初版在使用者的工作樹上把產品碼改成 base 版本、跑完再還原。R1 找出同一形狀的問題至少 6 個——
乾淨度檢查範圍不足、測試工具的副作用留在工作樹、還原可被 SIGTERM 中斷、unlink 例外讓後續還原不執行、
SIGKILL 後沒有任何 marker。就地改寫要守的是「不可中斷的還原」，在 SIGKILL 下原理上做不到；隔離之後，
這些失效最壞只會留下一個暫存 worktree，不會改寫使用者的檔案。隔離的前提是寫入不能跟著 symlink 跑出
暫存 worktree——HEAD 的 symlink 可以指向使用者 checkout，所以還原時先刪後寫、並確認父目錄仍在
暫存 worktree 內（`_inside`）。SIGKILL 會留下暫存目錄，需要手動 `git worktree remove --force --force`。

Exit code：0 = PASS、SKIP、EXEMPT 或 UNCHECKED（會印出原因；最後一行 `red-first: UNCHECKED` 的 exit 0
代表沒有檢查，不是通過）；1 = 違反 red-first（最後一行 `red-first: FAIL`）；2 = 前提不成立或工具失敗
（找不到測試工具、逾時、測試程序被 kill、rc 不是已知的測試失敗、未預期的例外）。

兩個輸出標記（參考 mattpocock/skills 的 tdd skill：tautological 測試與 issue #746）
------------------------------------------------------------------------------------
- `[WEAK-RED]`：紅燈來自 import／collection 失敗（新 symbol 在 base 不存在），不是測試斷言失敗。
  這種紅燈證明不了斷言有效——`assert total(xs) == sum(...)` 這種期望值與產品碼同源的
  tautological 測試照樣會轉紅。仍算 PASS，但會列出測試檔，reviewer 要逐一檢查。
- `[EXEMPT]`：PR body 有 `Red-first-exempt: <理由>` 行（允許前導空白、必須寫理由）。設定、
  接線、glue code 沒有獨立的正確答案可斷言，硬逼 red-first 只會產出 tautological 測試，所以
  留這條管道——但豁免由人審，腳本只負責大聲印出來，不代為認可。

產品碼與測試（yibi-stack 的對應）
--------------------------------
- 產品碼：下列根目錄底下、不在任何 `tests/` 目錄內、檔名不是 `test_*.py`／`*_test.py` 的 `.py` 與 `.sh`：
  `tasks/`、`scripts/`、`commands/scripts/`、`.claude/hooks/`、`plugins/**/scripts/`。`.sh` 算產品碼：
  本 repo 的 shell script 由 pytest 以 subprocess 測試。
- 測試：`pyproject.toml` testpaths（`TESTPATHS`）底下的 `test_*.py`／`*_test.py`（pytest 預設的
  `python_files`）。`scripts/tests/test_red_first_check.py` 確認 `TESTPATHS` 與 pyproject 一致。
  testpaths 沒列的 `tests/`（例如 `plugins/growth/skills/pr-retro-hard/scripts/tests/`）既不是產品碼也不執行：
  red-first 直接把路徑傳給 pytest，會繞過 testpaths，所以擋住它的是測試的 pattern。
- `conftest.py`、fixture、`tests/` 底下的 `.sh` 兩邊都不算（既不還原也不執行）。
- Markdown、JSON、SKILL.md 等不是產品碼：只改它們的 PR 是 `[SKIP]`。

已知限制（不守的東西）
----------------------
- 支援根目錄以外的 `.py`／`.sh`（`plugins/*/hooks/`、`plugins/harness/skills/protect-push/` 根層的腳本等）
  逐檔印 `[WARN]`。PR 的產品碼改動**全部**落在這些位置時，結論是 `[WARN] … 沒有檢查任何東西` 加最後一行
  `red-first: UNCHECKED`，exit 0 但不是通過，與「PR 真的沒有產品碼」的 `[SKIP]` 分開。
- 沒有副檔名的執行檔（`plugins/harness/hooks/session-start`、`scripts/resolve-skill-repo` 等）不在
  `.py`／`.sh` 的定義內，改它們的 PR 是 `[SKIP]`。
- 只還原上述產品碼。測試共用的 fixture、`conftest.py`、`pyproject.toml`、資料檔不還原；靠它們造成的行為差異
  不在判定範圍內。
- 有些腳本的行為由 SKILL.md 或 Markdown 驅動（例如 lint 規則讀 `.claude/rules/*.md`），只改 Markdown 的
  PR 是 `[SKIP]`，不會被檢查。
- RED 以「整組測試至少一個失敗」判定，不逐一檢查每個新測試都會紅。
- pytest 的 rc=1 包含 AttributeError 這類執行期錯誤，只有 collection error（rc=2）會標 `[WEAK-RED]`。
- 只跑分支改到的測試檔；沒動測試的 refactor／perf 印 `[SKIP]` 加一行 `[WARN]`（本 repo 的 CI 沒有
  Diff Coverage，改到的行有沒有被測到沒有任何檢查），結論仍是 `red-first: PASS`。動了測試的 refactor 也一樣
  另印 `[WARN]`：red-first 只確認跑到的測試維持綠，不確認改到的行有被執行。
- `pyproject.toml` 的 `addopts = "-m 'not slow'"` 對直接指定的檔案也生效：改到的測試檔若只有 slow 測試，
  pytest 回 rc=5（沒收集到測試），判定為工具失敗（exit 2），不是紅燈。
- 暫存 worktree 需要執行環境：`uv run` 會在暫存 worktree 建自己的 `.venv`、`npm ci` 會裝
  `plugins/sdd/node_modules`，第一次較慢；兩者都需要能讀到套件快取或網路。HEAD 還沒有
  `plugins/sdd/package.json` 的舊 commit（2026-12-13 實測 `69cb2321`）`npm ci` 會失敗，判定為 exit 2。
- 乾淨度檢查的範圍是整個 repo（stack 的 root 是 repo 根目錄）：有測試要跑時，任何未 commit 的改動或
  untracked 檔都讓它 exit 2。呼叫端 `red-first.sh` 本來就要求工作樹乾淨。
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NoReturn

RED_TYPES = {"feat", "fix"}
GREEN_TYPES = {"refactor", "perf"}
# 暫存 worktree 只有 tracked 檔；測試需要的 gitignored 設定從使用者的 checkout 複製。yibi-stack 沒有這類檔
ENV_FILES: tuple[str, ...] = ()
DEFAULT_TIMEOUT = 1800  # 秒，每一次測試執行；超過就 exit 2，不讓一個卡住的測試無限等下去

# pyproject.toml 的 [tool.pytest.ini_options] testpaths。scripts/tests/test_red_first_check.py 確認兩者一致：
# 這裡少列一個，改那個目錄的測試的 PR 會被判成「沒有改測試」；多列一個，pytest 不收集的檔會被拿去跑
TESTPATHS = (
    "tasks",
    ".claude/hooks/tests",
    "plugins/sdd/scripts/tests",
    "plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests",
    "plugins/dev-cycle/skills/pr-autopilot/scripts/tests",
    "plugins/dev-cycle/skills/issue-triage/scripts/tests",
    "plugins/3rd-tools/skills/codex-cli/scripts/tests",
    "commands/scripts/tests",
    "scripts/tests",
)
# 產品碼所在的根目錄（`plugins/**/scripts/` 以 regex 表示）
PROD_ROOTS = r"(tasks|scripts|commands/scripts|\.claude/hooks|plugins/(.*/)?scripts)/"


@dataclass
class Stack:
    name: str
    root: str  # 測試指令在這裡執行，也是乾淨度檢查的範圍；空字串代表 repo 根目錄
    prod: re.Pattern
    test_run: re.Pattern  # 會被實際執行的測試檔
    cmd: list[str]
    # 暫存 worktree 建好後、跑 HEAD 測試前，在 root 執行一次的指令（例如安裝依賴）
    setup: list[str] = field(default_factory=list)


def default_stacks() -> list[Stack]:
    return [
        Stack(
            "pytest",
            "",
            # 任何 tests/ 目錄內的檔、以及 test_*.py／*_test.py 都不是產品碼
            re.compile(
                r"^(?!(.*/)?tests/)(?!(.*/)?(test_[^/]*|[^/]*_test)\.py$)"
                + PROD_ROOTS
                + r".*\.(py|sh)$"
            ),
            re.compile(
                r"^("
                + "|".join(re.escape(p) for p in TESTPATHS)
                + r")/(.*/)?(test_[^/]*|[^/]*_test)\.py$"
            ),
            ["uv", "run", "pytest", "-q", "-p", "no:cacheprovider"],
            # 同 Makefile 的 sdd-parser-deps：plugins/sdd/scripts/tests 的 vitest trace 測試需要 typescript，
            # 暫存 worktree 沒有 node_modules（2026-12-13 在乾淨 worktree 實測：不裝就在 HEAD 上失敗）
            setup=[
                "npm",
                "ci",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--prefix",
                "plugins/sdd",
            ],
        ),
    ]


# 有產品碼、但本檢查器跑不了它的測試的位置：支援根目錄以外、不在 tests/ 目錄內的 .py／.sh。
# 不列的話改 plugins/*/hooks/ 這類檔的 PR 會印安靜的 [SKIP]
UNSUPPORTED = re.compile(r"^(?!(.*/)?tests/)(?!" + PROD_ROOTS + r").*\.(py|sh)$")
# plugins/dev-cycle/skills/pr-cycle-deep/scripts/red-first.sh 以這兩種輸出判定 `unchecked`（整行標記，
# 或含這句話的行）。逐檔的 [WARN] 不可含這句話，否則有檢查的 PR 會被報成 unchecked
UNCHECKED_SENTENCE = "red-first 沒有檢查任何東西"
UNCHECKED_MARKER = "red-first: UNCHECKED"


@dataclass
class Change:
    status: str  # A / M / D / R（T 型別變更視同 M）
    path: str  # HEAD 端路徑（D 則為 base 端路徑）
    old: str | None = None  # R 的 base 端路徑


@dataclass
class Plan:
    prod: dict[str, list[Change]] = field(default_factory=dict)
    tests: dict[str, list[str]] = field(default_factory=dict)
    unsupported: list[str] = field(default_factory=list)


def fatal(msg: str) -> NoReturn:
    # 前提不成立一律 exit 2；raise SystemExit("字串") 會變成 exit 1，與「違反 red-first」撞號
    print(msg, file=sys.stderr)
    raise SystemExit(2)


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True, text=True
    )
    if check and r.returncode != 0:
        fatal(f"[FAIL] git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def expected_from_title(title: str) -> str | None:
    m = re.match(r"^([a-z]+)(\([^)]*\))?!?:", title.strip())
    if not m:
        return None
    t = m.group(1)
    if t in RED_TYPES:
        return "red"
    if t in GREEN_TYPES:
        return "green"
    return "skip"


def parse_name_status(out: str) -> list[Change]:
    """解析 `git diff --name-status -z -M`。

    `-z` 是必要的：不加時 git 會把非 ASCII 路徑加引號並跳脫（`"tasks/\\350..."`），
    regex 對不上，產品碼改動會變成假 SKIP。
    """
    tokens = out.split("\0")
    changes, i = [], 0
    while i < len(tokens) and tokens[i]:
        status = tokens[i][0]
        if status in ("R", "C"):
            changes.append(
                Change(
                    "R" if status == "R" else "A",
                    tokens[i + 2],
                    tokens[i + 1] if status == "R" else None,
                )
            )
            i += 3
        else:
            changes.append(Change("M" if status == "T" else status, tokens[i + 1]))
            i += 2
    return changes


def build_plan(repo: Path, base: str, stacks: list[Stack]) -> Plan:
    out = git(repo, "diff", "--name-status", "-z", "-M", f"{base}...HEAD")
    plan = Plan()
    for ch in parse_name_status(out):
        for st in stacks:
            paths = [ch.path] + ([ch.old] if ch.old else [])
            if any(st.prod.match(p) for p in paths):
                plan.prod.setdefault(st.name, []).append(ch)
            elif ch.status != "D" and st.test_run.match(ch.path):
                plan.tests.setdefault(st.name, []).append(ch.path)
        if UNSUPPORTED.match(ch.path):
            plan.unsupported.append(ch.path)
    return plan


def _rel(st: Stack, path: str) -> str:
    """repo 相對路徑 → stack root 相對路徑。root 為空字串（repo 根目錄）時原樣回傳，不可切掉開頭字元。"""
    return path[len(st.root) + 1 :] if st.root else path


def run_tests(tree: Path, st: Stack, tests: list[str], log: Path, timeout: int) -> int:
    return run_in_tree(tree, st, st.cmd + [_rel(st, t) for t in tests], log, timeout)


def run_in_tree(
    tree: Path,
    st: Stack,
    cmd: list[str],
    log: Path,
    timeout: int,
    tool: str = "測試工具",
    what: str = "測試",
) -> int:
    """在暫存 worktree 的 stack 目錄執行指令（測試或 setup）；逾時與中斷時殺掉整個 process group。

    tool／what 只用在錯誤訊息：跑 setup 時是「安裝指令」／「安裝依賴」，不是「測試」。
    """
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    with log.open("w") as fh:
        try:
            # 自成一個 process group：`uv run` 是 spawn 而不是 exec，只殺直接子程序的話，底下的
            # pytest 會變成孤兒，在本程式 exit 2 之後繼續連 DB（PR #2017 R2，silent-failure 重現）
            p = subprocess.Popen(
                cmd,
                cwd=tree / st.root,
                stdout=fh,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError:
            fatal(f"[FAIL] {st.name}: 找不到{tool} `{cmd[0]}`，無法判定（不是 red-first 違規）")
        try:
            return p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(p)
            fatal(f"[FAIL] {st.name}: {what}超過 {timeout} 秒未結束，已中止，無法判定。log: {log}")
        except BaseException:
            _kill_group(p)  # SIGTERM／Ctrl-C：先殺整組再往外拋，讓暫存 worktree 可以被刪除
            raise


def _kill_group(p: subprocess.Popen) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(p.pid, signal.SIGKILL)
    p.wait()


def classify(stack: str, rc: int, log: Path) -> str:
    """把一次測試執行分成 pass / red（測試失敗）/ weak（import 或編譯失敗）/ error（工具失敗）。

    error 一律回 exit 2：測試程序被 kill（負 rc）、pytest 的 rc=5（沒收集到測試）等都不是
    「測試抓到了改動」，把它們當紅燈放行正是 R1 重現的 P4（mobile 被 SIGKILL 仍判 PASS）。
    """
    if rc == 0:
        return "pass"
    if stack == "pytest":  # 1 = 測試失敗、2 = collection error
        return {1: "red", 2: "weak"}.get(rc, "error")
    # 不認得的 stack 一律當工具失敗。story-engine 這裡另有 vitest 的輸出分類，yibi-stack 沒有 vitest stack
    return "error"


EXEMPT_RE = re.compile(r"^[ \t]*Red-first-exempt:(.*)$", re.M)


def find_exemption(body: str) -> str | None:
    """回傳 PR body 的豁免理由；沒有 marker 回 None；marker 沒寫理由直接 fatal。"""
    # str.strip() 會去掉全形空白與 NBSP，只打空白的理由不算理由
    reasons = [r.strip() for r in EXEMPT_RE.findall(body)]
    if not reasons:
        return None
    if not all(reasons):
        fatal("[FAIL] `Red-first-exempt:` 必須寫理由（例如：只改 DI 接線，沒有可獨立斷言的行為）")
    return "；".join(reasons)


def tail(log: Path, n: int = 15) -> str:
    lines = log.read_text(errors="replace").splitlines()
    return "\n".join("    " + x for x in lines[-n:])


class IsolatedTree:
    """暫存 worktree（detached 在 HEAD）；離開時一律刪除。使用者的工作樹不被改寫。"""

    def __init__(self, repo: Path, head: str):
        self.repo, self.head = repo, head
        self.parent: Path | None = None
        self.path: Path | None = None

    def __enter__(self) -> Path:
        # 清掉「目錄已不存在」的 worktree 登記（例如使用者手動刪了暫存目錄）。它清不掉 SIGKILL 留下
        # 的暫存目錄本身——那個目錄還在，登記也就還有效；SIGKILL 後的殘留要手動
        # `git worktree remove --force --force <path>`
        git(self.repo, "worktree", "prune")
        # `__enter__` 拋出例外時 Python 不會呼叫 `__exit__`，所以這裡要自己清理。SIGTERM 落在
        # `worktree add` 期間會留下 locked 的 worktree（PR #2017 R2，四個聲部一致、兩個已重現）
        try:
            self.parent = Path(tempfile.mkdtemp(prefix="red-first-"))
            self.path = self.parent / "wt"
            git(self.repo, "worktree", "add", "--detach", "--quiet", str(self.path), self.head)
            for rel in ENV_FILES:
                src, dst = self.repo / rel, self.path / rel
                if src.is_file() and dst.parent.is_dir():
                    shutil.copyfile(src, dst)
        except BaseException:
            self._cleanup()
            raise
        return self.path

    def __exit__(self, exc_type, *_) -> None:
        leftover = self._cleanup()
        if leftover and exc_type is None:
            # 清理失敗不可靜默：殘留的 worktree 會佔住 branch、留下複製過去的 .env
            fatal(
                f"[FAIL] 暫存 worktree 沒有刪乾淨：{leftover}；請手動 `git worktree remove --force --force`"
            )

    def _cleanup(self) -> str | None:
        """刪除暫存 worktree；回傳殘留的路徑（沒有殘留回 None）。清理期間忽略 SIGTERM。"""
        try:
            old = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        except ValueError:  # 不在 main thread
            old = None
        try:
            if self.path is not None:
                # 兩個 --force：連 locked 的 worktree 也刪（`worktree add` 被中斷時會留下 lock）
                git(
                    self.repo,
                    "worktree",
                    "remove",
                    "--force",
                    "--force",
                    str(self.path),
                    check=False,
                )
            if self.parent is not None:
                shutil.rmtree(self.parent, ignore_errors=True)
            git(self.repo, "worktree", "prune", check=False)
            if self.parent is not None and self.parent.exists():
                return str(self.parent)
            if self.path is not None:
                listed = git(self.repo, "worktree", "list", "--porcelain", check=False)
                # macOS 的 mkdtemp 回傳 /var/...，git 可能記成解析後的 /private/var/...；兩種都比
                if str(self.path) in listed or str(self.path.resolve()) in listed:
                    return str(self.path)
            return None
        finally:
            if old is not None:
                signal.signal(signal.SIGTERM, old)


def _inside(tree: Path, p: Path) -> Path:
    """確認 p 的父目錄解析後仍在暫存 worktree 內，否則 fatal。

    HEAD 的 symlink 可以指向 repo 外的絕對路徑（例如使用者 checkout 的同一個檔）；沿著它寫入或
    刪除，就會改到使用者的工作樹（PR #2017 R2 Critical，Codex 找到、lead 重現）。
    """
    parent = p.parent.resolve()
    if not parent.is_relative_to(tree.resolve()):
        fatal(f"[FAIL] {p} 的父目錄解析到暫存 worktree 之外（{parent}），拒絕寫入")
    return p


def revert_to_base(tree: Path, base: str, changes: list[Change]) -> None:
    """在暫存 worktree 內把產品碼換成 base 版本（不碰使用者的工作樹）。

    分兩段：先刪掉 HEAD 端的每個路徑，再依 base 的檔案型別（`git ls-tree` 的 mode）重建。
    必須先刪：`T`（一般檔 ↔ symlink）與 `M` 的 symlink 若留在原位，`write_bytes` 會沿著它寫出去。
    """
    for c in changes:
        dst = _inside(tree, tree / c.path)
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
    for c in changes:
        if c.status not in ("M", "D", "R"):
            continue
        src = c.old if c.status == "R" else c.path
        r = subprocess.run(["git", "-C", str(tree), "show", f"{base}:{src}"], capture_output=True)
        if r.returncode != 0:
            fatal(f"[FAIL] git show {base}:{src}: {r.stderr.decode(errors='replace').strip()}")
        mode = git(tree, "ls-tree", "-z", base, "--", src).split(" ", 1)[0]
        # mkdir 之前先確認：父目錄若是 HEAD 留下、指向外面的 symlink，mkdir 會在外面建目錄
        dst = _inside(tree, tree / src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if mode == "120000":
            os.symlink(r.stdout.decode(), dst)
        else:
            dst.write_bytes(r.stdout)
            if mode == "100755":
                # yibi-stack 的 .sh 是產品碼，測試常直接執行它；新建的檔沒有執行權限，不補的話 base 上是
                # PermissionError，refactor 被誤判成 FAIL、feat 被誤判成紅燈（story-engine 不還原 .sh，沒有這一步）
                dst.chmod(0o755)


def check(
    repo: Path,
    base_ref: str,
    expect: str,
    stacks: list[Stack],
    logdir: Path,
    timeout: int = DEFAULT_TIMEOUT,
) -> int:
    base = git(repo, "merge-base", base_ref, "HEAD").strip()
    head = git(repo, "rev-parse", "HEAD").strip()
    print(f"red-first: base={base[:10]} ({base_ref}) head={head[:10]} expect={expect}")
    if expect == "skip":
        print("[SKIP] PR 類型不要求 red-first（只有 feat/fix 要紅、refactor/perf 要綠）")
        return 0
    plan = build_plan(repo, base, stacks)
    for p in plan.unsupported:
        print(f"[WARN] 檢查器不支援的目錄，未檢查：{p}")
    if not plan.prod:
        if plan.unsupported:
            # 與「PR 真的沒有產品碼」分開：這裡的 exit 0 只代表檢查器看不到，不代表通過（yibi-mvp issue #2091）
            print(
                f"[WARN] 產品碼改動只在檢查器不支援的目錄（{len(plan.unsupported)} 個檔），"
                f"{UNCHECKED_SENTENCE}，不是通過；請另附證據（例如手動 mutation）"
            )
            print(UNCHECKED_MARKER)
        else:
            print(
                "[SKIP] 沒有 tasks/、scripts/、commands/scripts/、.claude/hooks/、plugins/**/scripts/ 的 "
                ".py／.sh 產品碼改動"
            )
        return 0

    by_name = {s.name: s for s in stacks}
    runnable = {}
    verdict = 0
    for name, changes in plan.prod.items():
        tests = plan.tests.get(name, [])
        if not tests:
            if expect == "red":
                print(f"[FAIL] {name}: 改了 {len(changes)} 個產品碼檔，但沒有新增或修改任何測試檔")
                verdict = 1
            else:
                print(f"[SKIP] {name}: refactor 沒動測試，沒有測試可跑")
        if expect == "green":
            # 本 repo 的 CI 沒有 Diff Coverage；red-first 只確認測試維持綠、不確認這些行被執行。
            # 有沒有動測試都一樣，所以不放在上面的 `if not tests` 裡
            print(
                f"[WARN] {name}: 本 repo 的 CI 沒有 Diff Coverage，以下改動沒有任何檢查確認被測到："
                f"{', '.join(c.path for c in changes)}"
            )
        if not tests:
            continue
        runnable[name] = tests
    if not runnable:
        # 不跑任何測試就不需要乾淨度檢查；初版在這裡對空的路徑清單跑 `git status --porcelain --`，
        # 等於掃整個 repo，任何無關的 untracked 檔都讓它回 exit 2（R1 C1）
        return conclude(verdict)

    # 檢查對象是已 commit 的 HEAD。stack 目錄內有未 commit 改動時拒絕執行：使用者多半以為那些
    # 改動也被檢查了，結果卻不是。範圍是整個 stack 目錄（含測試與未列入 PR 的產品碼，R1 C4）；
    # root 是空字串時就是整個 repo
    roots = [by_name[n].root or "." for n in runnable]
    dirty = git(repo, "status", "--porcelain", "--", *roots)
    if dirty.strip():
        fatal(
            "[FAIL] 以下路徑有未 commit 的改動。red-first 檢查的是已 commit 的 HEAD，"
            f"請先 commit 或 stash 再執行：\n{dirty}"
        )

    results = {}

    def _on_term(*_):
        raise KeyboardInterrupt  # 讓 with 區塊的 __exit__ 在被 kill 時也會刪除暫存 worktree

    old_handler = signal.signal(signal.SIGTERM, _on_term)
    try:
        with IsolatedTree(repo, head) as tree:
            # 0. 安裝依賴（只有宣告 setup 的 stack）。失敗屬前提不成立，不是 red-first 違規
            for name in runnable:
                st = by_name[name]
                if not st.setup:
                    continue
                log = logdir / f"red-first-{name}-setup.log"
                setup_rc = run_in_tree(
                    tree, st, st.setup, log, timeout, tool="安裝指令", what="安裝依賴"
                )
                if setup_rc != 0:
                    print(
                        f"[FAIL] {name}: 安裝依賴失敗（`{' '.join(st.setup)}` rc={setup_rc}），無法判定。"
                        f"log: {log}\n{tail(log)}"
                    )
                    return 2
                print(f"[OK] {name}: 已安裝依賴（`{' '.join(st.setup)}`）")
            # 1. 正向對照：HEAD 上必須全綠
            for name, tests in runnable.items():
                log = logdir / f"red-first-{name}-head.log"
                rc = run_tests(tree, by_name[name], tests, log, timeout)
                if rc != 0:
                    print(
                        f"[FAIL] {name}: 測試在 HEAD 就沒過（rc={rc}），無法判定紅燈來源。log: {log}\n{tail(log)}"
                    )
                    return 2
                print(f"[OK] {name}: HEAD 上 {len(tests)} 個測試檔全綠")
            # 2. 產品碼換成 base 後再跑（只動暫存 worktree）
            revert_to_base(tree, base, [c for n in runnable for c in plan.prod[n]])
            for name, tests in runnable.items():
                log = logdir / f"red-first-{name}-base.log"
                rc = run_tests(tree, by_name[name], tests, log, timeout)
                results[name] = (rc, classify(name, rc, log), log)
    finally:
        signal.signal(signal.SIGTERM, old_handler)

    for name, (rc, kind, log) in results.items():
        tests = runnable[name]
        if kind == "error":
            print(
                f"[FAIL] {name}: base 產品碼上的失敗不是測試失敗（rc={rc}），無法判定。log: {log}\n{tail(log)}"
            )
            return 2
        if expect == "red":
            if kind == "pass":
                print(
                    f"[FAIL] {name}: 產品碼換成 base 後，{len(tests)} 個測試檔仍全綠——"
                    f"這些測試抓不到這次的改動。log: {log}"
                )
                verdict = 1
            elif kind == "weak":
                # 紅燈只證明「新 symbol 在 base 不存在」，證明不了斷言本身有效
                print(
                    f"[OK] {name}: base 產品碼上轉紅（rc={rc}, import／collection 失敗）\n"
                    f"[WEAK-RED] {name}: 紅燈來自 import／collection 失敗，不是測試斷言失敗；"
                    f"reviewer 須確認這些測試的期望值不是用產品碼同一套算法算出來的：{', '.join(tests)}"
                )
            else:
                print(f"[OK] {name}: base 產品碼上轉紅（rc={rc}, 測試失敗）")
        else:
            if kind != "pass":
                print(
                    f"[FAIL] {name}: refactor 但測試在 base 產品碼上會紅（rc={rc}），期望值改變了。"
                    f"log: {log}\n{tail(log)}"
                )
                verdict = 1
            else:
                print(f"[OK] {name}: base 產品碼上維持綠，行為保持")
    return conclude(verdict)


def conclude(verdict: int) -> int:
    """印最後一行結論（`red-first.sh` 以整行比對）。"""
    if verdict:
        print("red-first: FAIL")
        return verdict
    print("red-first: PASS")
    return 0


# ---------------------------------------------------------------- self-test


@dataclass
class _Link:
    """self-test 用：commit 一個 symlink。absolute=True 時指向使用者 checkout 內的 target（絕對路徑）。"""

    target: str
    absolute: bool = True


class _Boom:
    """self-test 用：在 check() 內部丟出未預期的例外。"""

    def match(self, _path: str):
        raise RuntimeError("boom")


# 假的測試執行器：以 `tasks/calc/calc.py` 內容是否含 `mul` 分辨 HEAD 與 base，在 base 上模擬各種結果。
# 引數：`fake.py <mode> <預期的測試檔引數，以 | 分隔> <need_setup 0|1> <實際收到的引數…>`；
# setup 模式只有 <mode>。cwd 是暫存 worktree 的 repo 根目錄（stack root 為空字串）
FAKE_RUNNER = r"""
import os, pathlib, signal, sys, time
mode = sys.argv[1]
src = pathlib.Path("tasks/calc/calc.py")
is_head = src.exists() and "mul" in src.read_text()
if mode.startswith("setup"):
    # RF_SETUP 只證明 setup 執行過；執行位置由 .rf-setup（寫在 cwd 的相對路徑）證明：
    # need_setup=1 的測試在自己的 cwd 找不到它就失敗，self-test 另外確認使用者 repo 沒有這個檔
    pathlib.Path(os.environ["RF_SETUP"]).write_text(os.getcwd())
    pathlib.Path(".rf-setup").write_text(os.getcwd())
    sys.exit(0 if mode == "setup-ok" else 1)
want_args = [a for a in sys.argv[2].split("|") if a]
need_setup = sys.argv[3] == "1"
print("args=" + " ".join(sys.argv[4:]))
if sys.argv[4:] != want_args:
    print(f"[fake] 測試檔引數不符：want={want_args} got={sys.argv[4:]}"); sys.exit(3)
if need_setup and not pathlib.Path(".rf-setup").is_file():
    print("[fake] setup 沒有在這個 cwd 執行（找不到 .rf-setup）"); sys.exit(3)
if mode == "write":
    pathlib.Path("side_effect.lock").write_text("rewritten by the test tool\n")
if os.environ.get("RF_STARTED"):
    pathlib.Path(os.environ["RF_STARTED"]).write_text(str(os.getpid()))  # SIGTERM 案例等這個才送訊號
if mode == "orphan":
    import subprocess
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pathlib.Path(os.environ["RF_PIDFILE"]).write_text(str(kid.pid))
if mode in ("sleep", "slow", "orphan"):
    time.sleep(30)
if is_head:
    sys.exit(0)
if mode in ("red", "write"):
    print("FAILED tasks/calc/tests/test_calc.py::test_mul - assert 5 == 6"); sys.exit(1)
if mode == "kill":
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(int(mode.removeprefix("rc")))
"""

# 假的測試執行器必須收到的測試檔引數：stack root 是 repo 根目錄，所以就是 repo 相對路徑（不可被切掉開頭字元）
FAKE_ARGS = "tasks/calc/tests/test_calc.py"


def _selftest() -> int:
    py = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    # 分類 pattern 直接取生產用的 default_stacks()，只把指令換成 pytest、拿掉 setup（暫存 repo 沒有 uv 專案
    # 也沒有 plugins/sdd）。自己另寫一份 pattern 的話，生產 pattern 漏掉目錄時 self-test 仍全綠（yibi-mvp issue #2091 的形狀）
    fake_dir = Path(tempfile.mkdtemp(prefix="red-first-fake-"))
    (fake_dir / "fake.py").write_text(FAKE_RUNNER)
    os.environ["RF_SETUP"] = str(fake_dir / "setup.marker")  # 假的 setup 指令把 cwd 寫進這個檔
    try:
        return _selftest_cases(py, fake_dir)
    finally:
        del os.environ["RF_SETUP"]
        shutil.rmtree(fake_dir, ignore_errors=True)


def _selftest_cases(py: list[str], fake_dir: Path) -> int:
    prod = default_stacks()[0]
    pt = [replace(prod, cmd=py, setup=[])]

    def fake(mode: str, setup: str | None = None) -> list[Stack]:
        cmd = [sys.executable, str(fake_dir / "fake.py"), mode, FAKE_ARGS, "1" if setup else "0"]
        return [
            replace(
                prod,
                cmd=cmd,
                setup=[sys.executable, str(fake_dir / "fake.py"), setup] if setup else [],
            )
        ]

    CALC_V1 = "def add(a, b):\n    return a + b\n"
    # 測試放在 tasks/calc/tests/，parents[1] 是 tasks/calc/
    IMPORT = "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1]))\n"
    TEST_V1 = IMPORT + "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    GATE_V1 = "def limit():\n    return 1\n"
    # 測試放在 scripts/tests/，parents[1] 是 scripts/
    GATE_IMPORT = (
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1]))\n"
    )
    # .sh 產品碼：測試以 subprocess 執行它（yibi-stack 的 shell script 都這樣測）
    SH_V1 = "#!/usr/bin/env bash\necho 1\n"
    SH_TEST = (
        "import pathlib, subprocess\nSH = pathlib.Path(__file__).parents[1] / 'greet.sh'\n\n"
        "def test_greet():\n    out = subprocess.run(['bash', str(SH)], capture_output=True, text=True).stdout\n"
        "    assert out == '2\\n'\n"
    )

    def mkrepo(tmp: Path) -> Path:
        repo = tmp / "r"
        for p, c in {
            "tasks/calc/calc.py": CALC_V1,
            "tasks/calc/helper.py": "H = 1\n",
            "scripts/gate.py": GATE_V1,
            "scripts/greet.sh": SH_V1,
            "tasks/calc/tests/test_calc.py": TEST_V1,
            "uv.lock": "lock v1\n",
        }.items():
            (repo / p).parent.mkdir(parents=True, exist_ok=True)
            (repo / p).write_text(c)
        (repo / "scripts/greet.sh").chmod(0o755)  # 可執行檔：git 記成 100755，還原時要保留
        for a in (
            ["init", "-q", "-b", "main"],
            ["config", "user.email", "t@t"],
            ["config", "user.name", "t"],
            ["config", "commit.gpgsign", "false"],
            ["config", "core.hooksPath", "/dev/null"],
            ["add", "-A"],
            ["commit", "-qm", "base"],
            ["checkout", "-qb", "feat"],
        ):
            git(repo, *a)
        return repo

    def commit(repo: Path, files: dict[str, str | _Link | None]) -> None:
        for p, c in files.items():
            if c is None:
                git(repo, "rm", "-q", p)
            elif isinstance(c, _Link):
                (repo / p).parent.mkdir(parents=True, exist_ok=True)
                (repo / p).unlink(missing_ok=True)
                os.symlink(repo / c.target if c.absolute else c.target, repo / p)
            else:
                (repo / p).parent.mkdir(parents=True, exist_ok=True)
                if (repo / p).is_symlink():
                    (
                        repo / p
                    ).unlink()  # 不 unlink 的話 write_text 會沿 symlink 寫到 target（yibi-mvp PR #2017 R2 的同一形狀）
                (repo / p).write_text(c)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "change")

    def snapshot(repo: Path) -> dict[str, bytes]:
        return {
            str(p.relative_to(repo)): p.read_bytes()
            for p in repo.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(repo).parts
        }

    MUL = CALC_V1 + "def mul(a, b):\n    return a * b\n"
    MUL_FILES = {
        "tasks/calc/calc.py": MUL,
        "tasks/calc/tests/test_calc.py": TEST_V1
        + "\nfrom calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
    }
    FIX_FILES = {
        "tasks/calc/calc.py": "def add(a, b):\n    return int(a) + int(b)\n",
        "tasks/calc/tests/test_calc.py": TEST_V1
        + "\ndef test_str():\n    assert add('1', '2') == 3\n",
    }
    PROD_ONLY = {"tasks/calc/calc.py": MUL}
    BE_FAKE = {"tasks/calc/calc.py": MUL, "tasks/calc/tests/test_calc.py": "# v2\n"}
    GATE_REFACTOR = {"scripts/gate.py": "def limit():\n    n = 1\n    return n\n"}

    # (label, argv, files, want_rc, 輸出必須含, 輸出不得含, PR body, stacks, 執行前的額外動作)
    cases = [
        (
            "feat 新 symbol + 會紅的測試 → 弱紅燈並列出測試檔",
            ["--expect", "red"],
            MUL_FILES,
            0,
            ["[WEAK-RED]", "tasks/calc/tests/test_calc.py", "red-first: PASS"],
            [],
            None,
            pt,
            None,
        ),
        (
            "fix 改行為 + 斷言新行為 → 測試失敗紅燈",
            ["--expect", "red"],
            FIX_FILES,
            0,
            ["測試失敗"],
            ["[WEAK-RED]"],
            None,
            pt,
            None,
        ),
        (
            "feat 測試在舊碼也會過",
            ["--expect", "red"],
            {
                "tasks/calc/calc.py": MUL,
                "tasks/calc/tests/test_calc.py": TEST_V1
                + "\ndef test_again():\n    assert add(2, 2) == 4\n",
            },
            1,
            ["red-first: FAIL"],
            [],
            None,
            pt,
            None,
        ),
        # feat／fix 剛要求測試在 base 轉紅，印「沒有 Diff Coverage」的 WARN 會與這個判定互相矛盾（yibi-mvp issue #2094）
        (
            "feat 只改產品碼沒測試",
            ["--expect", "red"],
            PROD_ONLY,
            1,
            ["pytest: 改了 1 個", "red-first: FAIL"],
            ["Diff Coverage"],
            None,
            pt,
            None,
        ),
        # R1 C1：沒有測試可跑時不做乾淨度檢查；repo 根目錄的無關 untracked 檔不影響判定
        (
            "feat 沒測試 + 無關 untracked 檔 → 仍是 1",
            ["--expect", "red"],
            PROD_ONLY,
            1,
            [],
            [],
            None,
            pt,
            lambda r: (r / "notes.txt").write_text("unrelated\n"),
        ),
        (
            "refactor 沒動測試 + 無關 untracked 檔 → SKIP 加 WARN，結論 PASS",
            ["--expect", "green"],
            PROD_ONLY,
            0,
            [
                "[SKIP] pytest: refactor 沒動測試，沒有測試可跑",
                "沒有 Diff Coverage",
                "tasks/calc/calc.py",
                "red-first: PASS",
            ],
            ["UNCHECKED"],
            None,
            pt,
            lambda r: (r / "notes.txt").write_text("unrelated\n"),
        ),
        (
            "refactor 行為保持",
            ["--expect", "green"],
            {
                "tasks/calc/calc.py": "def add(a, b):\n    total = a + b\n    return total\n",
                "tasks/calc/tests/test_calc.py": TEST_V1
                + "\ndef test_zero():\n    assert add(0, 0) == 0\n",
            },
            0,
            ["維持綠", "沒有 Diff Coverage", "red-first: PASS"],
            [],
            None,
            pt,
            None,
        ),
        (
            "refactor 但期望值變了",
            ["--expect", "green"],
            {
                "tasks/calc/calc.py": "def add(a, b):\n    return a + b + 1\n",
                "tasks/calc/tests/test_calc.py": TEST_V1.replace("== 3", "== 4"),
            },
            1,
            ["red-first: FAIL"],
            [],
            None,
            pt,
            None,
        ),
        (
            "HEAD 上測試就是紅的",
            ["--expect", "red"],
            {
                "tasks/calc/calc.py": CALC_V1 + "def mul(a, b):\n    return a + b\n",
                "tasks/calc/tests/test_calc.py": MUL_FILES["tasks/calc/tests/test_calc.py"],
            },
            2,
            ["HEAD 就沒過"],
            [],
            None,
            pt,
            None,
        ),
        (
            "新增產品碼檔 + 會紅的測試",
            ["--expect", "red"],
            {
                "tasks/calc/sub.py": "def sub(a, b):\n    return a - b\n",
                "tasks/calc/tests/test_sub.py": IMPORT
                + "from sub import sub\n\ndef test_sub():\n    assert sub(3, 1) == 2\n",
            },
            0,
            [],
            [],
            None,
            pt,
            None,
        ),
        # R1 I6／I5：改名、刪除、非 ASCII 路徑（不加 -z 時 git 會加引號，regex 對不上變成假 SKIP）
        # 改名：base 上舊路徑必須還原。測試先試新名、再退回舊名，所以「舊路徑有還原」會是斷言失敗，
        # 「舊路徑沒還原」會是 import 失敗——兩者輸出不同（mutation M8 曾因兩者都是 import 失敗而存活）
        (
            "改名產品碼檔 + 舊路徑必須還原",
            ["--expect", "red"],
            {
                "tasks/calc/calc.py": None,
                "tasks/calc/calc2.py": MUL,
                "tasks/calc/tests/test_calc.py": IMPORT
                + "try:\n    import calc2 as m\nexcept ImportError:\n    import calc as m\n\n"
                "def test_mul():\n    assert hasattr(m, 'mul')\n",
            },
            0,
            ["測試失敗"],
            ["[WEAK-RED]"],
            None,
            pt,
            None,
        ),
        (
            "刪除產品碼檔 + 斷言它已不存在",
            ["--expect", "red"],
            {
                "tasks/calc/helper.py": None,
                "tasks/calc/tests/test_calc.py": TEST_V1
                + "\nimport importlib.util\n\ndef test_gone():\n"
                "    assert importlib.util.find_spec('helper') is None\n",
            },
            0,
            ["測試失敗"],
            [],
            None,
            pt,
            None,
        ),
        # R2 Critical：HEAD 把一般檔改成指向使用者 checkout 的絕對 symlink（`T`）。還原時若沿著
        # symlink 寫入，base 的 `H = 1` 會覆寫使用者的 calc.py——untouched 會轉 False
        (
            "一般檔改成指向使用者 checkout 的 symlink → 不得寫穿",
            ["--expect", "red"],
            {
                "tasks/calc/helper.py": _Link("tasks/calc/calc.py"),
                "tasks/calc/tests/test_calc.py": TEST_V1 + "\nimport helper\n\ndef test_alias():\n"
                "    assert hasattr(helper, 'add')\n",
            },
            0,
            ["測試失敗"],
            [],
            None,
            pt,
            None,
        ),
        (
            "非 ASCII 產品碼路徑",
            ["--expect", "red"],
            {
                "tasks/calc/計算.py": "def 乘(a, b):\n    return a * b\n",
                "tasks/calc/tests/test_計算.py": IMPORT
                + "from 計算 import 乘\n\ndef test_乘():\n    assert 乘(2, 3) == 6\n",
            },
            0,
            ["[WEAK-RED]"],
            ["[SKIP] 沒有"],
            None,
            pt,
            None,
        ),
        # 以下經 --title 走 expected_from_title，涵蓋入口的標題解析層
        (
            "標題 fix(...) 推導出 red",
            ["--title", "fix(calc): 修正字串相加"],
            FIX_FILES,
            0,
            ["expect=red"],
            [],
            None,
            pt,
            None,
        ),
        (
            "標題 refactor! 推導出 green",
            ["--title", "refactor(calc)!: 改寫"],
            {
                "tasks/calc/calc.py": "def add(a, b):\n    return a + b + 1\n",
                "tasks/calc/tests/test_calc.py": TEST_V1.replace("== 3", "== 4"),
            },
            1,
            ["expect=green"],
            [],
            None,
            pt,
            None,
        ),
        (
            "標題 docs 類型 → SKIP",
            ["--title", "docs: 補說明"],
            {"tasks/calc/calc.py": CALC_V1 + "# note\n"},
            0,
            ["[SKIP]"],
            [],
            None,
            pt,
            None,
        ),
        (
            "標題不是 conventional 格式",
            ["--title", "隨便寫的標題"],
            MUL_FILES,
            2,
            [],
            [],
            None,
            pt,
            None,
        ),
        ("--expect auto 沒給 --title", [], MUL_FILES, 2, [], [], None, pt, None),
        # 豁免：有理由 → EXEMPT exit 0 且不跑測試；沒理由（含只打全形空白）→ exit 2；行中出現不算
        (
            "豁免有理由",
            ["--expect", "red"],
            PROD_ONLY,
            0,
            ["[EXEMPT]", "只改 DI 接線"],
            ["red-first: base="],
            "## 改動\n  Red-first-exempt: 只改 DI 接線\n",
            pt,
            None,
        ),
        (
            "豁免沒寫理由",
            ["--expect", "red"],
            MUL_FILES,
            2,
            [],
            [],
            "Red-first-exempt:   \n",
            pt,
            None,
        ),
        (
            "豁免理由只有全形空白",
            ["--expect", "red"],
            MUL_FILES,
            2,
            [],
            [],
            "Red-first-exempt:　 \n",
            pt,
            None,
        ),
        (
            "行中出現 marker 不算豁免",
            ["--expect", "red"],
            PROD_ONLY,
            1,
            [],
            ["[EXEMPT]"],
            "說明：不要寫 Red-first-exempt: 除非必要\n",
            pt,
            None,
        ),
        # R1 C4：有測試要跑時，repo 內有未 commit 改動（未列入 PR 的產品碼、測試檔、untracked 檔）→ exit 2 且保留原樣
        (
            "未列入 PR 的產品碼有未 commit 改動",
            ["--expect", "red"],
            MUL_FILES,
            2,
            [],
            [],
            None,
            pt,
            lambda r: (r / "tasks/calc/helper.py").write_text("H = 2  # WIP\n"),
        ),
        (
            "測試檔有未 commit 改動",
            ["--expect", "red"],
            MUL_FILES,
            2,
            [],
            [],
            None,
            pt,
            lambda r: (r / "tasks/calc/tests/test_calc.py").write_text(
                MUL_FILES["tasks/calc/tests/test_calc.py"] + "# WIP\n"
            ),
        ),
        (
            "stack 內有 untracked 檔",
            ["--expect", "red"],
            MUL_FILES,
            2,
            [],
            [],
            None,
            pt,
            lambda r: (r / "tasks/calc/scratch.py").write_text("x = 1\n"),
        ),
        # R1 I5：pytest 的 rc 不是 1／2（例如 5 = 沒收集到測試）→ 2
        ("pytest rc=5 → 2", ["--expect", "red"], BE_FAKE, 2, [], ["PASS"], None, fake("rc5"), None),
        (
            "測試程序被 SIGKILL → 2",
            ["--expect", "red"],
            BE_FAKE,
            2,
            [],
            ["PASS"],
            None,
            fake("kill"),
            None,
        ),
        # R1 C2：找不到測試工具、逾時 → 2（不是 1）
        (
            "測試工具不存在 → 2",
            ["--expect", "red"],
            MUL_FILES,
            2,
            ["找不到測試工具"],
            [],
            None,
            [replace(prod, cmd=["definitely-not-a-real-binary-xyz"], setup=[])],
            None,
        ),
        (
            "測試逾時 → 2",
            ["--expect", "red", "--timeout", "2"],
            BE_FAKE,
            2,
            ["超過 2 秒"],
            [],
            None,
            fake("sleep"),
            None,
        ),
        # R1 C5：測試工具在自己的 cwd 寫檔 → 使用者的工作樹不受影響
        (
            "測試工具寫檔不落到使用者工作樹",
            ["--expect", "red"],
            BE_FAKE,
            0,
            [],
            [],
            None,
            fake("write"),
            None,
        ),
        # 未預期的例外必須回 2，不是 Python 預設的 1（1 是「違反 red-first」）
        (
            "未預期的例外 → 2",
            ["--expect", "red"],
            MUL_FILES,
            2,
            ["未預期的錯誤"],
            [],
            None,
            [replace(prod, prod=_Boom(), cmd=py, setup=[])],
            None,
        ),
        # 不在 tasks/ 的產品碼：scripts/ 的 .py 改行為 + 斷言新行為 → 斷言失敗的紅燈，不是假 SKIP
        (
            "fix 改 scripts/*.py + 會紅的測試 → 紅燈",
            ["--expect", "red"],
            {
                "scripts/gate.py": "def limit():\n    return 2\n",
                "scripts/tests/test_gate.py": GATE_IMPORT + "from gate import limit\n\n"
                "def test_limit():\n    assert limit() == 2\n",
            },
            0,
            ["測試失敗", "red-first: PASS"],
            ["[WEAK-RED]", "[SKIP] 沒有", "不支援"],
            None,
            pt,
            None,
        ),
        # .sh 是產品碼（人裁決）：換回 base 的 .sh 後，以 subprocess 執行它的測試必須轉紅
        (
            "fix 改 scripts/*.sh + 以 subprocess 測它的測試 → 紅燈",
            ["--expect", "red"],
            {
                "scripts/greet.sh": "#!/usr/bin/env bash\necho 2\n",
                "scripts/tests/test_greet.py": SH_TEST,
            },
            0,
            ["測試失敗", "red-first: PASS"],
            ["[WEAK-RED]", "[SKIP] 沒有", "不支援"],
            None,
            pt,
            None,
        ),
        (
            "refactor 改 .sh 且測試維持綠",
            ["--expect", "green"],
            {
                "scripts/greet.sh": "#!/usr/bin/env bash\nprintf '1\\n'\n",
                "scripts/tests/test_greet.py": SH_TEST.replace("'2\\n'", "'1\\n'"),
            },
            0,
            ["維持綠", "scripts/greet.sh", "red-first: PASS"],
            [],
            None,
            pt,
            None,
        ),
        # 測試直接執行 .sh（不經 bash）：還原成 base 時沒保留 100755 的話，base 上是 PermissionError，
        # refactor 被誤判成 FAIL、feat 被誤判成紅燈
        (
            "refactor 改可執行 .sh、測試直接執行它 → 維持綠",
            ["--expect", "green"],
            {
                "scripts/greet.sh": "#!/usr/bin/env bash\nprintf '1\\n'\n",
                "scripts/tests/test_greet.py": SH_TEST.replace(
                    "['bash', str(SH)]", "[str(SH)]"
                ).replace("'2\\n'", "'1\\n'"),
            },
            0,
            ["維持綠", "red-first: PASS"],
            ["red-first: FAIL"],
            None,
            pt,
            None,
        ),
        # refactor 改到的每一個檔都要列在 WARN 裡（yibi-mvp issue #2094）
        (
            "refactor 改兩個檔沒動測試 → SKIP 且 WARN 列全部",
            ["--expect", "green"],
            {**PROD_ONLY, **GATE_REFACTOR},
            0,
            [
                "[SKIP] pytest: refactor 沒動測試",
                "tasks/calc/calc.py",
                "scripts/gate.py",
                "red-first: PASS",
            ],
            ["UNCHECKED"],
            None,
            pt,
            None,
        ),
        # 只改不支援位置的 .py／.sh → [WARN]，不可和「沒有產品碼」一樣是 [SKIP]（yibi-mvp issue #2091）
        (
            "只改 plugins/*/hooks/x.sh → WARN 沒有檢查任何東西",
            ["--expect", "red"],
            {"plugins/harness/hooks/x.sh": "echo hi\n"},
            0,
            [
                "沒有檢查任何東西",
                "plugins/harness/hooks/x.sh",
                "（1 個檔）",
                "red-first: UNCHECKED",
            ],
            ["[SKIP] 沒有", "red-first: PASS"],
            None,
            pt,
            None,
        ),
        (
            "兩個不支援位置的檔 → 總結 WARN 列出檔數",
            ["--expect", "red"],
            {
                "plugins/harness/hooks/x.sh": "echo hi\n",
                "plugins/harness/skills/protect-push/p.py": "X = 1\n",
            },
            0,
            ["（2 個檔）", "red-first: UNCHECKED"],
            ["[SKIP] 沒有"],
            None,
            pt,
            None,
        ),
        # 混合 PR：有檢查得到的產品碼時沒有總結 WARN，逐檔 WARN 是唯一指出不支援位置的輸出
        (
            "混合 PR：逐檔 WARN 仍要印",
            ["--expect", "red"],
            {**FIX_FILES, "plugins/harness/hooks/x.sh": "echo hi\n"},
            0,
            [
                "[WARN] 檢查器不支援的目錄，未檢查：plugins/harness/hooks/x.sh",
                "測試失敗",
                "red-first: PASS",
            ],
            ["沒有檢查任何東西", "UNCHECKED"],
            None,
            pt,
            None,
        ),
        (
            "真的沒有產品碼 → SKIP，不是 WARN",
            ["--expect", "red"],
            # tests/ 下的 .py 與 .sh 都是測試本身；Markdown、JSON、SKILL.md 不是產品碼
            {
                "docs/x.md": "hi\n",
                "scripts/tests/test_x.py": "# t\n",
                "scripts/tests/test-x.sh": "# t\n",
                "plugins/sdd/skills/a/SKILL.md": "s\n",
                "plugins/harness/hooks/hooks.json": "{}\n",
            },
            0,
            ["[SKIP] 沒有", "plugins/**/scripts/"],
            ["[WARN]", "UNCHECKED"],
            None,
            pt,
            None,
        ),
        # 不注入 stacks、走生產的 default_stacks()：沒有測試可跑時不需要 uv 與 npm，直接判定
        (
            "生產 stacks：feat 只改產品碼沒測試 → 1",
            ["--expect", "red"],
            PROD_ONLY,
            1,
            ["pytest: 改了"],
            [],
            None,
            None,
            None,
        ),
        (
            "生產 stacks：feat 只改 .claude/hooks 的 .sh 沒測試 → 1",
            ["--expect", "red"],
            {".claude/hooks/h.sh": "echo h\n"},
            1,
            ["pytest: 改了 1 個"],
            ["[SKIP] 沒有", "不支援"],
            None,
            None,
            None,
        ),
        # testpaths 沒列的 tests/ 不收集也不執行：同目錄的產品碼改動等於沒有改測試
        (
            "生產 stacks：feat 的測試在 testpaths 外 → 1，不執行它",
            ["--expect", "red"],
            {
                "plugins/growth/skills/pr-retro-hard/scripts/r.py": "R = 2\n",
                "plugins/growth/skills/pr-retro-hard/scripts/tests/test_r.py": "def test_r():\n    assert True\n",
            },
            1,
            ["沒有新增或修改任何測試檔"],
            ["HEAD 上"],
            None,
            None,
            None,
        ),
        (
            "生產 stacks：refactor 沒動測試 → SKIP 加 WARN，結論 PASS",
            ["--expect", "green"],
            GATE_REFACTOR,
            0,
            [
                "[SKIP] pytest: refactor 沒動測試，沒有測試可跑",
                "沒有 Diff Coverage",
                "scripts/gate.py",
                "red-first: PASS",
            ],
            ["UNCHECKED"],
            None,
            None,
            None,
        ),
        (
            "安裝依賴失敗 → 2，不跑測試",
            ["--expect", "red"],
            BE_FAKE,
            2,
            ["安裝依賴失敗"],
            ["PASS", "HEAD 上"],
            None,
            fake("red", setup="setup-fail"),
            None,
        ),
    ]
    failures = 0
    for label, argv, files, want, must, must_not, body, stacks, pre in cases:
        with tempfile.TemporaryDirectory() as t:
            repo = mkrepo(Path(t))
            commit(repo, files)
            if pre is not None:
                pre(repo)
            before = snapshot(repo)
            status_before = git(repo, "status", "--porcelain")
            extra = ["--repo", str(repo), "--base", "main", "--log-dir", t]
            if body is not None:
                (Path(t) / "body.md").write_text(body)
                extra += ["--pr-body-file", str(Path(t) / "body.md")]
            got, out = _run_main(argv + extra, stacks)
            # AC-4：使用者的工作樹逐位元組不變、git status 不變、沒有殘留的暫存 worktree
            untouched = (
                snapshot(repo) == before and git(repo, "status", "--porcelain") == status_before
            )
            no_leftover = len(git(repo, "worktree", "list", "--porcelain").split("worktree ")) == 2
            marks = all(m in out for m in must) and not any(m in out for m in must_not)
            ok = got == want and untouched and no_leftover and marks
            failures += not ok
            print(out)
            print(
                f"{'[OK]  ' if ok else '[FAIL]'} self-test: {label}: rc={got} want={want} "
                f"untouched={untouched} no_leftover={no_leftover} markers={marks}\n"
            )

    failures += _selftest_entry(mkrepo, commit, MUL_FILES, pt)
    failures += _selftest_default_stacks(mkrepo, commit)
    failures += _selftest_r2_edges(mkrepo, commit, pt, BE_FAKE, fake)
    failures += _selftest_sigterm(mkrepo, commit, BE_FAKE, fake_dir)
    failures += _selftest_setup(mkrepo, commit, BE_FAKE, fake, fake_dir)
    print(f"\nself-test: {'PASS' if failures == 0 else f'FAIL ({failures})'}")
    return 0 if failures == 0 else 1


def _run_main(argv: list[str], stacks: list[Stack] | None) -> tuple[int, str]:
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = main(argv, stacks)
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 2
    return rc, buf.getvalue()


def _selftest_entry(mkrepo, commit, mul_files, pt) -> int:
    """入口層：--repo 指向子目錄、--pr-body-file 缺檔。"""
    failures = 0
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, mul_files)
        got, out = _run_main(
            ["--expect", "red", "--repo", str(repo / "tasks"), "--base", "main", "--log-dir", t], pt
        )
        ok = got == 0 and "PASS" in out
        failures += not ok
        print(
            f"{'[OK]  ' if ok else '[FAIL]'} self-test: --repo 指向子目錄仍解析到 repo 根: rc={got}"
        )
        got, _ = _run_main(
            [
                "--expect",
                "red",
                "--repo",
                str(repo),
                "--base",
                "main",
                "--log-dir",
                t,
                "--pr-body-file",
                str(Path(t) / "missing.md"),
            ],
            pt,
        )
        ok = got == 2
        failures += not ok
        print(f"{'[OK]  ' if ok else '[FAIL]'} self-test: --pr-body-file 缺檔 → 2: rc={got}")
    return failures


def _selftest_default_stacks(mkrepo, commit) -> int:
    """R1 I1：生產用的 default_stacks() 本身的分類。上面的案例都注入自己的 stacks。"""
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(
            repo,
            {
                # 產品碼：五個支援根目錄底下、不在任何 tests/ 目錄內的 .py 與 .sh
                "tasks/mod/service.py": "A = 1\n",
                "tasks/mod/run.sh": "echo a\n",
                # 檔名像測試但不是 test_*.py／*_test.py：是產品碼（yibi-stack 真實存在的兩個檔名）
                "tasks/harness_eval/scanners/testing.py": "T = 1\n",
                "tasks/nightly_agent/tester.py": "T = 1\n",
                "scripts/s.py": "S = 1\n",
                "scripts/lessons/l.sh": "echo l\n",
                "commands/scripts/c.py": "C = 1\n",
                ".claude/hooks/h.py": "H = 1\n",
                ".claude/hooks/h.sh": "echo h\n",
                "plugins/sdd/scripts/p.py": "P = 1\n",
                "plugins/dev-cycle/skills/pr-cycle-deep/scripts/red-first.sh": "echo r\n",
                "plugins/harness/skills/protect-push/scripts/install-hook.sh": "echo i\n",
                # 測試：pyproject testpaths 底下的 test_*.py／*_test.py
                "tasks/mod/tests/test_service.py": "# t\n",
                "tasks/mod/tests/service_test.py": "# t\n",
                # tests/ 目錄外的 test_*.py：testpaths 的 tasks 會收集它，是測試不是產品碼
                "tasks/mod/test_inline.py": "# t\n",
                "scripts/tests/test_s.py": "# t\n",
                "commands/scripts/tests/test_c.py": "# t\n",
                ".claude/hooks/tests/test_h.py": "# t\n",
                "plugins/sdd/scripts/tests/test_p.py": "# t\n",
                "plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_red_first_sh.py": "# t\n",
                # tests/ 底下的非測試檔（conftest、fixture、.sh）：兩邊都不算
                "tasks/mod/tests/conftest.py": "# c\n",
                "scripts/tests/fixture_helper.py": "# f\n",
                "scripts/tests/test-x.sh": "# t\n",
                # testpaths 沒列的 tests/：pytest 不收集，既不是產品碼也不執行
                "plugins/growth/skills/pr-retro-hard/scripts/tests/test_retro.py": "# t\n",
                # 支援根目錄以外的 tests/ 也不是產品碼、不是不支援
                "plugins/harness/hooks/tests/test_hook.py": "# t\n",
                # 支援根目錄以外的 .py／.sh：不支援，逐檔 [WARN]
                "plugins/harness/hooks/bash-ap2-check.py": "X = 1\n",
                "plugins/sdd/hooks/check-spectra-cli.sh": "echo c\n",
                "plugins/harness/skills/protect-push/protect-push.sh": "echo p\n",
                "plugins/harness/skills/protect-push/parse_git_dir.py": "X = 1\n",
                # 不是產品碼：文件、設定、沒有副檔名的執行檔（已知限制）
                "docs/x.md": "hi\n",
                "plugins/sdd/skills/a/SKILL.md": "s\n",
                "plugins/harness/hooks/hooks.json": "{}\n",
                "plugins/harness/hooks/session-start": "#!/bin/sh\n",
            },
        )
        base = git(repo, "merge-base", "main", "HEAD").strip()
        plan = build_plan(repo, base, default_stacks())
    got = (
        {k: sorted(c.path for c in v) for k, v in plan.prod.items()},
        {k: sorted(v) for k, v in plan.tests.items()},
        sorted(plan.unsupported),
    )
    want = (
        {
            "pytest": [
                ".claude/hooks/h.py",
                ".claude/hooks/h.sh",
                "commands/scripts/c.py",
                "plugins/dev-cycle/skills/pr-cycle-deep/scripts/red-first.sh",
                "plugins/harness/skills/protect-push/scripts/install-hook.sh",
                "plugins/sdd/scripts/p.py",
                "scripts/lessons/l.sh",
                "scripts/s.py",
                "tasks/harness_eval/scanners/testing.py",
                "tasks/mod/run.sh",
                "tasks/mod/service.py",
                "tasks/nightly_agent/tester.py",
            ]
        },
        {
            "pytest": [
                ".claude/hooks/tests/test_h.py",
                "commands/scripts/tests/test_c.py",
                "plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_red_first_sh.py",
                "plugins/sdd/scripts/tests/test_p.py",
                "scripts/tests/test_s.py",
                "tasks/mod/test_inline.py",
                "tasks/mod/tests/service_test.py",
                "tasks/mod/tests/test_service.py",
            ]
        },
        [
            "plugins/harness/hooks/bash-ap2-check.py",
            "plugins/harness/skills/protect-push/parse_git_dir.py",
            "plugins/harness/skills/protect-push/protect-push.sh",
            "plugins/sdd/hooks/check-spectra-cli.sh",
        ],
    )
    ok = got == want
    print(f"{'[OK]  ' if ok else '[FAIL]'} self-test: default_stacks 分類 got={got}")
    return 0 if ok else 1


def _selftest_setup(mkrepo, commit, be_fake, fake, fake_dir) -> int:
    """stack 的 setup（生產是 `npm ci --prefix plugins/sdd`）必須在 HEAD 測試之前、在暫存 worktree 裡執行。

    只看輸出字樣的話，把 setup 移到 HEAD 測試之後、或根本不執行而只印訊息，都會存活；所以另外確認
    假的 setup 指令真的執行過（RF_SETUP marker）、它的 cwd 不在使用者 repo 內、使用者 repo 沒有被寫出
    .rf-setup，且「已安裝依賴」出現在「HEAD 上」之前。假的測試執行器（need_setup=1）在自己的 cwd 找不到
    .rf-setup 時會失敗，所以 setup 跑錯位置時 HEAD 對照本身也會轉紅。

    同一次執行也確認測試檔引數：stack root 是 repo 根目錄，HEAD log 記下的引數必須是完整的 repo 相對路徑。
    """
    marker = fake_dir / "setup.marker"
    marker.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, be_fake)
        got, out = _run_main(
            ["--expect", "red", "--repo", str(repo), "--base", "main", "--log-dir", t],
            fake("red", setup="setup-ok"),
        )
        leaked = (repo / ".rf-setup").exists()
        ran = marker.is_file()
        in_tree = ran and not Path(marker.read_text()).resolve().is_relative_to(repo.resolve())
        head_log = Path(t) / "red-first-pytest-head.log"
        args_ok = head_log.is_file() and f"args={FAKE_ARGS}\n" in head_log.read_text()
    ordered = (
        "已安裝依賴" in out and "HEAD 上" in out and out.index("已安裝依賴") < out.index("HEAD 上")
    )
    ok = got == 0 and ran and in_tree and not leaked and ordered and args_ok
    print(
        f"{'[OK]  ' if ok else '[FAIL]'} self-test: 先在暫存 worktree 執行 setup 再跑 HEAD 測試，"
        f"且測試檔引數是完整的 repo 相對路徑: rc={got} setup_ran={ran} in_tree={in_tree} "
        f"leaked_to_repo={leaked} ordered={ordered} args_ok={args_ok}"
    )
    return 0 if ok else 1


def _wait_dead(pid: int, tries: int = 50) -> bool:
    """等 pid 結束（最多約 tries × 0.1 秒）；還活著就殺掉並回 False。"""
    for _ in range(tries):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        subprocess.run([sys.executable, "-c", "import time; time.sleep(0.1)"])
    os.kill(pid, signal.SIGKILL)
    return False


def _selftest_r2_edges(mkrepo, commit, pt, be_fake, fake) -> int:
    """yibi-mvp PR #2017 R2 的邊界：symlink 還原、寫出暫存 worktree 的防線、__enter__ 中斷、清理失敗、孤兒程序。"""
    failures = 0

    def report(ok: bool, label: str, detail: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"{'[OK]  ' if ok else '[FAIL]'} self-test: {label}: {detail}")

    def worktrees(repo: Path) -> int:
        return len(git(repo, "worktree", "list", "--porcelain").split("worktree ")) - 1

    # 1. base 是 symlink、HEAD 改成一般檔：還原時必須建回 symlink，不是把 target 字串寫成檔案內容
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        git(repo, "checkout", "-q", "main")
        commit(repo, {"tasks/calc/alias.py": _Link("calc.py", absolute=False)})
        git(repo, "checkout", "-q", "feat")
        git(repo, "merge", "-q", "--ff-only", "main")
        commit(
            repo,
            {
                "tasks/calc/alias.py": "from calc import add\n",
                "tasks/calc/tests/test_calc.py": "import sys, pathlib\n"
                "sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))\n"
                "import alias\n\ndef test_alias():\n    assert alias.add(1, 2) == 3\n",
            },
        )
        got, out = _run_main(
            ["--expect", "green", "--repo", str(repo), "--base", "main", "--log-dir", t], pt
        )
        print(out)
        report(got == 0 and "維持綠" in out, "base 的 symlink 還原成 symlink", f"rc={got}")

    # 2. 父目錄是指向外面的 symlink → fatal，外面的檔案不動（還原前後都守）
    with tempfile.TemporaryDirectory() as t:
        tree, outside = Path(t) / "tree", Path(t) / "outside"
        tree.mkdir()
        outside.mkdir()
        (outside / "x.py").write_text("USER\n")
        os.symlink(outside, tree / "link")
        try:
            revert_to_base(tree, "HEAD", [Change("A", "link/x.py")])
            got = 0
        except SystemExit as e:
            got = e.code
        report(
            got == 2 and (outside / "x.py").read_text() == "USER\n",
            "父目錄 symlink 指向外面 → 2",
            f"rc={got}",
        )

    # 3. __enter__ 內被中斷（worktree add 已成功且被 lock，模擬 SIGTERM 落在 add 期間）→ 不殘留
    #    另一個形狀：.env 複製丟 OSError → exit 2，同樣不殘留。yibi-stack 的 ENV_FILES 是空的，
    #    copyfile 根本不會被呼叫，所以這兩個案例暫時注入一個 `.env`（同 3b 的做法），否則注入點不會觸發
    for label, exc, want in (
        ("__enter__ 中斷且 worktree 被 lock", KeyboardInterrupt, "interrupt"),
        ("__enter__ 複製 .env 失敗", OSError, 2),
    ):
        with tempfile.TemporaryDirectory() as t:
            repo = mkrepo(Path(t))
            commit(repo, {**be_fake, ".gitignore": ".env\n"})
            (repo / ".env").write_text("SECRET=1\n")

            def broken_copy(_src, dst, _exc=exc, _repo=repo):
                git(_repo, "worktree", "lock", str(Path(dst).parent))
                raise _exc("injected")

            real_copy, shutil.copyfile = shutil.copyfile, broken_copy
            real_env_files, globals()["ENV_FILES"] = ENV_FILES, (".env",)
            try:
                got, _ = _run_main(
                    ["--expect", "red", "--repo", str(repo), "--base", "main", "--log-dir", t],
                    fake("red"),
                )
            except KeyboardInterrupt:
                got = "interrupt"
            finally:
                shutil.copyfile = real_copy
                globals()["ENV_FILES"] = real_env_files
            report(
                got == want and worktrees(repo) == 1, label, f"rc={got} worktrees={worktrees(repo)}"
            )

    # 3b. ENV_FILES 列了 HEAD tree 沒有的目錄（例如已退場的子專案）、checkout 卻留有它的 gitignored .env（HEAD tree 沒有該目錄）→ 略過，不崩潰
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, {**be_fake, ".gitignore": "retired/.env\n"})
        (repo / "retired").mkdir()
        (repo / "retired/.env").write_text("STALE=1\n")
        real_env_files, globals()["ENV_FILES"] = ENV_FILES, (*ENV_FILES, "retired/.env")
        try:
            got, out = _run_main(
                ["--expect", "red", "--repo", str(repo), "--base", "main", "--log-dir", t],
                fake("red"),
            )
        finally:
            globals()["ENV_FILES"] = real_env_files
        report(
            got == 0 and "未預期的錯誤" not in out,
            "HEAD tree 沒有 retired/ 但 checkout 有 retired/.env",
            f"rc={got}",
        )

    # 4. 清理失敗不可靜默：worktree remove 與 rmtree 都失效 → exit 2（不是 PASS）
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, be_fake)
        real_git, real_rmtree = globals()["git"], shutil.rmtree

        def no_remove(r, *args, **kw):
            return "" if args[:2] == ("worktree", "remove") else real_git(r, *args, **kw)

        globals()["git"], shutil.rmtree = no_remove, lambda *a, **k: None
        try:
            got, out = _run_main(
                ["--expect", "red", "--repo", str(repo), "--base", "main", "--log-dir", t],
                fake("red"),
            )
        finally:
            globals()["git"], shutil.rmtree = real_git, real_rmtree
        report(got == 2 and "沒有刪乾淨" in out, "清理失敗 → 2", f"rc={got}")
        for line in git(repo, "worktree", "list", "--porcelain").splitlines():
            if (
                line.startswith("worktree ")
                and Path(line[9:]) != repo.resolve()
                and Path(line[9:]) != repo
            ):
                git(repo, "worktree", "remove", "--force", "--force", line[9:], check=False)
                shutil.rmtree(Path(line[9:]).parent, ignore_errors=True)

    # 5. 逾時時整個 process group 都要死：測試程序 spawn 的孫程序不得變成孤兒
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, be_fake)
        pidfile = Path(t) / "kid.pid"
        os.environ["RF_PIDFILE"] = str(pidfile)
        try:
            got, _ = _run_main(
                [
                    "--expect",
                    "red",
                    "--timeout",
                    "3",
                    "--repo",
                    str(repo),
                    "--base",
                    "main",
                    "--log-dir",
                    t,
                ],
                fake("orphan"),
            )
        finally:
            del os.environ["RF_PIDFILE"]
        alive = pidfile.is_file() and not _wait_dead(int(pidfile.read_text()))
        report(
            got == 2 and pidfile.is_file() and not alive,
            "逾時殺掉整個 process group",
            f"rc={got} pidfile={pidfile.is_file()} orphan_alive={alive}",
        )
    return failures


def _selftest_sigterm(mkrepo, commit, be_fake, fake_dir) -> int:
    """R1 C6：測試執行中收到 SIGTERM → 刪除暫存 worktree，使用者的工作樹不受影響。"""
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('rfc', {str(Path(__file__).resolve())!r})\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['rfc'] = m; spec.loader.exec_module(m)\n"
        "import dataclasses\n"
        "st = [dataclasses.replace(m.default_stacks()[0], setup=[], "
        f"cmd=[sys.executable, {str(fake_dir / 'fake.py')!r}, 'slow', {FAKE_ARGS!r}, '0'])]\n"
        "sys.exit(m.main(sys.argv[1:], st))\n"
    )
    with tempfile.TemporaryDirectory() as t:
        repo = mkrepo(Path(t))
        commit(repo, be_fake)
        child = Path(t) / "child.py"
        child.write_text(script)
        marker = Path(t) / "started"
        p = subprocess.Popen(
            [
                sys.executable,
                str(child),
                "--expect",
                "red",
                "--repo",
                str(repo),
                "--base",
                "main",
                "--log-dir",
                t,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=dict(os.environ, RF_STARTED=str(marker)),
        )
        started = False
        # 等假的測試執行器寫出 marker（代表測試真的在跑）才送 SIGTERM。只等 worktree 登記出現的話，
        # 機器忙時訊號會落在 __enter__ 內，測到的是另一條路徑（R2 test-analyzer：平行時 flaky）。
        # __enter__ 內被中斷的路徑由 _selftest_r2_edges 另外守
        for _ in range(600):
            if marker.is_file():
                started = True
                break
            subprocess.run([sys.executable, "-c", "import time; time.sleep(0.1)"])
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=60)
        clean = git(repo, "status", "--porcelain") == ""
        no_leftover = len(git(repo, "worktree", "list", "--porcelain").split("worktree ")) == 2
        # 測試程序在另一個 process group，SIGTERM 不會直接送到它；必須由本程式殺掉
        runner_dead = started and _wait_dead(int(marker.read_text()))
    ok = started and clean and no_leftover and runner_dead and p.returncode != 0
    print(
        f"{'[OK]  ' if ok else '[FAIL]'} self-test: SIGTERM 中斷後清掉暫存 worktree: started={started} "
        f"clean={clean} no_leftover={no_leftover} runner_dead={runner_dead} rc={p.returncode}"
    )
    return 0 if ok else 1


def main(argv: list[str] | None = None, stacks: list[Stack] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="origin/main", help="比較基準（取與 HEAD 的 merge-base）")
    ap.add_argument("--expect", choices=["red", "green", "skip", "auto"], default="auto")
    ap.add_argument("--title", help="PR 標題；--expect auto 時用 conventional type 決定期望")
    ap.add_argument("--log-dir", help="測試 log 輸出目錄（預設 $CLAUDE_JOB_DIR/tmp 或系統 temp）")
    ap.add_argument("--repo", default=".", help="要檢查的 checkout（預設目前目錄）")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="每一次測試執行的秒數上限")
    ap.add_argument(
        "--pr-body-file",
        help="PR 描述檔；含 `Red-first-exempt: <理由>` 行時略過檢查（豁免由人在 review 時確認）",
    )
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _selftest()
    expect = a.expect
    if expect == "auto":
        if not a.title:
            print(
                "[FAIL] --expect auto 需要 --title（PR 標題），或直接指定 --expect red|green|skip",
                file=sys.stderr,
            )
            return 2
        expect = expected_from_title(a.title)
        if expect is None:
            print(
                f"[FAIL] PR 標題不是 conventional commit 格式，無法判定期望：{a.title!r}",
                file=sys.stderr,
            )
            return 2
    if a.pr_body_file:
        body_path = Path(a.pr_body_file)
        if not body_path.is_file():
            print(f"[FAIL] --pr-body-file 不存在：{body_path}", file=sys.stderr)
            return 2
        reason = find_exemption(body_path.read_text(errors="replace"))
        if reason is not None and expect != "skip":
            # 豁免存在的理由：設定、接線、glue code 沒有獨立的正確答案可斷言，
            # 硬逼 red-first 只會產出 tautological 測試。所以豁免要大聲印出來給人審，不靜默放行
            print(f"[EXEMPT] red-first 豁免（expect={expect}）：{reason}")
            print("[EXEMPT] 須由人在 review 時確認理由成立；agent 不得自行認可")
            return 0
    job = os.environ.get("CLAUDE_JOB_DIR")
    logdir = Path(a.log_dir or (Path(job) / "tmp" if job else tempfile.gettempdir()))
    logdir.mkdir(parents=True, exist_ok=True)
    repo = Path(git(Path(a.repo).resolve(), "rev-parse", "--show-toplevel").strip())
    print(f"red-first: repo={repo}")
    try:
        return check(repo, a.base, expect, stacks or default_stacks(), logdir, a.timeout)
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception:
        # 未預期的例外若讓 Python 以預設的 exit 1 結束，會跟「違反 red-first」撞號（R1 C2）
        traceback.print_exc()
        print("[FAIL] red-first-check 發生未預期的錯誤，無法判定", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
