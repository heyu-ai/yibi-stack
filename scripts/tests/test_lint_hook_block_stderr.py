"""lint_hook_block_stderr.py 的行為測試。

這支 lint 抓的是同一類 bug 的三次實例（PR #539、#722、#736）：hook 以 exit 2 擋下指令，
理由卻印在 stdout，agent 只看到「No stderr output」。必擋樣本取自這三次修正前的原始碼，
不是自己編的形狀。

Test ID 規則見 .claude/rules/09-test-conventions.md。
"""

import json
import re
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LINT = REPO_ROOT / "scripts" / "lint_hook_block_stderr.py"
sys.path.insert(0, str(LINT.parent))

import lint_hook_block_stderr as lint  # noqa: E402

# ── 修正前的原始碼節錄（有刪節） ───────────────────────────────────────
# 來源：22afdade^（#539）、02356587^（#722）、fa7a91de^（#736）

SH_539 = """#!/usr/bin/env bash
if [ "$GH_MATCH" = "yes" ]; then
    echo "BLOCKED: 偵測到 gh pr merge 指令！"
    echo ""
    echo "合併 PR 是高風險、不可逆的操作。"
    exit 2
fi
"""

PY_539 = """def main():
    for branch, numbers in found:
        print(f"BLOCKED: 分支 '{branch}' 的 PR 已結束：{numbers}")
        print("")
        print("請確認目前狀態後再決定：")
        return 2
    return 0
"""

SH_722 = """#!/usr/bin/env bash
block_push() {
    printf '%b\\n' "$1"
    exit 2
}
"""

PY_736 = """import sys

def main() -> None:
    try:
        dirty = check()
    except GitCheckError as e:
        print(f"[BLOCKED] {e}\\n請改用 guard 可靜態確認目標工作樹的 git push 指令。")
        sys.exit(2)
    listed = "\\n".join(dirty)
    print(
        "[BLOCKED] 有未 commit 的已追蹤改動\\n"
        f"{listed}\\n"
    )
    sys.exit(2)
"""


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def _lines(path: Path) -> list[int]:
    return [f.line for f in lint.check_file(path)]


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [sys.executable, str(LINT), *args], capture_output=True, text=True, timeout=30, check=False
    )


def _blocking_hooks() -> list[Path]:
    return [p for p in lint.default_targets(REPO_ROOT) if lint.can_block(p)]


class TestHistoricalBugs:
    """三次真實事故的原貌都要報，而且要報在印理由的那幾行。"""

    @pytest.mark.parametrize(
        ("name", "body", "expected"),
        [
            ("protect-push.sh", SH_539, [3, 4, 5]),
            ("protect_push_pr_state.py", PY_539, [3, 4, 5]),
            ("shipped-protect-push.sh", SH_722, [3]),
            ("pre-push-tree-drift-guard.py", PY_736, [7, 10]),
        ],
        ids=["539-sh", "539-py", "722-sh", "736-py"],
    )
    def test_lhbs_dt_001_pre_fix_source_is_flagged(
        self, tmp_path: Path, name: str, body: str, expected: list[int]
    ) -> None:
        """LHBS-DT-001: 修正前的原始碼必須報，行號對應印到 stdout 的敘述。"""
        assert _lines(_write(tmp_path, name, body)) == expected

    @pytest.mark.parametrize(
        ("name", "body"),
        [
            ("a.sh", SH_539.replace('"\n', '" >&2\n')),
            ("b.sh", SH_722.replace('"$1"', '"$1" >&2')),
            ("c.py", PY_539.replace('")\n', '", file=sys.stderr)\n')),
        ],
        ids=["539-sh", "722-sh", "539-py"],
    )
    def test_lhbs_dt_002_fixed_source_is_clean(self, tmp_path: Path, name: str, body: str) -> None:
        """LHBS-DT-002: 同一份原始碼改印到 stderr 後不再報。"""
        assert ">&2" in body or "file=sys.stderr" in body
        assert _lines(_write(tmp_path, name, body)) == []


class TestShellShapes:
    """歷史樣本以外、寫 hook 時常見的 shell 寫法。"""

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("if x; then\n    cat <<EOF\nBLOCKED\nEOF\n    exit 2\nfi\n", [2]),
            ("if x; then\n    cat <<'EOF' >&2\necho not code\nEOF\n    exit 2\nfi\n", []),
            ('x || { echo "no"; exit 2; }\n', [1]),
            ('x || { echo "no" >&2; exit 2; }\n', []),
            ('echo "status"\nx || { echo "no" >&2; exit 2; }\n', []),
            ('f() {\n    for m in "$@"; do echo "$m"; done\n    log x\n    exit 2\n}\n', [2]),
            ('if x; then\n    echo "it\'s; exit 2 > no"\n    exit 2\nfi\n', [2]),
            ("if x; then\n    echo 'a > b'\n    exit 2\nfi\n", [2]),
            ('# it\'s a comment\nif x; then\n    echo "no"\n    exit 2\nfi\n', [3]),
            (
                'if x; then\n    {\n        echo "a"\n        echo "b"\n    } >&2\n    exit 2\nfi\n',
                [],
            ),
            (
                'if x; then\n    for m in "$@"; do\n        echo "$m"\n    done >&2\n    exit 2\nfi\n',
                [],
            ),
            ('if x; then\n    for m in "$@"; do echo "$m"; done >&2\n    exit 2\nfi\n', []),
            (
                'if x; then\n    echo "why"\n    {\n        echo "a"\n    } >&2\n    exit 2\nfi\n',
                [2],
            ),
            (
                'if x; then\n    {\n        echo "a"\n        echo "b"\n    }\n    exit 2\nfi\n',
                [3, 4],
            ),
        ],
        ids=[
            "heredoc",
            "heredoc-stderr",
            "one-line",
            "one-line-stderr",
            "one-line-ignores-lines-above",
            "loop-then-log",
            "metacharacters-in-quotes",
            "redirect-char-in-quotes",
            "apostrophe-in-comment",
            "group-redirect",
            "loop-redirect",
            "one-line-loop-redirect",
            "group-redirect-does-not-cover-lines-above",
            "group-without-redirect",
        ],
    )
    def test_lhbs_dt_004_shell_shapes(self, tmp_path: Path, body: str, expected: list[int]) -> None:
        """LHBS-DT-004: heredoc、單行區塊、迴圈與引號內的特殊字元都要判斷正確。"""
        assert _lines(_write(tmp_path, "x.sh", body)) == expected


class TestPythonShapes:
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("import sys\nprint('no', file=sys.stdout)\nsys.exit(2)\n", [2]),
            ("import sys\nsys.stdout.write('no')\nsys.exit(2)\n", [2]),
            ("print('no')\nraise SystemExit(2)\n", [1]),
            ("import sys\nif ok:\n    pass\nelse:\n    print('no')\n    sys.exit(2)\n", [5]),
        ],
        ids=["explicit-stdout", "stdout-write", "raise-system-exit", "else-branch"],
    )
    def test_lhbs_dt_005_python_shapes(
        self, tmp_path: Path, body: str, expected: list[int]
    ) -> None:
        """LHBS-DT-005: 印到 stdout 與 exit 2 的其他寫法也要認得。"""
        assert _lines(_write(tmp_path, "x.py", body)) == expected


class TestLegitimateStdout:
    """這些寫法在 repo 裡實際存在或是正規做法，報了只會讓人想關掉這支 lint。"""

    @pytest.mark.parametrize(
        ("name", "body"),
        [
            (
                "both-streams.py",
                "import sys\ndef f(m):\n    print(m)\n    print(m, file=sys.stderr)\n    sys.exit(2)\n",
            ),
            (
                "json-output.py",
                "import json, sys\nif bad:\n    sys.exit(2)\n"
                "print(json.dumps({'hookSpecificOutput': {}}))\n",
            ),
            ("never-blocks.py", "print('hello')\nraise SystemExit(0)\n"),
            ("other-file.py", "import sys\nprint('x', file=log)\nsys.exit(2)\n"),
            ("never-blocks.sh", '#!/bin/bash\necho "hello"\nexit 0\n'),
            (
                "captured.sh",
                '#!/bin/bash\nHIT=$(echo "$CMD" | python3 -c "\nprint(\'yes\')\n")\n'
                'if [ "$HIT" = yes ]; then\n    echo "no" >&2\n    exit 2\nfi\n',
            ),
            (
                "multiline-quote.sh",
                '#!/bin/bash\nif x; then\n    echo "BLOCKED\nsecond line" >&2\n    exit 2\nfi\n',
            ),
            (
                "piped-or-file.sh",
                '#!/bin/bash\nif x; then\n    echo "$1" | logger\n    echo "$1" >> "$LOG"\n'
                "    exit 2\nfi\n",
            ),
            (
                "other-branch.sh",
                '#!/bin/bash\nif ok; then\n    echo "fine"\nelse\n    exit 2\nfi\n',
            ),
            ("comment.sh", "#!/bin/bash\nif x; then\n    # echo hi\n    exit 2\nfi\n"),
        ],
        ids=lambda v: v if isinstance(v, str) and "\n" not in v else "",
    )
    def test_lhbs_dt_003_not_flagged(self, tmp_path: Path, name: str, body: str) -> None:
        """LHBS-DT-003: 合法使用 stdout 時不報。"""
        assert _lines(_write(tmp_path, name, body)) == []

    def test_lhbs_eg_001_twin_must_carry_the_same_message(self, tmp_path: Path) -> None:
        """LHBS-EG-001: stderr 上印的是別的內容時，stdout 那份理由仍然要報。"""
        body = "import sys\nprint('reason')\nprint('other', file=sys.stderr)\nsys.exit(2)\n"
        assert _lines(_write(tmp_path, "x.py", body)) == [2]

    def test_lhbs_eg_002_stderr_to_stdout_redirect_is_not_a_fix(self, tmp_path: Path) -> None:
        """LHBS-EG-002: `2>&1` 與 `2>/dev/null` 不會把 stdout 導走，仍然要報。"""
        body = '#!/bin/bash\nif x; then\n  echo "a" 2>&1\n  echo "b" 2>/dev/null\n  exit 2\nfi\n'
        assert _lines(_write(tmp_path, "x.sh", body)) == [3, 4]


class TestRealHooks:
    def test_lhbs_st_001_repo_is_clean(self) -> None:
        """LHBS-ST-001: 目前所有 hook 零報；同時確認掃描面不是空的。"""
        assert len(_blocking_hooks()) >= 11
        assert {str(p): _lines(p) for p in lint.default_targets(REPO_ROOT) if _lines(p)} == {}

    @pytest.mark.parametrize("hook", _blocking_hooks(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
    def test_lhbs_st_002_every_blocking_hook_is_covered(self, tmp_path: Path, hook: Path) -> None:
        """LHBS-ST-002: 把任何一支現有 hook 的 stderr 導向拿掉，都必須報。

        「零報」只有在 lint 看得懂那支 hook 的寫法時才有意義；這條逐支證明看得懂。
        """
        source = hook.read_text(encoding="utf-8")
        broken = re.sub(r",\s*file=sys\.stderr", "", source).replace(" >&2", "")
        assert broken != source, "解析前提不成立：這支 hook 沒有任何 stderr 輸出"
        assert _lines(_write(tmp_path, hook.name, broken)) != []

    def test_lhbs_st_003_registered_scripts_are_in_scope(self) -> None:
        """LHBS-ST-003: settings.json 與各 plugin hooks.json 註冊的 script 都在掃描範圍。"""
        targets = set(lint.default_targets(REPO_ROOT))
        registered: set[Path] = set()
        for config in [
            REPO_ROOT / ".claude/settings.json",
            *REPO_ROOT.glob("plugins/*/hooks/hooks.json"),
        ]:
            base = REPO_ROOT if config.name == "settings.json" else config.parents[1]
            text = json.dumps(json.loads(config.read_text(encoding="utf-8"))["hooks"])
            for rel in re.findall(r"\$\{CLAUDE_(?:PROJECT_DIR|PLUGIN_ROOT)\}/([\w./-]+)", text):
                registered.add(base / rel)
        assert len(registered) >= 12, "解析前提不成立：沒有從設定檔讀到 hook"
        assert registered - targets == set()

    def test_lhbs_st_004_scope_edges(self) -> None:
        """LHBS-ST-004: #722 出事的出貨 hook 不在 hooks/ 目錄，必須列在範圍內；測試檔不算 hook。"""
        targets = {str(p.relative_to(REPO_ROOT)) for p in lint.default_targets(REPO_ROOT)}
        assert "plugins/harness/skills/protect-push/protect-push.sh" in targets
        assert not [t for t in targets if "/tests/" in t]


class TestCli:
    def test_lhbs_vl_001_advisory_by_default(self, tmp_path: Path) -> None:
        """LHBS-VL-001: 預設只警告（exit 0），訊息走 stderr 並說明原因與修法。"""
        result = _run(str(_write(tmp_path, "x.sh", SH_722)))
        assert result.returncode == 0
        assert "[WARN]" in result.stderr
        assert "x.sh:3" in result.stderr
        assert ">&2" in result.stderr

    def test_lhbs_vl_002_fail_flag_blocks(self, tmp_path: Path) -> None:
        """LHBS-VL-002: --fail 有發現時 exit 1，沒有時 exit 0。"""
        assert _run("--fail", str(_write(tmp_path, "x.sh", SH_722))).returncode == 1
        clean = _write(tmp_path, "y.sh", SH_722.replace('"$1"', '"$1" >&2'))
        assert _run("--fail", str(clean)).returncode == 0

    def test_lhbs_vl_003_cannot_check_is_not_a_pass(self, tmp_path: Path) -> None:
        """LHBS-VL-003: 檔案不存在或語法錯誤時 exit 2，不可當成通過。"""
        assert _run(str(tmp_path / "missing.sh")).returncode == 2
        assert _run(str(_write(tmp_path, "bad.py", "def (:\n"))).returncode == 2

    def test_lhbs_vl_005_scope_without_blocking_hook_is_not_a_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """LHBS-VL-005: 掃描範圍內沒有任何會擋的 hook 時 exit 2，不可回報通過。"""
        extra = tmp_path / lint._EXTRA_HOOKS[0]
        extra.parent.mkdir(parents=True)
        extra.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(sys, "argv", ["lint_hook_block_stderr.py"])
        assert lint.main() == 2
        assert "沒有任何會擋指令的 hook" in capsys.readouterr().err

    def test_lhbs_vl_004_registered_as_visible_warning(self) -> None:
        """LHBS-VL-004: 只警告的 hook 必須設 verbose，否則 pre-commit 會吃掉輸出。"""
        config = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        block = re.search(r"- id: lint-hook-block-stderr\n(?:(?!\s*- id:).*\n)+", config)
        assert block, "解析前提不成立：.pre-commit-config.yaml 沒有註冊這支 lint"
        assert "verbose: true" in block.group(0)
