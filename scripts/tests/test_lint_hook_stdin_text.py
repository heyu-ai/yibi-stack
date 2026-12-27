"""lint_hook_stdin_text.py 的行為測試。

除了手寫樣本，也把 repo 現有的 hook 逐支改回修正前的寫法，確認 lint 抓得到；
改回去的樣子就是 PR #734 之後查出的實際缺陷。
"""

import re
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]
_LINT = _REPO / "scripts" / "lint_hook_stdin_text.py"
sys.path.insert(0, str(_LINT.parent))

from lint_hook_stdin_text import CannotCheck, check_file, default_targets  # noqa: E402

_EXPORT = "export PYTHONUTF8=1 PYTHONIOENCODING=utf-8\n"
_TARGETS = default_targets(_REPO)
_READERS = [p for p in _TARGETS if "sys.stdin" in p.read_text("utf-8")]


def _run(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [sys.executable, str(_LINT), *map(str, args)], capture_output=True, text=True, timeout=60
    )


@pytest.mark.parametrize(
    ("name", "source", "lines"),
    [
        ("a.py", "import json, sys\ndata = json.load(sys.stdin)\n", [2]),
        ("a.py", "import sys\nx = 1\ndata = sys.stdin.read()\n", [3]),
        ("a.py", "import sys\nfor line in sys.stdin:\n    print(line)\n", [2]),
        ("a.py", "import sys\nraw = sys.stdin.buffer.read()\nrest = sys.stdin.read()\n", [3]),
        ("a.sh", "X=$(python3 -c '\nimport sys\nprint(sys.stdin.read())\n')\n", [3]),
        # 設定在讀取之後，或設成別的編碼，都沒有用
        ("a.sh", f"python3 -c 'import sys; sys.stdin.read()'\n{_EXPORT}", [1]),
        ("a.sh", "export PYTHONUTF8=0\npython3 -c 'import sys; sys.stdin.read()'\n", [2]),
        # Linux 上 PYTHONIOENCODING 管不到 -c 的程式碼
        ("a.sh", "export PYTHONIOENCODING=utf-8\npython3 -c 'import sys; sys.stdin.read()'\n", [2]),
        ("a.sh", f"# {_EXPORT}python3 -c 'import sys; sys.stdin.read()'\n", [2]),
        # 沒有副檔名時看 shebang
        ("hook", "#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n", [3]),
        ("hook", "#!/bin/bash\npython3 -c 'import sys; sys.stdin.read()'\n", [2]),
    ],
)
def test_text_read_is_reported(tmp_path: Path, name: str, source: str, lines: list[int]) -> None:
    (tmp_path / name).write_text(source, "utf-8")
    assert check_file(tmp_path / name) == lines


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.py", "import json, sys\ndata = json.load(sys.stdin.buffer)\n"),
        ("a.py", "import sys\nif sys.stdin.isatty():\n    sys.exit(0)\n"),
        ("a.py", '"""不要用 json.load(sys.stdin)。"""\n# sys.stdin.read()\n'),
        ("a.py", "import subprocess\nsubprocess.run(['x'], stdin=None)\n"),
        (
            "a.py",
            "import subprocess\nsubprocess.Popen(['x']).stdin.write(b'')\nproc.stdin.close()\n",
        ),
        ("hook", '#!/usr/bin/env python3\n"""不要用 sys.stdin.read()。"""\n'),
        ("a.sh", f"{_EXPORT}python3 -c 'import sys; sys.stdin.read()'\n"),
        ("a.sh", "export A=b PYTHONUTF8=1\npython3 -c 'import sys; sys.stdin.read()'\n"),
        ("a.sh", "python3 -c 'import sys; sys.stdin.buffer.read()'\n"),
        ("a.sh", "# sys.stdin.read()\necho ok\n"),
    ],
)
def test_safe_source_is_not_reported(tmp_path: Path, name: str, source: str) -> None:
    (tmp_path / name).write_text(source, "utf-8")
    assert check_file(tmp_path / name) == []


def test_repo_hooks_are_clean() -> None:
    result = _run("--fail")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize("hook", _READERS, ids=lambda p: str(p.relative_to(_REPO)))
def test_reverting_a_repo_hook_is_reported(tmp_path: Path, hook: Path) -> None:
    source = hook.read_text("utf-8")
    reverted = source.replace("sys.stdin.buffer", "sys.stdin").replace(_EXPORT, "")
    assert reverted != source
    copy = tmp_path / hook.name
    copy.write_text(reverted, "utf-8")
    assert check_file(copy) != []


def test_scan_covers_every_kind_of_hook() -> None:
    names = {str(p.relative_to(_REPO)) for p in _READERS}
    assert {
        ".claude/hooks/protect-tracked-rm.py",
        ".claude/hooks/protect-push.sh",
        "plugins/harness/hooks/bash-set-e-hint.py",
        "plugins/harness/hooks/session-start",
        "plugins/harness/skills/protect-push/protect-push.sh",
    } <= names
    assert not [n for n in names if "/tests/" in n]


def test_warns_by_default_and_fails_on_request(tmp_path: Path) -> None:
    bad = tmp_path / "a.py"
    bad.write_text("import sys\nsys.stdin.read()\n", "utf-8")
    warned, failed = _run(bad), _run("--fail", bad)
    assert (warned.returncode, failed.returncode) == (0, 1)
    assert f"[WARN] {bad}:2：" in warned.stderr
    assert f"[FAIL] {bad}:2：" in failed.stderr
    assert "sys.stdin.buffer" in warned.stderr
    assert "export PYTHONUTF8=1" in warned.stderr


@pytest.mark.parametrize("content", [b"def broken(:\n", b"\xff\xfe"])
def test_uncheckable_file_is_not_a_pass(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "a.py").write_bytes(content)
    result = _run(tmp_path / "a.py")
    assert result.returncode == 2
    assert result.stderr.startswith("[FAIL] lint-hook-stdin-text：")


def test_empty_scan_range_is_not_a_pass(tmp_path: Path) -> None:
    with pytest.raises(CannotCheck):
        default_targets(tmp_path)


def test_pre_commit_runs_the_lint_for_every_target() -> None:
    config = yaml.safe_load((_REPO / ".pre-commit-config.yaml").read_text("utf-8"))
    (hook,) = [
        h for repo in config["repos"] for h in repo["hooks"] if h["id"] == "lint-hook-stdin-text"
    ]
    assert hook["entry"] == "python3 scripts/lint_hook_stdin_text.py"
    assert hook["verbose"] is True
    assert hook["pass_filenames"] is False
    for path in [*_TARGETS, _LINT]:
        assert re.search(hook["files"], str(path.relative_to(_REPO))), path
