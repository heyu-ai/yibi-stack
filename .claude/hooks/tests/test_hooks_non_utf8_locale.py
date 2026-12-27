"""指令含中文時，hook 在非 UTF-8 環境的判斷要和 UTF-8 環境相同。

Claude Code 送來的 payload 是未跳脫的 UTF-8。`json.load(sys.stdin)` 依 locale 解碼，在 Big5、
US-ASCII 等環境遇到中文會丟 UnicodeDecodeError；它是 ValueError 的子類別，被處理錯誤輸入的
except 吞掉，hook 就以「讀不懂」放行，沒有任何訊息（Source: PR #734）。

其他測試用 `json.dumps` 的預設值產生 payload，中文會變成 `\\uXXXX`，所以測不到這個問題。

macOS 的命令列參數與檔名固定用 UTF-8，Linux 則依 locale，所以 ASCII 案例在 Linux 上涵蓋得更多。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_LOCALES = {
    "utf-8": {"PYTHONUTF8": "1"},
    # 不依賴機器上裝了哪些 locale：關掉 Python 對 C locale 的 UTF-8 補救，再指定文字編碼
    "ascii": {
        "LC_ALL": "C",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONUTF8": "0",
        "PYTHONIOENCODING": "ascii",
    },
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """追蹤 origin/main 的分支，有未 commit 的改動，也有沒格式化的 .py。"""
    root = tmp_path / "repo"
    (root / "tracked").mkdir(parents=True)
    (root / "tracked" / "keep.txt").write_text("1\n")
    (root / "bad.py").write_text("x=[1,2]\n")
    for args in (
        ["init", "-q"],
        ["symbolic-ref", "HEAD", "refs/heads/feat"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "test"],
        ["add", "."],
        ["commit", "-q", "-m", "init"],
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["config", "remote.origin.url", "."],
        ["config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"],
        ["config", "branch.feat.remote", "origin"],
        ["config", "branch.feat.merge", "refs/heads/main"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / "tracked" / "keep.txt").write_text("2\n")
    return root


def _run(hook: str, stdin: str, locale: str, repo: Path) -> subprocess.CompletedProcess[bytes]:
    fake_bin = repo.parent / "bin"
    fake_bin.mkdir(exist_ok=True)
    for name, output in (("gh", '[{"number": 1, "state": "MERGED"}]'), ("uv", "a.py:1: error: x")):
        (fake_bin / name).write_text(f"#!/bin/sh\necho '{output}'\n")
        (fake_bin / name).chmod(0o755)
    inherited = {k: v for k, v in os.environ.items() if k not in {"PYTHONIOENCODING", "LC_ALL"}}
    env = inherited | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PRE_PUSH_RUFF_GUARD_CMD": f"{shutil.which('ruff')} format --check --output-format json",
        **_LOCALES[locale],
    }
    runner = sys.executable if hook.endswith(".py") else "bash"
    return subprocess.run(
        [runner, str(_REPO / hook)],
        input=stdin.encode(),
        cwd=repo,
        env=env,
        capture_output=True,
        timeout=30,
    )


def _payload(command: str, repo: Path) -> str:
    return json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)},
        ensure_ascii=False,
    )


@pytest.mark.parametrize("locale", _LOCALES)
@pytest.mark.parametrize(
    ("hook", "command"),
    [
        (".claude/hooks/bash-ap2-check.py", "echo '檔案 \u2705'"),
        (".claude/hooks/protect-tracked-rm.py", "echo 檔案; rm -rf tracked"),
        (".claude/hooks/protect-worktree.py", "echo 檔案; git worktree add wt main"),
        (".claude/hooks/pre-push-tree-drift-guard.py", "echo 檔案; git push origin feat:feat"),
        (".claude/hooks/pre-push-ruff-format-guard.py", "echo 檔案; git push origin feat:feat"),
        ("plugins/harness/hooks/bash-ap2-check.py", "ls 檔案\u200b/app"),
        (".claude/hooks/protect-push.sh", "echo 檔案; git push origin main"),
        (".claude/hooks/bash-ap1-inline-check.sh", r"echo 檔案; rg 'a\|b' src"),
        ("plugins/harness/hooks/bash-ap1-inline-check.sh", r"echo 檔案; rg 'a\|b' src"),
        ("plugins/harness/skills/protect-push/protect-push.sh", "echo 檔案; git push"),
    ],
)
def test_guard_blocks_command_with_chinese(
    hook: str, command: str, locale: str, repo: Path
) -> None:
    result = _run(hook, _payload(command, repo), locale, repo)
    assert result.returncode == 2, result.stderr.decode()
    assert b"Traceback" not in result.stderr


@pytest.mark.parametrize("locale", _LOCALES)
def test_pr_state_guard_blocks_command_with_chinese(locale: str, repo: Path) -> None:
    """這支由 protect-push.sh 呼叫，stdin 是指令本身，不是 JSON。"""
    hook = ".claude/hooks/protect_push_pr_state.py"
    result = _run(hook, "echo 檔案; git push origin feat:feat", locale, repo)
    assert result.returncode == 2, result.stderr.decode()


@pytest.mark.parametrize("locale", _LOCALES)
def test_set_e_hint_reminds_command_with_chinese(locale: str, repo: Path) -> None:
    hook = "plugins/harness/hooks/bash-set-e-hint.py"
    result = _run(hook, _payload("echo 檔案\nset -e\nmake", repo), locale, repo)
    assert (result.returncode, result.stderr) == (0, b"")
    assert "additionalContext" in json.loads(result.stdout)["hookSpecificOutput"]


@pytest.mark.parametrize("locale", _LOCALES)
def test_post_edit_mypy_checks_file_with_chinese_name(locale: str, repo: Path) -> None:
    edit = {"tool_input": {"file_path": f"{repo}/tasks/檔案.py"}, "duration_ms": 500}
    stdin = json.dumps(edit, ensure_ascii=False)
    result = _run(".claude/hooks/post-edit-mypy.sh", stdin, locale, repo)
    assert (result.returncode, result.stdout) == (0, b"a.py:1: error: x\n"), result.stderr.decode()
