"""以拋棄式 Git repo、外部 gh/checker 驗證 red-first 的判定與持久證據。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
RED_FIRST = SCRIPTS_DIR / "red-first.sh"

# 具名 exit code，與 script 檔頭的表格一一對應
EXIT_CONTINUE = 0
EXIT_VERDICT_FAIL = 1
EXIT_ERROR = 2
EXIT_TREE_NOT_RESTORED = 3

# 跑之前工作樹不乾淨時的錯誤訊息（RFS-ST-009／021 共用）
DIRTY_BEFORE_MSG = "跑 checker 前工作樹就不乾淨"

# 刻意含 `${N}`（本 repo PR #387 的真實標題形狀）與反引號：若被 shell 展開，
# checker 收到的標題會不同，argv 比對就會失敗
HOSTILE_TITLE = 'fix(x): 位置參數改 ${N} 並處理 `touch pwned` 與 "引號"'


@pytest.fixture(autouse=True)
def _isolate_claude_job_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """移除外部繼承的 CLAUDE_JOB_DIR，讓測試結果不受執行環境影響。

    red-first.sh 在 CLAUDE_JOB_DIR 有設定時會拒絕 job 目錄 tmp/ 以外的 --out-dir。
    在 Claude Code background session 裡跑 pytest（例如 make release 的 gates）時，
    這個變數會從 session 繼承下來，讓所有使用 pytest tmp_path 的測試以 exit 2 失敗。
    需要這個變數的測試會在自己的 env 明確設定，不受此 fixture 影響。
    """
    monkeypatch.delenv("CLAUDE_JOB_DIR", raising=False)


FAKE_GH = """#!/usr/bin/env bash
# 假的 gh：只支援 `gh pr view <n> --json <field> -q .<field>`
if [ -n "${FAKE_GH_FAIL:-}" ]; then echo "gh: simulated failure" >&2; exit 1; fi
case "$5" in
  title) printf '%s\\n' "${FAKE_GH_TITLE-}" ;;
  baseRefName) printf '%s\\n' "${FAKE_GH_BASE:-main}" ;;
  body) printf '%s\\n' "${FAKE_GH_BODY:-body}" ;;
  *) echo "unexpected field $5" >&2; exit 1 ;;
esac
"""

FAKE_CHECKER = '''"""假的 red-first-check.py（行為見 FAKE_CHECKER_MODE）。"""
import os
import pathlib
import subprocess
import sys
import signal

pathlib.Path(os.environ["FAKE_ARGV_OUT"]).write_text("\\n".join(sys.argv[1:]), encoding="utf-8")
repo = pathlib.Path(sys.argv[sys.argv.index("--repo") + 1])
mode = os.environ.get("FAKE_CHECKER_MODE", "pass")
if mode == "pass":
    print("red-first: PASS")
    sys.exit(0)
if mode == "pass-with-evidence":
    print("[WEAK-RED] tests/test_consumer.py: assertion-only evidence")
    print("[EXEMPT] docs/readme.md: documentation")
    print("checker stderr evidence", file=sys.stderr)
    print("red-first: PASS")
    sys.exit(0)
if mode == "interrupt":
    print("incomplete checker evidence", flush=True)
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(0)
if mode == "fail":
    print("red-first: FAIL")
    sys.exit(1)
if mode == "traceback":
    print("Traceback (most recent call last):\\nKeyError: x")
    sys.exit(1)
if mode == "exit2":
    print("[FAIL] 測試在 HEAD 就沒過")
    sys.exit(2)
if mode == "exit137":
    sys.exit(137)
if mode == "dirty":
    (repo / "leak.txt").write_text("reverted production code\\n", encoding="utf-8")
    print("red-first: PASS")
    sys.exit(0)
if mode == "side":
    (repo / "side.txt").write_text("tool side effect\\n", encoding="utf-8")
    print("[WARN] 執行期間出現新的工作樹改動：", file=sys.stderr)
    print("    ?? side.txt", file=sys.stderr)
    print("red-first: PASS")
    sys.exit(0)
if mode == "unchecked":
    # yibi-mvp 檢查器現在的輸出形狀：產品碼改動全在不支援的目錄，exit 0 且不印判定行
    print("[WARN] 檢查器不支援的目錄，未檢查：scripts/harness/gate.py")
    print("[WARN] 產品碼改動只在檢查器不支援的目錄（1 個檔），"
          "red-first 沒有檢查任何東西，不是通過；請另附證據（例如手動 mutation）")
    sys.exit(0)
if mode == "unchecked-marker":
    print("red-first: UNCHECKED")
    sys.exit(0)
if mode == "pass-and-unchecked":
    print("red-first: UNCHECKED")
    print("red-first: PASS")
    sys.exit(0)
if mode == "partial-unsupported":
    # 只有部分改動在不支援的目錄，其餘有跑測試：這是 PASS，不是 unchecked
    print("[WARN] 檢查器不支援的目錄，未檢查：scripts/harness/gate.py")
    print("red-first: PASS")
    sys.exit(0)
if mode == "fail-and-unchecked":
    # exit 1 帶 FAIL 判定時，即使同時印了 unchecked 標記，結論仍是 fail（AC-2）
    print("red-first: UNCHECKED")
    print("red-first: FAIL")
    sys.exit(1)
if mode == "sentence-and-pass":
    print("[WARN] red-first 沒有檢查任何東西，不是通過")
    print("red-first: PASS")
    sys.exit(0)
if mode == "inline-marker-and-pass":
    # 標記不是整行：不算 unchecked（AC-1）
    print("[INFO] red-first: UNCHECKED is not emitted")
    print("red-first: PASS")
    sys.exit(0)


def git(*args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


if mode == "submodule-edit":
    with (repo / "sub" / "s.txt").open("a", encoding="utf-8") as fh:
        fh.write("checker wrote inside the submodule\\n")
    print("red-first: PASS")
    sys.exit(0)
if mode == "stage-new":
    (repo / "staged.txt").write_text("checker staged this\\n", encoding="utf-8")
    git("add", "staged.txt")
    print("red-first: PASS")
    sys.exit(0)
if mode == "reset-soft":
    git("reset", "-q", "--soft", "HEAD~1")
    print("red-first: PASS")
    sys.exit(0)
if mode == "commit-empty":
    # HEAD 換了 commit，但工作樹與 index 都乾淨：只有 HEAD 比對抓得到
    git("commit", "-q", "--allow-empty", "-m", "checker commit")
    print("red-first: PASS")
    sys.exit(0)
if mode == "switch-branch":
    # 同一個 commit、換了分支：只有分支比對抓得到
    git("checkout", "-q", "-b", "other")
    print("red-first: PASS")
    sys.exit(0)
if mode == "fail-and-dirty":
    (repo / "leak.txt").write_text("reverted production code\\n", encoding="utf-8")
    print("red-first: FAIL")
    sys.exit(1)
if mode == "orphan":
    # 切到 orphan 分支：HEAD 變成 unborn，`git rev-parse --verify HEAD` 會失敗（#545 第 1 項）
    git("checkout", "-q", "--orphan", "tmp")
    print("red-first: PASS")
    sys.exit(0)
if mode == "create-report-dir":
    (repo / ".pr-review/red-first.md").mkdir(parents=True, exist_ok=True)
    print("red-first: PASS")
    sys.exit(0)
sys.exit(99)
'''


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, timeout=60
    )


def _add_submodule(tmp_path: Path, repo: Path) -> None:
    """在 repo 加一個 submodule `sub`，並在 .gitmodules 設 `ignore = dirty`。

    `ignore = dirty` 讓預設的 `git status` 看不到 submodule 內的改動；腳本必須用
    `--ignore-submodules=none` 才看得到。少了這個設定，拿掉該旗標的突變不會被任何測試抓到。
    """
    src = tmp_path / "subsrc"
    src.mkdir()
    _git(src, "init", "-q", "-b", "main")
    _git(src, "config", "user.email", "test@example.com")
    _git(src, "config", "user.name", "Test")
    (src / "s.txt").write_text("sub\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "commit", "-q", "-m", "sub")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(src), "sub")
    _git(repo, "config", "-f", ".gitmodules", "submodule.sub.ignore", "dirty")


def _setup(
    tmp_path: Path,
    *,
    checker_on_base: bool = True,
    with_checker: bool = True,
    with_submodule: bool = False,
) -> Path:
    """建 origin（bare）+ 工作 checkout；main 為 base，feature 分支多一筆 commit。"""
    origin = tmp_path / "origin.git"
    subprocess.run(  # nosec B603
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, timeout=60
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "f.txt").write_text("base\n", encoding="utf-8")
    if with_checker and checker_on_base:
        (repo / "scripts").mkdir()
        (repo / "scripts" / "red-first-check.py").write_text(FAKE_CHECKER, encoding="utf-8")
    if with_submodule:
        _add_submodule(tmp_path, repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "f.txt").write_text("feature\n", encoding="utf-8")
    if with_checker and not checker_on_base:
        (repo / "scripts").mkdir()
        (repo / "scripts" / "red-first-check.py").write_text(FAKE_CHECKER, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feature")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    return repo


def _run(
    tmp_path: Path, repo: Path, **env_overrides: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    out_dir = tmp_path / "out"
    argv_out = tmp_path / "argv.txt"
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_TITLE": "feat: add thing",
        "FAKE_ARGV_OUT": str(argv_out),
        **env_overrides,
    }
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    proc = subprocess.run(  # nosec B603
        [
            "bash",
            str(RED_FIRST),
            "--pr",
            "7",
            "--repo-root",
            str(repo),
            "--out-dir",
            str(out_dir),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env=env,
    )
    return proc, argv_out


class TestBehaviour:
    @pytest.mark.parametrize(
        "env",
        [
            {"FAKE_GH_TITLE": "feat: add thing"},
            {"FAKE_GH_TITLE": "fix(ledger): 帳戶只在唯一時對應"},
            {"FAKE_GH_TITLE": "refactor: tidy"},
            {"FAKE_GH_TITLE": "perf: faster"},
            {"FAKE_GH_TITLE": "docs(readme): typo"},
            {"FAKE_GH_TITLE": "chore: bump"},
            {"FAKE_GH_TITLE": "banana: 不存在的型別"},
            {"FAKE_GH_TITLE": "隨便寫的標題"},
            {"FAKE_GH_TITLE": ""},
            {"FAKE_GH_TITLE": HOSTILE_TITLE},
            # gh 壞掉也一樣：這條路徑不讀標題，標題無法讓 no-checker 消失
            {"FAKE_GH_FAIL": "1"},
        ],
    )
    def test_rfs_st_001_no_checker_is_unchecked_for_any_title(
        self, tmp_path: Path, env: dict[str, str]
    ) -> None:
        """沒有 checker 一律 unchecked（以前印 [SKIP] 被當成通過；任何標題都不能關掉它）。"""
        repo = _setup(tmp_path, with_checker=False)
        proc, _ = _run(tmp_path, repo, **env)
        assert proc.returncode == EXIT_CONTINUE, proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=unchecked"
        assert "[SKIP]" not in proc.stdout
        out = (tmp_path / "out" / "red-first.out").read_text(encoding="utf-8")
        lines = out.splitlines()
        assert lines[0].startswith("[WARN] red-first: no checker")
        assert "不是通過" in lines[0]
        # 與有 checker 時的機讀標記同形狀
        assert "red-first: UNCHECKED" in lines
        # 呼叫端讀的是 stdout（deep Step 1.7／Step 8、fast 3.0b 的 comment）：去掉最後一行
        # token 後必須與 red-first.out 逐行相同，[WARN] 行才會到人面前
        assert proc.stdout.splitlines()[:-1] == lines
        assert not (repo / "pwned").exists()

    def test_rfs_st_002_pass_passes_hostile_title_verbatim(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, argv_out = _run(tmp_path, repo, FAKE_GH_TITLE=HOSTILE_TITLE)
        assert proc.returncode == EXIT_CONTINUE, proc.stderr
        argv = argv_out.read_text(encoding="utf-8").split("\n")
        assert argv[argv.index("--title") + 1] == HOSTILE_TITLE
        assert not (tmp_path / "pwned").exists()
        assert not (repo / "pwned").exists()

    def test_rfs_st_003_base_is_fetch_head_sha(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, argv_out = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stderr
        argv = argv_out.read_text(encoding="utf-8").split("\n")
        origin_main = _git(repo, "rev-parse", "origin/main").stdout.strip()
        assert argv[argv.index("--base") + 1] == origin_main

    def test_rfs_st_004_verdict_fail_exits_1(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="fail")
        assert proc.returncode == EXIT_VERDICT_FAIL, proc.stderr
        assert "RED_FIRST_RESULT=fail" in proc.stdout

    def test_rfs_st_005_exit_1_without_verdict_is_error(self, tmp_path: Path) -> None:
        """traceback 也是 exit 1，但不是判定；必須變成 exit 2，不能叫作者去補測試。"""
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="traceback")
        assert proc.returncode == EXIT_ERROR, proc.stdout
        assert "沒有 'red-first: FAIL' 判定行" in proc.stderr

    @pytest.mark.parametrize("mode", ["exit2", "exit137"])
    def test_rfs_st_006_other_checker_exits_are_errors(self, tmp_path: Path, mode: str) -> None:
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE=mode)
        assert proc.returncode == EXIT_ERROR, proc.stdout

    def test_rfs_st_007_unexplained_dirt_after_run_exits_3(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="dirty")
        assert proc.returncode == EXIT_TREE_NOT_RESTORED, proc.stdout
        assert "leak.txt" in proc.stderr
        assert "RED_FIRST_RESULT=tree-not-restored" in proc.stdout

    def test_rfs_st_008_self_reported_side_effect_is_not_excused(self, tmp_path: Path) -> None:
        """checker 自己列出的副作用不再被豁免（#496 NIT）：工作樹前後不一致一律 exit 3。

        舊版會把 checker 以縮排列出的改動當成「工具副作用」放行；但 checker 在暫存
        worktree 執行、不寫使用者的工作區，那條分支只會讓「自稱是副作用」的改動溜過去。
        """
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="side")
        assert proc.returncode == EXIT_TREE_NOT_RESTORED, proc.stdout + proc.stderr
        assert "side.txt" in proc.stderr
        assert "RED_FIRST_RESULT=tree-not-restored" in proc.stdout

    def test_rfs_st_010_gh_failure_is_error(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, argv_out = _run(tmp_path, repo, FAKE_GH_FAIL="1")
        assert proc.returncode == EXIT_ERROR, proc.stdout
        assert not argv_out.exists()

    def test_rfs_st_011_empty_title_is_error(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        proc, argv_out = _run(tmp_path, repo, FAKE_GH_TITLE="")
        assert proc.returncode == EXIT_ERROR, proc.stdout
        assert "標題為空" in proc.stderr
        assert not argv_out.exists()

    def test_rfs_st_012_checker_modified_by_pr_is_flagged(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path, checker_on_base=False)
        proc, _ = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stderr
        assert "[WARN] red-first: checker modified by this PR" in proc.stdout

    def test_rfs_st_014_unexpected_git_failure_is_error_not_verdict(self, tmp_path: Path) -> None:
        """base 與 PR 沒有共同祖先時 merge-base 失敗；必須是 exit 2，不能以 1 被讀成判定失敗。"""
        repo = _setup(tmp_path)
        _git(repo, "checkout", "-q", "--orphan", "island")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "island")
        _git(repo, "push", "-q", "origin", "island")
        _git(repo, "checkout", "-q", "feature")
        proc, argv_out = _run(tmp_path, repo, FAKE_GH_BASE="island")
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "RED_FIRST_RESULT=error" in proc.stdout
        assert not argv_out.exists()

    @pytest.mark.parametrize(
        ("prepare_env", "dirty"),
        [({}, True), ({"FAKE_GH_FAIL": "1"}, False)],
        ids=["dirty-tree", "gh-failure"],
    )
    def test_rfs_st_027_stale_red_first_out_is_cleared(
        self, tmp_path: Path, prepare_env: dict[str, str], dirty: bool
    ) -> None:
        """上一輪留下的 red-first.out 不得活過這一輪：在跑 checker 前就以 exit 2 結束時也一樣。

        有 checker 時 red-first.out 要到所有 exit 2 檢查之後才寫；不先清空的話，同一個 out-dir
        裡上一輪的 `red-first: PASS` 會被當成這一輪（新 HEAD）的結果。
        """
        repo = _setup(tmp_path)
        if dirty:
            _untracked_file(repo)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        stale = out_dir / "red-first.out"
        stale.write_text("red-first: PASS\n", encoding="utf-8")
        proc, argv_out = _run(tmp_path, repo, **prepare_env)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert not argv_out.exists(), "前提：這一輪在跑 checker 前就結束"
        assert "red-first: PASS" not in stale.read_text(encoding="utf-8")

    def test_rfs_st_013_checker_on_base_is_not_flagged(self, tmp_path: Path) -> None:
        """RFS-ST-012 的對照：checker 不在 PR diff 裡時不得誤報。"""
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert "checker modified by this PR" not in proc.stdout


class TestUnchecked:
    """checker 沒有檢查任何東西時，結論不得是 pass（issue #521）。"""

    @pytest.mark.parametrize(
        "mode",
        ["unchecked", "unchecked-marker", "pass-and-unchecked", "sentence-and-pass"],
    )
    def test_rfs_st_015_unchecked_is_its_own_verdict(self, tmp_path: Path, mode: str) -> None:
        """四種形狀：yibi-mvp 現在印的句子、機讀標記，以及兩者各自與 PASS 同時出現。

        後兩種鎖住「unchecked 優先於 PASS」。
        """
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE=mode)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=unchecked"
        assert "RED_FIRST_RESULT=pass" not in proc.stdout
        assert "[WARN] red-first: checker 沒有檢查任何東西" in proc.stdout

    @pytest.mark.parametrize("mode", ["partial-unsupported", "inline-marker-and-pass"])
    def test_rfs_st_016_not_unchecked_is_still_pass(self, tmp_path: Path, mode: str) -> None:
        """RFS-ST-015 的對照：結論仍是 pass 的兩種形狀。

        只有部分改動在不支援的目錄（其餘有跑測試），或 `red-first: UNCHECKED` 不是整行。
        """
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE=mode)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=pass"

    def test_rfs_st_017_unchecked_marker_does_not_rescue_a_fail(self, tmp_path: Path) -> None:
        """unchecked 只在 checker exit 0 時判定（AC-2）。

        exit 1 帶 FAIL 判定時，即使輸出也有 unchecked 標記，結論仍是 fail。
        """
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="fail-and-unchecked")
        assert proc.returncode == EXIT_VERDICT_FAIL, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=fail"
        assert "RED_FIRST_RESULT=unchecked" not in proc.stdout


class TestTreeNotRestored:
    """從乾淨的狀態開始，跑完後工作樹不乾淨或 HEAD／分支變了，一律 exit 3（AC-4）。

    每個案例鎖住一個面向：submodule 內容、index、HEAD（含工作樹仍乾淨的情況）、分支，
    以及 checker 自己判定失敗時——工作樹沒還原優先於判定，不得以 exit 1 回報。
    """

    @pytest.mark.parametrize(
        ("mode", "with_submodule"),
        [
            ("submodule-edit", True),
            ("stage-new", False),
            ("reset-soft", False),
            ("commit-empty", False),
            ("switch-branch", False),
            ("fail-and-dirty", False),
            ("orphan", False),
        ],
        ids=[
            "submodule-edit",
            "index-change",
            "reset-soft",
            "head-moved-tree-clean",
            "branch-switched",
            "fail-and-dirty",
            "orphan",
        ],
    )
    def test_rfs_st_018_tree_or_head_changed_exits_3(
        self, tmp_path: Path, mode: str, with_submodule: bool
    ) -> None:
        repo = _setup(tmp_path, with_submodule=with_submodule)
        proc, argv_out = _run(tmp_path, repo, FAKE_CHECKER_MODE=mode)
        assert argv_out.exists(), "乾淨的起點應執行 checker"
        assert proc.returncode == EXIT_TREE_NOT_RESTORED, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=tree-not-restored"
        if mode == "orphan":
            # 切到 orphan 時工作樹不乾淨、分支也變了，三個條件同時觸發 exit 3；
            # 單獨鎖住 UNBORN 比對，拿掉它時這一行會轉紅
            assert "-> UNBORN）" in proc.stderr

    def test_rfs_st_024_detached_start_is_supported(self, tmp_path: Path) -> None:
        """從 detached HEAD 起跑是支援的形狀，結論照常是 pass（#545 第 6 項）。"""
        repo = _setup(tmp_path)
        _git(repo, "checkout", "-q", "--detach")
        proc, argv_out = _run(tmp_path, repo)
        assert argv_out.exists(), "detached HEAD 起點應執行 checker"
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=pass"

    def test_rfs_st_025_detached_start_then_branch_switch_exits_3(self, tmp_path: Path) -> None:
        """從 detached HEAD 起跑、checker 切到分支：commit 不變，只有分支比對抓得到。"""
        repo = _setup(tmp_path)
        _git(repo, "checkout", "-q", "--detach")
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="switch-branch")
        assert proc.returncode == EXIT_TREE_NOT_RESTORED, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=tree-not-restored"
        assert "所在分支變了（DETACHED -> refs/heads/other）" in proc.stderr

    def test_rfs_st_019_clean_submodule_is_pass(self, tmp_path: Path) -> None:
        """RFS-ST-018[submodule-edit] 的對照：有 submodule 但沒被改時，結論是 pass。"""
        repo = _setup(tmp_path, with_submodule=True)
        proc, _ = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=pass"


class TestHeadProbeError:
    """跑完後解析 HEAD 時 git 本身出錯，是工具錯誤（exit 2），不得當成 unborn（AC-2）。"""

    def test_rfs_st_026_head_probe_error_after_run_is_error(self, tmp_path: Path) -> None:
        """checker 已啟動後，HEAD 解析的 git 工具錯誤必須保留為 exit 2。"""
        repo = _setup(tmp_path)
        # 必須在改 PATH 之前取得真的 git，否則 shim 會找到自己
        real_git = shutil.which("git")
        assert real_git, "前提：PATH 上要有 git"
        checker_started = tmp_path / "argv.txt"
        shim = tmp_path / "bin" / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            "# checker 的 argv 檔是階段界線，不依賴 git 呼叫次數\n"
            'if [ "$1" = rev-parse ] && [ "$2" = -q ] '
            '&& [ "$3" = --verify ] && [ "$4" = HEAD ] '
            f'&& [ -f "{checker_started}" ]; then\n'
            '  echo "fatal: simulated rev-parse failure" >&2\n'
            "  exit 128\n"
            "fi\n"
            f'exec "{real_git}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        proc, argv_out = _run(tmp_path, repo)
        assert argv_out.exists(), "跑前的 HEAD 解析正常，應執行 checker"
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "git rev-parse HEAD 失敗（exit 128）" in proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=error"


def _commit_on_branch(repo: Path, branch: str, path: str, content: str) -> None:
    """從 feature 開 branch，寫一個檔並 commit，再切回 feature。"""
    _git(repo, "checkout", "-q", "-b", branch, "feature")
    (repo / path).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", branch)
    _git(repo, "checkout", "-q", "feature")


def _merge_no_commit(repo: Path) -> None:
    _commit_on_branch(repo, "side", "g.txt", "side\n")
    _git(repo, "merge", "-q", "--no-commit", "--no-ff", "side")


def _revert_no_commit(repo: Path) -> None:
    _git(repo, "revert", "--no-commit", "HEAD")


def _cherry_pick_resolved_not_committed(repo: Path) -> None:
    """衝突已 `git add` 解決但尚未 commit：只剩 CHERRY_PICK_HEAD，沒有 unmerged 項目。"""
    _commit_on_branch(repo, "side", "f.txt", "side version\n")
    (repo / "f.txt").write_text("feature version 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feature 2")
    subprocess.run(  # nosec B603
        ["git", "cherry-pick", "side"], cwd=repo, capture_output=True, check=False, timeout=60
    )
    (repo / "f.txt").write_text("resolved\n", encoding="utf-8")
    _git(repo, "add", "f.txt")


def _rebase_stopped_at_break(repo: Path) -> None:
    """互動式 rebase 停在 `break`：工作樹乾淨，只剩 rebase-merge 目錄。"""
    editor = repo.parent / "seq-editor.py"
    editor.write_text(
        "import sys, pathlib\n"
        "p = pathlib.Path(sys.argv[1])\n"
        "p.write_text('break\\n' + p.read_text(encoding='utf-8'), encoding='utf-8')\n",
        encoding="utf-8",
    )
    env = {**os.environ, "GIT_SEQUENCE_EDITOR": f"python3 {editor}"}
    subprocess.run(  # nosec B603
        ["git", "rebase", "-q", "-i", "main"],
        cwd=repo,
        capture_output=True,
        check=True,
        timeout=60,
        env=env,
    )


def _rebase_apply_conflict(repo: Path) -> None:
    """`rebase --apply` 衝突：留下 rebase-apply 目錄（另有 unmerged 項目）。"""
    _git(repo, "checkout", "-q", "main")
    (repo / "f.txt").write_text("main changed\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main 2")
    _git(repo, "checkout", "-q", "feature")
    subprocess.run(  # nosec B603
        ["git", "rebase", "--apply", "main"],
        cwd=repo,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert (repo / ".git" / "rebase-apply").is_dir(), "前提：rebase-apply 應處於衝突停止狀態"


def _cherry_pick_sequence_mid(repo: Path) -> None:
    """多 commit 的 cherry-pick 停在中途：A 衝突後以 `git commit` 解決（而非 --continue）。

    CHERRY_PICK_HEAD 已被移除、沒有 unmerged、工作樹乾淨，只剩 `.git/sequencer`；B 尚未套用，
    所以 HEAD 不是要檢查的樹（#545 第 2 項）。
    """
    _git(repo, "checkout", "-q", "-b", "side", "feature")
    (repo / "f.txt").write_text("side A\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "A")
    (repo / "g.txt").write_text("g\n", encoding="utf-8")
    _git(repo, "add", "g.txt")
    _git(repo, "commit", "-q", "-m", "B")
    _git(repo, "checkout", "-q", "feature")
    (repo / "f.txt").write_text("feature version 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feature 2")
    subprocess.run(  # nosec B603
        ["git", "cherry-pick", "feature..side"],
        cwd=repo,
        capture_output=True,
        check=False,
        timeout=60,
    )
    (repo / "f.txt").write_text("resolved\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "resolved A")
    assert (repo / ".git" / "sequencer").is_dir(), "前提：sequencer 應仍存在"
    assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists(), "前提：CHERRY_PICK_HEAD 已被移除"
    porcelain = _git(repo, "status", "--porcelain", "--untracked-files=all").stdout
    assert porcelain == "", f"前提：工作樹應乾淨：{porcelain!r}"
    assert not (repo / "g.txt").exists(), "前提：B 尚未套用"


def _stash_apply_conflict(repo: Path) -> None:
    """`stash apply` 衝突：留下 unmerged 項目，但沒有任何 *_HEAD 狀態檔。"""
    (repo / "f.txt").write_text("stashed\n", encoding="utf-8")
    _git(repo, "stash", "push", "-q", "-m", "rfs-test")
    (repo / "f.txt").write_text("committed differently\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "diverge")
    subprocess.run(  # nosec B603
        ["git", "stash", "apply"], cwd=repo, capture_output=True, check=False, timeout=60
    )


class TestOperationInProgress:
    """merge／rebase／cherry-pick／revert 進行中時，HEAD 不是要檢查的樹，不得執行 checker（AC-5）。

    進行中守衛排在乾淨檢查之前，所以每個案例都由它自己的條件回報，錯誤訊息指出具體的操作。
    拿掉某一個條件時：merge、revert、cherry-pick、rebase-apply、unmerged 五個案例同時讓工作樹
    不乾淨（或有未解衝突），仍會以 exit 2 擋下，只有訊息斷言（`expected_state in stderr`）轉紅；
    rebase 停在 `break`、以及 cherry-pick 序列中途（只剩 sequencer）時工作樹乾淨，拿掉對應條件
    會讓 checker 被執行而轉紅。
    """

    @pytest.mark.parametrize(
        ("prepare", "expected_state"),
        [
            (_merge_no_commit, "MERGE_HEAD"),
            (_revert_no_commit, "REVERT_HEAD"),
            (_cherry_pick_resolved_not_committed, "CHERRY_PICK_HEAD"),
            (_rebase_stopped_at_break, "rebase（rebase-merge）"),
            (_rebase_apply_conflict, "rebase（rebase-apply）"),
            (_stash_apply_conflict, "未解衝突"),
            # 完整標籤：拿掉 `sequencer)` 分支時訊息會退成 `rebase（sequencer）`，
            # 只比 `sequencer` 抓不到
            (_cherry_pick_sequence_mid, "cherry-pick／revert 序列（sequencer）"),
        ],
        ids=["merge", "revert", "cherry-pick", "rebase", "rebase-apply", "unmerged", "sequencer"],
    )
    def test_rfs_st_020_in_progress_operation_is_error(
        self, tmp_path: Path, prepare, expected_state: str
    ) -> None:
        repo = _setup(tmp_path)
        prepare(repo)
        proc, argv_out = _run(tmp_path, repo)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert expected_state in proc.stderr
        # 只有 sequencer 殘留時提示 --quit：照「中止」做 --abort 可能把 HEAD 倒回序列開始前
        quit_hint = "git cherry-pick --quit 或 git revert --quit"
        assert (quit_hint in proc.stderr) == ("sequencer" in expected_state)
        assert "RED_FIRST_RESULT=error" in proc.stdout
        assert not argv_out.exists(), "操作進行中時不得執行 checker"


def _cherry_pick_no_commit(repo: Path) -> None:
    """`cherry-pick --no-commit` 不留任何狀態檔，只留 staged 改動（AC-8 的起因）。"""
    _commit_on_branch(repo, "side", "g.txt", "side\n")
    _git(repo, "cherry-pick", "--no-commit", "side")


def _merge_squash(repo: Path) -> None:
    """`merge --squash` 同樣不留 MERGE_HEAD，只留 staged 改動。"""
    _commit_on_branch(repo, "side", "g.txt", "side\n")
    _git(repo, "merge", "-q", "--squash", "side")


def _staged_edit(repo: Path) -> None:
    """使用者自己 `git add` 的改動：與上面兩種在 git 裡無法分辨，一併拒絕。"""
    (repo / "f.txt").write_text("staged edit\n", encoding="utf-8")
    _git(repo, "add", "f.txt")


class TestStagedChanges:
    """不留狀態檔、只留 staged 改動的操作，由乾淨檢查以 exit 2 擋下（AC-8）。"""

    @pytest.mark.parametrize(
        "prepare",
        [_cherry_pick_no_commit, _merge_squash, _staged_edit],
        ids=["cherry-pick-no-commit", "merge-squash", "staged-edit"],
    )
    def test_rfs_st_021_staged_changes_are_error(self, tmp_path: Path, prepare) -> None:
        repo = _setup(tmp_path)
        prepare(repo)
        proc, argv_out = _run(tmp_path, repo)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert DIRTY_BEFORE_MSG in proc.stderr
        assert "RED_FIRST_RESULT=error" in proc.stdout
        assert not argv_out.exists(), "有 staged 改動時不得執行 checker"


def _untracked_file(repo: Path) -> None:
    (repo / "wip.txt").write_text("uncommitted\n", encoding="utf-8")


def _unstaged_edit(repo: Path) -> None:
    (repo / "f.txt").write_text("local edit\n", encoding="utf-8")


def _dirty_submodule(repo: Path) -> None:
    with (repo / "sub" / "s.txt").open("a", encoding="utf-8") as fh:
        fh.write("local edit inside the submodule\n")


class TestDirtyBeforeRun:
    """跑之前工作樹不乾淨就拒絕執行（AC-3）。

    checker 若就地把產品碼還原到 merge-base，會覆蓋使用者未 commit 的改動。
    """

    @pytest.mark.parametrize(
        ("prepare", "with_submodule"),
        [
            (_untracked_file, False),
            (_unstaged_edit, False),
            (_staged_edit, False),
            (_dirty_submodule, True),
        ],
        ids=["untracked", "unstaged", "staged", "submodule"],
    )
    def test_rfs_st_009_dirty_before_run_is_error(
        self, tmp_path: Path, prepare, with_submodule: bool
    ) -> None:
        repo = _setup(tmp_path, with_submodule=with_submodule)
        prepare(repo)
        proc, argv_out = _run(tmp_path, repo)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert DIRTY_BEFORE_MSG in proc.stderr
        assert "RED_FIRST_RESULT=error" in proc.stdout
        assert not argv_out.exists(), "工作樹不乾淨時不得執行 checker"


# 以環境變數注入 `status.showUntrackedFiles=no`：只作用於 red-first.sh 內的 git 呼叫，
# 不動 fixture 的 repo config。大型 repo 常為了效能這樣設；設了之後，不帶
# --untracked-files=all 的 `git status --porcelain` 完全不列 untracked 檔
HIDE_UNTRACKED = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "status.showUntrackedFiles",
    "GIT_CONFIG_VALUE_0": "no",
}


class TestUntrackedHiddenByConfig:
    """使用者設定不得讓乾淨檢查漏看 untracked 檔（Round 2 Critical）。

    與 submodule 的 `--ignore-submodules=none` 是同一類問題：git 設定會壓掉 status 的輸出。
    拿掉任一處的 `--untracked-files=all`，對應的案例就會轉紅。
    """

    def test_rfs_st_022_untracked_before_run_is_error_despite_config(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        _untracked_file(repo)
        proc, argv_out = _run(tmp_path, repo, **HIDE_UNTRACKED)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert DIRTY_BEFORE_MSG in proc.stderr
        assert "RED_FIRST_RESULT=error" in proc.stdout
        assert not argv_out.exists(), "有 untracked 檔時不得執行 checker"

    def test_rfs_st_023_untracked_left_by_checker_exits_3_despite_config(
        self, tmp_path: Path
    ) -> None:
        repo = _setup(tmp_path)
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="dirty", **HIDE_UNTRACKED)
        assert proc.returncode == EXIT_TREE_NOT_RESTORED, proc.stdout + proc.stderr
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=tree-not-restored"
        assert "leak.txt" in proc.stderr


def _durable_report(repo: Path, head: str, token: str) -> str:
    content = (repo / ".pr-review/red-first.md").read_text(encoding="utf-8")
    lines = content.splitlines()
    assert lines[:2] == [f"<!-- red-first:{head} -->", "PR: 7"]
    assert lines[-1] == f"RED_FIRST_RESULT={token}"
    return content


class TestDurableReport:
    def test_rfs_st_028_no_checker_persists_unchecked_without_dirtying_tree(
        self, tmp_path: Path
    ) -> None:
        repo = _setup(tmp_path, with_checker=False)
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        proc, _ = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        content = _durable_report(repo, head, "unchecked")
        raw = tmp_path / "out/red-first.out"
        assert raw.read_text(encoding="utf-8") in content
        assert _git(repo, "status", "--porcelain", "--untracked-files=all").stdout == ""
        assert _git(repo, "check-ignore", ".pr-review/red-first.md").stdout.strip()
        shutil.rmtree(tmp_path / "out")
        assert _durable_report(repo, head, "unchecked") == content

    def test_rfs_st_029_pass_preserves_checker_and_wrapper_evidence(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path, checker_on_base=False)
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="pass-with-evidence")
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        content = _durable_report(repo, head, "pass")
        assert "[WARN] red-first: checker modified by this PR" in content
        assert "[WEAK-RED] tests/test_consumer.py: assertion-only evidence" in content
        assert "[EXEMPT] docs/readme.md: documentation" in content
        assert "checker stderr evidence" in content
        assert (tmp_path / "out/red-first.out").read_text(encoding="utf-8") in content
        body = tmp_path / "out/red-first-pr-body.md"
        assert body.read_text(encoding="utf-8").strip() == "body"
        assert _git(repo, "status", "--porcelain", "--untracked-files=all").stdout == ""
        shutil.rmtree(tmp_path / "out")
        assert _durable_report(repo, head, "pass") == content

    @pytest.mark.parametrize(
        ("mode", "exit_code", "token"),
        [
            ("fail", EXIT_VERDICT_FAIL, "fail"),
            ("traceback", EXIT_ERROR, "error"),
            ("exit2", EXIT_ERROR, "error"),
            ("dirty", EXIT_TREE_NOT_RESTORED, "tree-not-restored"),
            ("commit-empty", EXIT_TREE_NOT_RESTORED, "tree-not-restored"),
        ],
    )
    def test_rfs_st_030_failed_rerun_replaces_old_pass(
        self, tmp_path: Path, mode: str, exit_code: int, token: str
    ) -> None:
        repo = _setup(tmp_path)
        first, _ = _run(tmp_path, repo)
        assert first.returncode == EXIT_CONTINUE, first.stdout + first.stderr
        report = repo / ".pr-review/red-first.md"
        report.write_text(
            report.read_text(encoding="utf-8").replace(
                "RED_FIRST_RESULT=pass", "STALE-RED-FIRST-EVIDENCE\nRED_FIRST_RESULT=pass"
            ),
            encoding="utf-8",
        )
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE=mode)
        assert proc.returncode == exit_code, proc.stdout + proc.stderr
        content = _durable_report(repo, head, token)
        assert "STALE-RED-FIRST-EVIDENCE" not in content
        assert (tmp_path / "out/red-first.out").read_text(encoding="utf-8") in content
        for line in proc.stderr.splitlines():
            if line.startswith("[FAIL]"):
                assert line in content
        if mode == "dirty":
            assert "leak.txt" in content
        assert proc.stdout.splitlines()[-1] == f"RED_FIRST_RESULT={token}"

    @pytest.mark.parametrize("failure", ["github", "dirty-tree"])
    def test_rfs_st_031_pre_checker_error_replaces_old_report(
        self, tmp_path: Path, failure: str
    ) -> None:
        repo = _setup(tmp_path)
        first, argv = _run(tmp_path, repo)
        assert first.returncode == EXIT_CONTINUE, first.stdout + first.stderr
        argv.unlink()
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        before = _durable_report(repo, head, "pass")
        if failure == "dirty-tree":
            _untracked_file(repo)
        proc, argv = _run(tmp_path, repo, FAKE_GH_FAIL="1" if failure == "github" else "")
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert not argv.exists()
        content = _durable_report(repo, head, "error")
        assert content != before
        assert "red-first: PASS" not in content
        assert "[FAIL]" in content
        for line in proc.stderr.splitlines():
            if line.startswith("[FAIL]"):
                assert line in content
        if failure == "dirty-tree":
            assert "wip.txt" in content

    def test_rfs_st_032_interrupted_rerun_leaves_no_accepted_old_or_partial_report(
        self, tmp_path: Path
    ) -> None:
        repo = _setup(tmp_path)
        first, argv = _run(tmp_path, repo)
        assert first.returncode == EXIT_CONTINUE, first.stdout + first.stderr
        assert (repo / ".pr-review/red-first.md").is_file()
        argv.unlink()
        proc, argv = _run(tmp_path, repo, FAKE_CHECKER_MODE="interrupt")
        assert proc.returncode != EXIT_CONTINUE
        assert argv.exists(), "interruption must occur inside the checker"
        assert not (repo / ".pr-review/red-first.md").exists()

    def test_rfs_st_033_tracked_report_draft_is_not_overwritten(self, tmp_path: Path) -> None:
        repo = _setup(tmp_path)
        report = repo / ".pr-review/red-first.md"
        report.parent.mkdir()
        report.write_text("committed report\n", encoding="utf-8")
        _git(repo, "add", ".pr-review/red-first.md")
        _git(repo, "commit", "-qm", "tracked report")
        draft = b"uncommitted report draft\n"
        report.write_bytes(draft)
        proc, argv = _run(tmp_path, repo)
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "已被 Git 追蹤" in proc.stderr
        assert report.read_bytes() == draft
        assert not argv.exists()

    def test_rfs_st_034_checker_without_final_newline_still_publishes_complete_result(
        self, tmp_path: Path
    ) -> None:
        repo = _setup(tmp_path)
        checker = repo / "scripts/red-first-check.py"
        checker.write_text('import sys\nsys.stdout.write("red-first: PASS")\n', encoding="utf-8")
        _git(repo, "add", "scripts/red-first-check.py")
        _git(repo, "commit", "-qm", "checker without final newline")
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        proc, _ = _run(tmp_path, repo)
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        content = _durable_report(repo, head, "pass")
        assert content.endswith("red-first: PASS\nRED_FIRST_RESULT=pass\n")

    def test_rfs_st_035_unchecked_checker_warning_persists_in_durable_report(
        self, tmp_path: Path
    ) -> None:
        """checker 回報 unchecked 時，wrapper 的警告必須完整寫入持久報告。"""
        repo = _setup(tmp_path)
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        proc, _ = _run(tmp_path, repo, FAKE_CHECKER_MODE="unchecked")
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        content = _durable_report(repo, head, "unchecked")
        warning = (
            "[WARN] red-first: checker 沒有檢查任何東西（exit 0 不是通過）；"
            "手動 mutation 等證據只能補充，不會讓結果變成通過"
        )
        assert warning in content
        assert warning in proc.stdout

    def test_rfs_st_036_publication_to_directory_path_exits_2_with_error(
        self, tmp_path: Path
    ) -> None:
        """checker 建立 red-first.md 目錄時，發布失敗必須以 exit 2 和 error token 停止，
        且目錄不得被覆寫為檔案。
        """
        repo = _setup(tmp_path)
        proc, argv = _run(tmp_path, repo, FAKE_CHECKER_MODE="create-report-dir")
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert argv.exists()
        assert proc.stdout.rstrip().splitlines()[-1] == "RED_FIRST_RESULT=error"
        assert "red-first.md 目標路徑為目錄，無法發布報告" in proc.stderr
        report = repo / ".pr-review/red-first.md"
        assert report.is_dir()
        assert not (report / "red-first.md").exists()


class TestScratchDirectorySafety:
    def test_rfs_st_037_out_dir_at_claude_job_dir_root_is_rejected(self, tmp_path: Path) -> None:
        """CLAUDE_JOB_DIR 根目錄禁止作為 --out-dir，必須以 exit 2 拒絕且不得建立檔案。"""
        repo = _setup(tmp_path)
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
            "CLAUDE_JOB_DIR": str(job_dir),
        }
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
                "--out-dir",
                str(job_dir),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "--out-dir 必須在 CLAUDE_JOB_DIR/tmp 底下" in proc.stderr
        assert not (job_dir / "red-first.out").exists()
        assert not (repo / ".pr-review" / "red-first.md").exists()

    @pytest.mark.parametrize(
        "safe_sub",
        ["tmp", "tmp/scratch", "tmp/level1/level2/nested"],
        ids=["existing_tmp", "single_child", "nested_children"],
    )
    def test_rfs_st_038_out_dir_under_claude_job_dir_tmp_is_accepted(
        self, tmp_path: Path, safe_sub: str
    ) -> None:
        """CLAUDE_JOB_DIR/tmp 底下的目錄皆為安全 scratch（含既有 tmp/、單層與巢狀目錄）。"""
        repo = _setup(tmp_path)
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        safe_out = job_dir / safe_sub
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
            "CLAUDE_JOB_DIR": str(job_dir),
        }
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
                "--out-dir",
                str(safe_out),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert (safe_out / "red-first.out").exists()
        assert not (job_dir / "red-first.out").exists()

    def test_rfs_st_039_omitted_out_dir_uses_safe_scratch(self, tmp_path: Path) -> None:
        """省略 --out-dir 時自動在安全 scratch 目錄執行。"""
        repo = _setup(tmp_path)
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
            "CLAUDE_JOB_DIR": str(job_dir),
        }
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert (repo / ".pr-review" / "red-first.md").exists()
        assert not (job_dir / "red-first.out").exists()
        tmp_children = list((job_dir / "tmp").glob("red-first-*"))
        assert len(tmp_children) >= 1
        assert (tmp_children[0] / "red-first.out").exists()

    def test_rfs_st_043_out_dir_at_non_tmp_subdirectory_is_rejected(self, tmp_path: Path) -> None:
        """CLAUDE_JOB_DIR 底下非 tmp/ 子目錄禁止作為 --out-dir，不得建立該目錄。"""
        repo = _setup(tmp_path)
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        forbidden = job_dir / "forbidden"
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
            "CLAUDE_JOB_DIR": str(job_dir),
        }
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
                "--out-dir",
                str(forbidden),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "CLAUDE_JOB_DIR/tmp 底下" in proc.stderr
        assert not forbidden.exists()
        assert not (repo / ".pr-review" / "red-first.md").exists()

    def test_rfs_st_044_out_dir_outside_claude_job_dir_is_rejected(self, tmp_path: Path) -> None:
        """CLAUDE_JOB_DIR 設定時，指向外部的 --out-dir 必須被拒絕，且不得建立該目錄。"""
        repo = _setup(tmp_path)
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        outside = tmp_path / "outside"
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
            "CLAUDE_JOB_DIR": str(job_dir),
        }
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
                "--out-dir",
                str(outside),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_ERROR, proc.stdout + proc.stderr
        assert "CLAUDE_JOB_DIR/tmp 底下" in proc.stderr
        assert not outside.exists()
        assert not (repo / ".pr-review" / "red-first.md").exists()

    def test_rfs_st_045_omitted_out_dir_without_claude_job_dir(self, tmp_path: Path) -> None:
        """CLAUDE_JOB_DIR 未設定且省略 --out-dir 時，正常在系統 temp 執行並發布報告。"""
        repo = _setup(tmp_path)
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_TITLE": "feat: add thing",
            "FAKE_ARGV_OUT": str(tmp_path / "argv.txt"),
        }
        env.pop("CLAUDE_JOB_DIR", None)
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        proc = subprocess.run(
            [
                "bash",
                str(RED_FIRST),
                "--pr",
                "7",
                "--repo-root",
                str(repo),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=env,
        )
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert (repo / ".pr-review" / "red-first.md").exists()

    def test_rfs_st_046_existing_pr_body_draft_is_not_overwritten(self, tmp_path: Path) -> None:
        """out-dir 裡既有的 pr-body.md 是呼叫端的 PR 草稿，不得被 GitHub 上的 body 覆寫。

        兩份 runbook 都傳 `--out-dir "$CLAUDE_JOB_DIR/tmp"`，而 PR 草稿也寫在
        `$CLAUDE_JOB_DIR/tmp/pr-body.md`；腳本自己的檔名必須帶 red-first 前綴才不會撞名。
        """
        repo = _setup(tmp_path)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        draft = out_dir / "pr-body.md"
        draft.write_text("尚未送出的 PR 草稿\n", encoding="utf-8")
        proc, argv_out = _run(tmp_path, repo, FAKE_GH_BODY="GitHub 上的 body")
        assert proc.returncode == EXIT_CONTINUE, proc.stdout + proc.stderr
        assert draft.read_text(encoding="utf-8") == "尚未送出的 PR 草稿\n"
        # checker 收到的是腳本自己的檔案，內容來自 GitHub，不是草稿
        argv = argv_out.read_text(encoding="utf-8").splitlines()
        passed = Path(argv[argv.index("--pr-body-file") + 1])
        assert passed == out_dir / "red-first-pr-body.md"
        assert passed.read_text(encoding="utf-8") == "GitHub 上的 body\n"


class TestRunbookContractPreservation:
    """鎖住兩份 runbook（pr-cycle-deep 與 pr-cycle-fast）的關鍵契約。"""

    def test_rfs_dt_007_runbooks_use_job_tmp_scratch(self) -> None:
        """兩份 runbook 呼叫 red-first.sh 時必須使用 $CLAUDE_JOB_DIR/tmp。"""
        deep = (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8")
        fast = (SCRIPTS_DIR.parent.parent / "pr-cycle-fast" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for name, text in (("pr-cycle-deep", deep), ("pr-cycle-fast", fast)):
            assert '--out-dir "$CLAUDE_JOB_DIR/tmp"' in text, f"{name} 缺少 --out-dir tmp"
            assert '--out-dir "$CLAUDE_JOB_DIR"\n' not in text, f"{name} 誤用根目錄"
            assert '--out-dir "$CLAUDE_JOB_DIR" ' not in text, f"{name} 誤用根目錄"
            assert (
                re.search(r'--out-dir "\$CLAUDE_JOB_DIR/tmp"\s*$', text, re.MULTILINE) is not None
            ), f'{name} 的 --out-dir 參數未完整結束於 tmp"'

    def test_rfs_dt_008_runbooks_say_unchecked_is_not_a_pass(self) -> None:
        """兩份 runbook 必須寫明 unchecked 不是通過、需要人類確認。"""
        deep = (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8")
        fast = (SCRIPTS_DIR.parent.parent / "pr-cycle-fast" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        assert "`RED_FIRST_RESULT=unchecked` is also exit `0` but is **not a pass**" in deep
        assert "token 為 `unchecked` 時**不是通過**" in fast
        assert "no checker at all" in deep
        assert "repo 根本沒有 checker" in fast

    def test_rfs_dt_009_runbooks_keep_supplementary_evidence_separate(self) -> None:
        """兩份 runbook 必須寫明補充證據不等於通過、不能改變 canonical 判定。"""
        deep = (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8")
        fast = (SCRIPTS_DIR.parent.parent / "pr-cycle-fast" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        assert "it never turns the result into a pass" in deep
        assert "補充證據（不等於通過）" in fast
        assert "補充證據必須另存，不修改 canonical 報告或其結果" in deep
        assert (
            "標明「補充，不等於通過」，且不得使用 `<!-- red-first:` 開頭或改動 canonical 報告"
            in fast
        )
