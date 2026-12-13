"""red-first-check.py 接進 pytest（因此也接進 `make ci` 與 CI 的 `uv run pytest`）的守門測試。

- 內建 `--self-test`：正負向對照都在那裡面（58 個案例），這裡只確認它整體通過。用 `sys.executable`
  執行，因為 self-test 要用同一個 python 跑 pytest；系統的 `python3` 不一定裝了 pytest。
- checker 寫死的對應與 repo 的實際設定一致：`TESTPATHS` 對 `pyproject.toml`、stack 的 `setup` 對
  Makefile 的 `sdd-parser-deps`。這兩處在 self-test 內都被替換掉（暫存 repo 沒有 pyproject 與
  plugins/sdd），所以 self-test 守不到，漂移時只有這裡會紅。
- 呼叫端 `red-first.sh` 以整行比對的三個標記，checker 必須逐字印出。
"""

import importlib.util
import re
import subprocess  # nosec B404
import sys
import tomllib
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKER = REPO_ROOT / "scripts" / "red-first-check.py"
WRAPPER = REPO_ROOT / "plugins/dev-cycle/skills/pr-cycle-deep/scripts/red-first.sh"


def _load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("red_first_check", CHECKER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    # @dataclass 解析型別時會查 sys.modules[cls.__module__]，沒登記就 AttributeError
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_rfc_st_001_self_test_passes() -> None:
    """RFC-ST-001: `--self-test` 全部案例通過（exit 0 且最後印出 PASS）。"""
    r = subprocess.run(  # nosec B603
        [sys.executable, str(CHECKER), "--self-test"],
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    failed = [line for line in r.stdout.splitlines() if line.startswith("[FAIL] self-test")]
    assert r.returncode == 0, f"self-test 失敗：{failed}\n{r.stdout[-3000:]}{r.stderr[-1500:]}"
    assert r.stdout.rstrip().endswith("self-test: PASS")


def test_rfc_vl_001_testpaths_match_pyproject() -> None:
    """RFC-VL-001: checker 的 TESTPATHS 與 pyproject.toml 的 pytest testpaths 完全一致（不比順序）。"""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    want = pyproject["tool"]["pytest"]["ini_options"]["testpaths"]
    assert sorted(_load_checker().TESTPATHS) == sorted(want)


def test_rfc_vl_002_setup_matches_makefile_sdd_parser_deps() -> None:
    """RFC-VL-002: stack 的 setup 與 Makefile `sdd-parser-deps` 的 recipe 是同一個指令。"""
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    m = re.search(r"^sdd-parser-deps:.*\n\t(.+)$", makefile, re.M)
    assert m, "Makefile 找不到 sdd-parser-deps 的 recipe"
    assert _load_checker().default_stacks()[0].setup == m.group(1).split()


def test_rfc_vl_003_wrapper_markers_are_printed_verbatim() -> None:
    """RFC-VL-003: red-first.sh 判定用的標記，checker 原樣印出（改其中一邊時另一邊也要改）。"""
    wrapper = WRAPPER.read_text(encoding="utf-8")
    checker = CHECKER.read_text(encoding="utf-8")
    mod = _load_checker()
    for marker in ("red-first: FAIL", mod.UNCHECKED_MARKER, mod.UNCHECKED_SENTENCE):
        assert marker in wrapper, f"red-first.sh 不再比對 {marker!r}"
    assert 'print("red-first: FAIL")' in checker
    assert mod.UNCHECKED_MARKER == "red-first: UNCHECKED"
    assert mod.UNCHECKED_SENTENCE == "red-first 沒有檢查任何東西"
