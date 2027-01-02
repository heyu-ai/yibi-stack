"""只在暫存目錄重現 Claude Code 的 zsh 設定與快照。

快照與讀哪個 rc 檔的行為：verified on Claude Code 2.1.358。
"""

import hashlib
import importlib.util
import os
import resource
import shutil
import stat
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3] / "plugins" / "harness"
SCRIPT = PLUGIN / "scripts" / "zsh_agent_shell.py"
SNIPPET = PLUGIN / "shell" / "claude-code-agent.zsh"
PREZTO = """setopt extendedglob
alias cp='nocorrect cp'
alias mv='nocorrect mv'
alias rm='nocorrect rm'
alias cp="${aliases[cp]} -i"
alias mv="${aliases[mv]} -i"
"""
GREP = "grep -rn needle . --include=*.tf | head; echo tail"
SNAPSHOT = """{
  echo 'unalias -a 2>/dev/null || true'
  setopt | sed 's/^/setopt /'
  alias -L | sed 's/^alias /alias -- /'
} > snapshot
"""


def run(root: Path, *args: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # nosec B603
        args,
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10,
        env={
            "HOME": str(root),
            "ZDOTDIR": str(root),
            "TMPDIR": str(root),
            "PATH": os.environ["PATH"],
            "LC_ALL": "C",
            **env,
        },
    )


def cli(root: Path, *args: str, code: int = 0, **env: str) -> bytes:
    result = run(root, sys.executable, str(SCRIPT), *args, **env)
    assert result.returncode == code, result
    return result.stdout


def require_zsh() -> str:
    zsh = shutil.which("zsh")
    if not zsh:
        if os.environ.get("CI"):
            pytest.fail("CI 未安裝 zsh，無法驗證 shell 行為")
        pytest.skip("未安裝 zsh")
    return zsh


def shell(
    root: Path, command: str, agent: bool = True, locale: str = "C", rc: str = ".zshrc"
) -> subprocess.CompletedProcess[bytes]:
    env = {"CLAUDECODE": "1"} if agent else {}
    return run(
        root,
        require_zsh(),
        "-fc",
        'source "$1" || exit 42; eval "$2"',
        "zsh",
        "./" + rc,
        command,
        LC_ALL=locale,
        **env,
    )


@pytest.mark.parametrize("agent", [True, False])
def test_replay(tmp_path: Path, agent: bool) -> None:
    """ZAS-ST-001：先重現兩種失敗，再驗證快照重播。"""
    (tmp_path / ".zshrc").write_text(PREZTO)
    (tmp_path / "example.tf").write_bytes(b"needle\n")
    (tmp_path / "new").write_bytes(b"new")
    existing = tmp_path / "existing"
    existing.write_bytes(b"old")
    before = shell(tmp_path, GREP, agent)
    assert b"no matches found: --include=*.tf" in before.stderr
    assert b"needle" not in before.stdout
    assert b"existing" in shell(tmp_path, "cp new existing", agent).stderr
    assert existing.read_bytes() == b"old"

    cli(tmp_path, "install", "--apply")
    assert shell(tmp_path, SNAPSHOT, agent).returncode == 0
    snapshot = (tmp_path / "snapshot").read_text()
    assert ("setopt nonomatch" in snapshot.splitlines()) == agent
    for name in ("cp", "mv"):
        assert (f"alias -- {name}=" in snapshot) != agent
    assert "alias -- rm='nocorrect rm'" in snapshot
    for rc in (".zshrc", "snapshot"):
        existing.write_bytes(b"old")
        grep = shell(tmp_path, GREP, agent, rc=rc)
        copy = shell(tmp_path, "cp new existing", agent, rc=rc)
        if agent:
            assert grep.returncode == 0 and not grep.stderr
            assert b"example.tf:1:needle\ntail\n" in grep.stdout
            assert copy.returncode == 0 and existing.read_bytes() == b"new"
        else:
            assert b"no matches found:" in grep.stderr
            assert b"existing" in copy.stderr and existing.read_bytes() == b"old"


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
def test_normal_commands(tmp_path: Path, locale: str) -> None:
    """ZAS-ST-002：比較一般指令的狀態、輸出與檔案內容。"""
    commands = [
        "echo *.tf",
        "echo 'a*'",
        "ls *.tf",
        "cat a.tf | head",
        "rm old",
        "cp a.tf copy",
        "mv copy moved",
        "cat moved",
        "pwd",
        "grep needle a.tf",
        "echo --include='*.tf'",
        "printf '%s\\n' *.tf | wc -l",
    ]
    if shutil.which("git"):
        commands.append("git --version")
    (tmp_path / ".zshrc").write_text(PREZTO)
    (tmp_path / "a.tf").write_bytes(b"needle\n")

    def replay() -> list[tuple[bytes, bytes]]:
        (tmp_path / "old").touch()
        results = []
        for cmd in commands:
            result = shell(tmp_path, cmd, locale=locale)
            assert result.returncode == 0, result
            results.append((result.stdout, result.stderr))
        assert not (tmp_path / "old").exists() and not (tmp_path / "copy").exists()
        moved = tmp_path / "moved"
        assert moved.read_bytes() == b"needle\n"
        moved.unlink()
        return results

    before = replay()
    cli(tmp_path, "install", "--apply")
    assert replay() == before


@pytest.mark.parametrize("agent", [True, False])
@pytest.mark.parametrize(
    "aliases",
    ["", "alias cp='cp -v' mv='mv --ignore-existing'", "alias cp='cp -vi' mv='mv --interactive'"],
)
def test_source_status(tmp_path: Path, agent: bool, aliases: str) -> None:
    """ZAS-DT-001：沒有別名也要成功，僅移除含互動旗標的別名。"""
    # nounset：沒有 CLAUDECODE 的終端機 source 時不可報錯
    (tmp_path / ".zshrc").write_bytes(
        b"setopt nounset\n" + aliases.encode() + b"\n" + SNIPPET.read_bytes()
    )
    result = shell(tmp_path, 'echo "$options[nomatch]:${aliases[cp]:-}:${aliases[mv]:-}"', agent)
    assert result.returncode == 0 and not result.stderr
    expected = ["off" if agent else "on", "", ""]
    if "-v'" in aliases:
        expected[1:] = ["cp -v", "mv --ignore-existing"]
    elif aliases and not agent:
        expected[1:] = ["cp -vi", "mv --interactive"]
    assert result.stdout.decode().strip() == ":".join(expected)


@pytest.mark.parametrize("original", [b"", b"# \xff\r\n", b"# \xff"])
def test_round_trip(tmp_path: Path, original: bytes) -> None:
    """ZAS-ST-003：預覽不寫入，保留連結、權限、備份與原始位元組。"""
    real = tmp_path / "dotfiles" / "rc"
    real.parent.mkdir()
    real.write_bytes(original)
    real.chmod(0o640)
    rc = tmp_path / ".zshrc"
    rc.symlink_to(real)
    for action in ("install", "remove"):
        old = real.read_bytes()
        backups = set(real.parent.iterdir())
        preview = cli(tmp_path, action)
        assert b"@@ " in preview and "未寫入".encode() in preview
        assert real.read_bytes() == old and set(real.parent.iterdir()) == backups
        cli(tmp_path, action, "--apply")
        assert rc.is_symlink() and rc.read_bytes() == real.read_bytes()
        assert stat.S_IMODE(real.stat().st_mode) == 0o640
        (backup,) = set(real.parent.iterdir()) - backups
        assert backup.read_bytes() == old
        inode = real.stat().st_ino
        cli(tmp_path, action, "--apply")
        assert real.stat().st_ino == inode and set(real.parent.iterdir()) == backups | {backup}
        if action == "install":
            assert (
                real.read_bytes().startswith(original) and SNIPPET.read_bytes() in real.read_bytes()
            )
    assert real.read_bytes() == original


def test_check(tmp_path: Path) -> None:
    """ZAS-DT-002：驗證實際選項、後續覆寫、版本與探測失敗。"""
    rc = tmp_path / ".zshrc"
    rc.write_text(PREZTO + "printf noise\n")
    require_zsh()
    cli(tmp_path, "check", code=1)
    cli(tmp_path, "install", "--apply")
    installed = rc.read_bytes()
    cli(tmp_path, "check")
    cli(tmp_path, "check", PATH=str(tmp_path), code=2)
    for override in (b"alias cp='cp -i'", b"alias mv='mv -iv'", b"setopt nomatch"):
        rc.write_bytes(installed + override + b"\n")
        cli(tmp_path, "check", code=1)
    # 舊版的官方區塊：內容不同，但與標記上的雜湊相符，可以安全換新
    head, rest = installed.split(b" sha256=", 1)
    body = rest.split(b"\n", 1)[1].split(b"# <<<")[0].replace(b"no_nomatch", b"nonomatch")
    old_hash = hashlib.sha256(b"\n" + body).hexdigest()[:16].encode()
    end = b"# <<< yibi-stack claude-code-agent <<<\n"
    rc.write_bytes(head + b" sha256=" + old_hash + b"\n" + body + end + b"# later\n")
    cli(tmp_path, "check", code=1)
    cli(tmp_path, "install", "--apply")
    assert rc.read_bytes() == installed.replace(b"printf noise\n", b"printf noise\n# later\n")
    cli(tmp_path, "check")
    rc.write_bytes(installed + b"exit 0\n")
    cli(tmp_path, "check", code=2)


def test_malformed(tmp_path: Path) -> None:
    """ZAS-EG-001：不猜測標記範圍，不備份也不改檔。"""
    rc = tmp_path / ".zshrc"
    rc.touch()
    cli(tmp_path, "install", "--apply")
    block = rc.read_bytes()
    begin, *_, end = block.splitlines(keepends=True)
    files = set(tmp_path.iterdir())
    for data in (begin, end, end + begin, block * 2, begin + block, block + end):
        rc.write_bytes(data)
        for action in (("install", "--apply"), ("remove", "--apply"), ("check",)):
            cli(tmp_path, *action, code=2)
            assert rc.read_bytes() == data and set(tmp_path.iterdir()) == files


def test_ignores_zdotdir(tmp_path: Path) -> None:
    """ZAS-EG-003：Claude Code 讀 ~/.zshrc；裝到 $ZDOTDIR 會看似成功卻沒作用。"""
    require_zsh()
    dots = tmp_path / "my dotfiles"
    dots.mkdir()
    (dots / ".zshrc").write_bytes(b"# untouched\n")
    rc = tmp_path / ".zshrc"
    rc.write_text(PREZTO)
    cli(tmp_path, "install", "--apply", ZDOTDIR=str(dots))
    cli(tmp_path, "check", ZDOTDIR=str(dots))
    assert SNIPPET.read_bytes() in rc.read_bytes()
    assert (dots / ".zshrc").read_bytes() == b"# untouched\n"


def test_probe_timeout(tmp_path: Path) -> None:
    """ZAS-EG-004：探測逾時不得回報成功。"""
    require_zsh()
    rc = tmp_path / ".zshrc"
    rc.write_text(PREZTO)
    cli(tmp_path, "install", "--apply")
    rc.write_bytes(rc.read_bytes() + b"exec sleep 30\n")
    cli(tmp_path, "check", code=2)


def test_unreadable(tmp_path: Path) -> None:
    """ZAS-EG-002：讀不到設定時不建立備份或改寫。"""
    rc = tmp_path / ".zshrc"
    rc.write_bytes(b"# original")
    rc.chmod(0)
    try:
        cli(tmp_path, "install", "--apply", code=2)
        cli(tmp_path, "check", code=2)
    finally:
        rc.chmod(0o600)
    assert rc.read_bytes() == b"# original" and list(tmp_path.iterdir()) == [rc]


@pytest.mark.parametrize(
    "override",
    [
        'cp() { command cp -i "$@" }',
        'mv() { command mv -i "$@" }',
        "alias cpi='cp -i'; alias cp=cpi",
        'mycp() { command cp -i "$@" }; alias cp=mycp',
        "mv() { : }",
    ],
    ids=["cp-function", "mv-function", "alias-chain", "alias-to-function", "mv-noop"],
)
def test_check_follows_behavior(tmp_path: Path, override: str) -> None:
    """ZAS-DT-003：函式或間接別名仍會詢問時，check 不可回報已生效。"""
    require_zsh()
    rc = tmp_path / ".zshrc"
    # zsh 不允許在同名 alias 存在時定義函式，先移除
    rc.write_text(PREZTO + "unalias cp mv\n" + override + "\n")
    cli(tmp_path, "install", "--apply")
    cli(tmp_path, "check", code=1)


def test_edited_block_is_not_rewritten(tmp_path: Path) -> None:
    """ZAS-EG-005：區塊內有使用者加的行時，拒絕改寫，不可默默刪掉。"""
    require_zsh()
    rc = tmp_path / ".zshrc"
    rc.write_text(PREZTO)
    cli(tmp_path, "install", "--apply")
    edited = rc.read_bytes().replace(
        b"  setopt no_nomatch\n", b"  setopt no_nomatch\n  export A=1\n"
    )
    rc.write_bytes(edited)
    files = set(tmp_path.iterdir())
    for action in ("install", "remove"):
        for extra in ((), ("--apply",)):
            result = run(tmp_path, sys.executable, str(SCRIPT), action, *extra)
            assert result.returncode == 2 and "區塊內容".encode() in result.stderr
            assert rc.read_bytes() == edited and set(tmp_path.iterdir()) == files
    cli(tmp_path, "check", code=1)


def test_interactive_shell_is_untouched(tmp_path: Path) -> None:
    """ZAS-DT-004：繼承 CLAUDECODE 的互動終端不受影響。"""
    (tmp_path / ".zshrc").write_text(PREZTO)
    cli(tmp_path, "install", "--apply")
    result = run(
        tmp_path,
        require_zsh(),
        "-fic",
        'source ./.zshrc; print -r -- "$options[nomatch]:$aliases[cp]:$aliases[mv]"',
        CLAUDECODE="1",
    )
    assert result.stdout.decode().strip() == "on:nocorrect cp -i:nocorrect mv -i", result


@pytest.mark.parametrize(
    ("alias", "kept"),
    [
        ("rsync -ai", True),
        ("sudo -i cp", True),
        ("nocorrect /bin/cp -i", False),
        ("command gcp -iv", False),
    ],
)
def test_only_cp_itself_is_unaliased(tmp_path: Path, alias: str, kept: bool) -> None:
    """ZAS-DT-005：-i 只有接在 cp/mv 本身時才代表詢問。"""
    (tmp_path / ".zshrc").write_bytes(f"alias cp='{alias}'\n".encode() + SNIPPET.read_bytes())
    result = shell(tmp_path, 'print -r -- "${aliases[cp]:-}"')
    assert result.stdout.decode().strip() == (alias if kept else ""), result


def test_failed_backup_leaves_no_partial_file(tmp_path: Path) -> None:
    """ZAS-EG-006：備份寫到一半失敗時，不留下看似完整的 .bak。"""
    rc = tmp_path / ".zshrc"
    original = b"# padding\n" * 40
    rc.write_bytes(original)
    result = subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), "install", "--apply"],
        capture_output=True,
        timeout=10,
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (100, 100)),
    )
    assert result.returncode == 2, result
    assert rc.read_bytes() == original and list(tmp_path.iterdir()) == [rc]


def test_concurrent_edit_is_not_overwritten(tmp_path: Path) -> None:
    """ZAS-EG-007：讀取之後檔案被別人改過時不寫入。"""
    spec = importlib.util.spec_from_file_location("zsh_agent_shell", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rc = tmp_path / ".zshrc"
    rc.write_bytes(b"someone else's line\n")
    with pytest.raises(ValueError):
        module.replace(rc, b"what we read\n", b"updated\n", 0o600)
    assert rc.read_bytes() == b"someone else's line\n"
