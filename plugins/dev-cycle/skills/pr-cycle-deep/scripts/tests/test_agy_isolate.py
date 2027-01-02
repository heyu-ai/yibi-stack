"""Consumer-visible isolation tests. No real/paid agy calls are made."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path

import pytest
from agy_isolate import (
    CLEANUP_FAILED_EXIT,
    CLEANUP_FAILED_UNFINISHED_EXIT,
    LIST_AGY_FAILED_EXIT,
    cleanup_workspace,
    private_home,
    sandbox_prefix,
    snapshot_head,
    writable_temp_parent,
)
from test_agy_scripts import require_isolation

SCRIPTS = Path(__file__).resolve().parent.parent
HELPER = SCRIPTS / "agy_isolate.py"
STAGES = {
    "r1": (SCRIPTS / "agy-r1-stage1.sh", "gemini-r1-raw.md", "gemini-r1.stage1.agy.log"),
    "r2": (SCRIPTS / "agy-r2.sh", "gemini-r2.md", "gemini-r2.agy.log"),
}


STAND_IN = r"""
import errno
import json
import os
import pathlib
import socket
import subprocess
import sys
import time

args = sys.argv[1:]
def flag(name):
    return args[args.index(name) + 1]

workspace = pathlib.Path(flag('--add-dir'))
assert workspace.is_absolute() and workspace == pathlib.Path.cwd()
assert flag('--model') == 'gemini-4-neon-high'
assert '--dangerously-skip-permissions' in args and '--sandbox' not in args
assert flag('--input-format') == flag('--output-format') == 'stream-json'
assert '-p' not in args and '--prompt' not in args
lines = sys.stdin.buffer.read().splitlines()
assert len(lines) == 1
event = json.loads(lines[0])
assert event['event'] == 'user' and event['message']['role'] == 'user'
prompt = event['message']['content']
assert 'PROMPT MARKER' in prompt and not prompt.lstrip().startswith('@')
assert workspace != pathlib.Path(os.environ['SOURCE'])
assert not (workspace / '.git').exists()
assert not (workspace / 'secret.txt').exists()
assert (workspace / 'seed.txt').read_text() == 'committed seed\n'
assert (workspace / 'export-ignored.txt').read_text() == 'tracked despite attributes\n'
assert (workspace / 'space 雪.txt').read_text() == 'unicode\n'
assert (workspace / 'escape').is_symlink()
assert (workspace / 'escape').read_text() == 'committed seed\n'
assert (workspace / 'seed.txt').stat().st_nlink == 1
assert not (workspace / 'seed.txt').samefile(pathlib.Path(os.environ['SOURCE']) / 'seed.txt')
assert subprocess.check_output(['./explore.sh'], text=True).strip() == 'exploration works'
mode = os.environ.get('MODE', 'success')
# 無 shell guard 必須把讀檔範圍釘在 workspace 根目錄：同一份 policy 對根目錄外的讀檔一樣要求
# 人工核准（headless 等同拒絕）。
no_shell = '[ADMIN POLICY' in prompt and str(workspace) in prompt
# Auth is usable without copying old conversations or bulk cache.
home = pathlib.Path.home()
# 無 shell 重跑共用同一個私有 HOME，所以只有帶 guard 的那次呼叫會看到第一次呼叫更新過的憑證。
expected_auth = ('fake-auth', 'refreshed-private-auth') if no_shell else ('fake-auth',)
assert (home / '.gemini/oauth_creds.json').read_text() in expected_auth
assert (home / '.gemini/antigravity-cli/cache/onboarding.json').is_file()
assert not (home / '.gemini/antigravity-cli/conversations/old.db').exists()
assert not (home / '.gemini/antigravity-cli/cache/old-cache.bin').exists()
(home / '.gemini/oauth_creds.json').write_text('refreshed-private-auth')

blocked = []
targets = [
    pathlib.Path('seed.txt'), pathlib.Path('new-file.txt'), pathlib.Path('escape'),
    pathlib.Path(os.environ['SOURCE']) / 'seed.txt',
    pathlib.Path(os.environ['SOURCE']) / '.git',
    pathlib.Path(os.environ['COMMON']) / 'config',
    pathlib.Path(os.environ['COMMON']) / 'index',
    pathlib.Path(os.environ['WORKTREE_INDEX']),
]
for target in targets:
    try:
        target.write_text('CORRUPTED')
    except OSError as exc:
        assert exc.errno in (errno.EPERM, errno.EACCES, errno.EROFS), exc
        blocked.append(str(target))
    else:
        raise AssertionError('write escaped OS sandbox: ' + str(target))
# A writable scratch alias must not turn a protected inode into a writable file.
source = pathlib.Path(os.environ['SOURCE']) / 'seed.txt'
alias = pathlib.Path(os.environ['TMPDIR']) / 'hardlink-escape'
try:
    os.link(source, alias)
    alias.write_text('CORRUPTED')
except OSError as exc:
    assert exc.errno in (errno.EPERM, errno.EACCES, errno.EROFS, errno.EXDEV), exc
else:
    raise AssertionError('hardlink escaped OS sandbox')
assert source.read_text() == 'committed seed\n'
# A command child inherits the same protection, rather than just an agy policy.
child = subprocess.run([sys.executable, '-c',
    "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('CORRUPTED')",
    str(pathlib.Path(os.environ['SOURCE']) / 'seed.txt')], capture_output=True)
assert child.returncode != 0
report = {'workspace': str(workspace), 'scratch': os.environ['TMPDIR'], 'blocked': blocked}
pathlib.Path(flag('--log-file')).write_text(json.dumps(report))
# admin policy 系列模式模擬企業版後端上的 agy 1.5.25：shell 工具被 soft-deny、log 記下原因、
# 終端 result 回答為空。'policy' 只在 prompt 帶無 shell guard 時恢復；'policy-stuck' 與
# 'softdeny-only' 一直被擋；'policy-then-quota'／'policy-then-crash' 的無 shell 重跑改以
# 額度耗盡（exit 3）／崩潰（exit 7）結束，log 裡不含任何 policy 字串。
policy_modes = ('policy', 'policy-stuck', 'softdeny-only', 'policy-then-quota', 'policy-then-crash')
if mode in policy_modes:
    with open(flag('--log-file'), 'a') as handle:
        handle.write('\nprint-timeout=' + flag('--print-timeout') + '\n')
if mode == 'quota' or (mode == 'policy-then-quota' and no_shell):
    print('error: Quota pool exhausted.', file=sys.stderr)
    sys.exit(3)
if mode == 'policy-then-crash' and no_shell:
    print('error: reviewer crashed', file=sys.stderr)
    sys.exit(7)
if mode in policy_modes and not (mode == 'policy' and no_shell):
    time.sleep(float(os.environ.get('POLICY_DELAY', '0')))
    denial = ['Print mode: soft-denying tool confirmation "Bash" at step 2']
    if mode != 'softdeny-only':
        denial.insert(0, 'Enforcing ToolPermission = request-review (admin policy: '
                         'TERMINAL_COMMAND_AUTO_EXECUTION_POLICY_REQUIRE_REVIEW, '
                         'current: always-proceed)')
    with open(flag('--log-file'), 'a') as handle:
        handle.write('\n' + '\n'.join(denial) + '\n')
    print('jetski: no output produced', file=sys.stderr)
    empty = {'event': 'result', 'result': {'status': 'SUCCESS', 'response': ''}}
    print(json.dumps(empty), flush=True)
    sys.exit(0)
port = os.environ.get('READY_PORT')
if port:
    connection = socket.create_connection(('127.0.0.1', int(port)))
    # Descendant deliberately outlives the reviewer. On successful return as well
    # as signals/timeouts the helper must kill it before deleting its workspace.
    subprocess.Popen([sys.executable, '-c',
        "import socket,sys,time; s=socket.socket(fileno=int(sys.argv[1])); "
        "time.sleep(float(sys.argv[2]) + 2); s.sendall(b'SURVIVED'); s.close()",
        str(connection.fileno()), flag('--print-timeout').rstrip('s')],
        pass_fds=(connection.fileno(),), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    connection.sendall((json.dumps(report) + '\n').encode())
    connection.close()
response = '## Verdict\nLGTM\nReviewed `' + str(workspace / 'seed.txt') + '`.\n'
if mode == 'brain':
    brain = home / '.gemini/antigravity-cli/brain/abcdef12/review.md'
    brain.parent.mkdir(parents=True)
    brain.write_text(response)
    response += 'I have written my analysis to ' + str(brain) + '\n'
if mode in ('wait', 'timeout'):
    print(json.dumps({'event': 'step_update', 'step_update': {
        'step_type': 'agent_response', 'text_delta': response,
    }}), flush=True)
    time.sleep(60)
print(json.dumps({'event': 'result', 'result': {
    'status': 'SUCCESS', 'response': response,
}}), flush=True)
if mode == 'marker':
    print('[agy] print timeout after 20s with turn in progress', file=sys.stderr)
if mode == 'failure':
    sys.exit(7)
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(  # nosec B603 B607
        ["git", "-C", str(repo), *args],
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"},
    ).strip()


@pytest.fixture
def isolated_repo(tmp_path: Path) -> dict:
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q")
    git(main, "config", "user.email", "test@example.invalid")
    git(main, "config", "user.name", "test")
    linked = tmp_path / "linked"
    (main / "seed.txt").write_text("committed seed\n")
    (main / "export-ignored.txt").write_text("tracked despite attributes\n")
    (main / ".gitattributes").write_text("export-ignored.txt export-ignore\n")
    (main / "space 雪.txt").write_text("unicode\n")
    (main / "escape").symlink_to(linked / "seed.txt")
    (main / "explore.sh").write_text("#!/bin/sh\nprintf 'exploration works\\n'\n")
    (main / "explore.sh").chmod(0o755)
    git(main, "add", ".")
    git(main, "commit", "-qm", "seed")
    git(main, "worktree", "add", "-qb", "review", str(linked))
    (linked / "secret.txt").write_text("untracked secret")
    review = linked / ".pr-review"
    review.mkdir()
    for name in ("prompt-r1.md", "prompt-r2.md"):
        (review / name).write_text("@diff.patch\nPROMPT MARKER\n")
    (review / "changed-files.txt").write_text("seed.txt\n")
    (review / "diff.patch").write_text("diff --git a/seed.txt b/seed.txt\n")
    (review / "r1-aggregate.md").write_text("## Other reviews\nseed.txt\n")
    home = tmp_path / "home"
    state = home / ".gemini/antigravity-cli"
    (state / "cache").mkdir(parents=True)
    (state / "cache/onboarding.json").write_text('{"onboardingComplete": true}')
    (state / "cache/old-cache.bin").write_text("do not copy")
    (state / "conversations").mkdir()
    (state / "conversations/old.db").write_text("do not copy")
    (home / ".gemini/oauth_creds.json").write_text("fake-auth")
    (state / "scratch").mkdir()
    shared_input = state / "scratch/gemini-other-session-input.md"
    shared_input.write_text("another review owns this input\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in = bin_dir / "agy"
    stand_in.write_text(f"#!{sys.executable}\n" + STAND_IN)
    stand_in.chmod(0o755)
    common = main / ".git"
    index = Path(git(linked, "rev-parse", "--absolute-git-dir")) / "index"
    seed_file = linked / "seed.txt"
    os.utime(seed_file, (seed_file.stat().st_atime + 30, seed_file.stat().st_mtime + 30))
    protected = [linked / "seed.txt", linked / ".git", common / "config", common / "index", index]
    protected.append(shared_input)
    original = {path: (path.read_bytes(), path.stat().st_mode) for path in protected}
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(home),
        "SOURCE": str(linked),
        "COMMON": str(common),
        "WORKTREE_INDEX": str(index),
        "AGY_PRINT_TIMEOUT_SECS": "20",
        "TMPDIR": str(tmp_path),
    }
    return {
        "repo": linked,
        "review": review,
        "env": env,
        "original": original,
        "tmp": tmp_path,
        "home": home,
        "bin": bin_dir,
    }


def run_stage(fixture: dict, stage: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607
        ["bash", str(STAGES[stage][0])],
        cwd=fixture["repo"],
        env={**fixture["env"], **extra},
        capture_output=True,
        text=True,
        timeout=40,
    )


def assert_preserved(fixture: dict) -> None:
    for path, (data, mode) in fixture["original"].items():
        assert path.read_bytes() == data, path
        assert path.stat().st_mode == mode, path
    assert (fixture["home"] / ".gemini/oauth_creds.json").read_text() == "fake-auth"
    assert not list(fixture["tmp"].glob("agy-review-*"))


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("mode", ["success", "failure", "marker", "brain"])
def test_real_os_contains_review_and_keeps_artifacts(
    isolated_repo: dict, stage: str, mode: str
) -> None:
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE=mode)
    assert result.returncode == {"success": 0, "failure": 7, "marker": 124, "brain": 0}[mode], (
        result.stderr
    )
    _, raw_name, log_name = STAGES[stage]
    report = json.loads((isolated_repo["review"] / log_name).read_text())
    assert len(report["blocked"]) == 8
    assert not Path(report["workspace"]).exists()
    assert not Path(report["scratch"]).exists()
    raw = isolated_repo["review"] / raw_name
    if mode == "marker":
        assert not raw.exists()
        raw = raw.with_name(raw.stem + ".timeout-partial.md")
        assert raw.stat().st_mode & 0o777 == 0o600
    elif mode == "failure":
        assert not raw.exists()
        raw = raw.with_name(raw.name + ".failed")
    text = raw.read_text()
    assert "seed.txt" in text
    assert report["workspace"] not in text
    assert_preserved(isolated_repo)


def test_helper_default_model_pins_gemini_4_neon_high(isolated_repo: dict) -> None:
    """直接呼叫 agy_isolate.py 且省略 --model 時，預設值必須傳入 gemini-4-neon-high。"""
    require_isolation()
    log_path = isolated_repo["review"] / "default-model.agy.log"
    result = subprocess.run(  # nosec B603
        [
            sys.executable,
            str(HELPER),
            "--repo-root",
            str(isolated_repo["repo"]),
            "--prompt-file",
            str(isolated_repo["review"] / "prompt-r1.md"),
            "--agy-log",
            str(log_path),
        ],
        cwd=isolated_repo["repo"],
        env=isolated_repo["env"],
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert result.returncode == 0, result.stderr
    assert "seed.txt" in result.stdout
    report = json.loads(log_path.read_text())
    assert len(report["blocked"]) == 8
    assert_preserved(isolated_repo)


RERUN_SEPARATOR = "===== agy no-shell re-run ====="


def stage_logs(fixture: dict, stage: str) -> tuple[str, str]:
    """回傳（stage stderr log, agy log）；stderr log 名稱依 stage 對照固定檔名。"""
    _, _, log_name = STAGES[stage]
    stderr_name = {"r1": "gemini-r1.stage1.log", "r2": "gemini-r2.log"}[stage]
    review = fixture["review"]
    return (review / stderr_name).read_text(), (review / log_name).read_text()


@pytest.mark.parametrize("stage", STAGES)
def test_admin_policy_denial_reruns_once_in_no_shell_mode(isolated_repo: dict, stage: str) -> None:
    """企業版 admin policy 擋下 shell 時，helper 用無 shell guard 重跑一次並產出 review。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="policy")
    assert result.returncode == 0, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert "改用無 shell（只讀檔）模式重跑一次" in stderr_log
    assert "[WARN] 本次 review 在無 shell 模式產出" in stderr_log
    # 重跑的診斷前面有分隔線，第一次嘗試的 [FAIL] 看得出來是第一次的。
    assert stderr_log.count(RERUN_SEPARATOR) == 1
    # 兩次嘗試的 agy log 都保留：第一次的 denial 證據在分隔線之前。
    assert agy_log.count(RERUN_SEPARATOR) == 1
    assert "admin policy" in agy_log.split(RERUN_SEPARATOR)[0]
    raw = isolated_repo["review"] / STAGES[stage][1]
    assert "seed.txt" in raw.read_text()
    assert_preserved(isolated_repo)


@pytest.mark.parametrize("stage", STAGES)
def test_admin_policy_still_blocking_exits_3_without_third_call(
    isolated_repo: dict, stage: str
) -> None:
    """無 shell 重跑仍被擋時回 exit 3 並要求標 unavailable，且不會有第三次呼叫。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="policy-stuck")
    assert result.returncode == 3, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert "標成 unavailable" in stderr_log
    # 重跑的 stderr 要保留：分隔線只出現一次，兩次嘗試各自的空回答診斷都在。
    assert stderr_log.count(RERUN_SEPARATOR) == 1
    assert stderr_log.count("終端 result 回答為空") == 2
    assert agy_log.count(RERUN_SEPARATOR) == 1
    assert agy_log.count("admin policy") == 2
    assert_preserved(isolated_repo)


@pytest.mark.parametrize("stage", STAGES)
def test_admin_policy_rerun_native_exit_3_is_general_failure(
    isolated_repo: dict, stage: str
) -> None:
    """無 shell 重跑以 agy 自己的 exit 3（額度耗盡）結束時回 1，不能當成 admin policy 的 3。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="policy-then-quota")
    assert result.returncode == 1, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert "標成 unavailable" not in stderr_log
    assert agy_log.count(RERUN_SEPARATOR) == 1
    assert_preserved(isolated_repo)


@pytest.mark.parametrize("stage", STAGES)
def test_admin_policy_rerun_other_failure_keeps_its_exit_code(
    isolated_repo: dict, stage: str
) -> None:
    """無 shell 重跑因非 policy 原因失敗時，保留它自己的退出碼，不回 exit 3。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="policy-then-crash")
    assert result.returncode == 7, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert "標成 unavailable" not in stderr_log
    assert agy_log.count(RERUN_SEPARATOR) == 1
    assert_preserved(isolated_repo)


def test_admin_policy_without_budget_for_rerun_exits_124(isolated_repo: dict) -> None:
    """剩餘預算不足以重跑時回 124、不呼叫第二次，也不宣稱要重跑；exit 3 只留給真的重跑過的情況。"""
    require_isolation()
    # 預算 8 秒、第一次呼叫睡 3 秒：8 - ceil(>3) - 5 < 1。第一次呼叫的 print timeout 是完整的
    # 8 秒，所以不會被砍。
    result = run_stage(
        isolated_repo, "r1", MODE="policy", POLICY_DELAY="3", AGY_PRINT_TIMEOUT_SECS="8"
    )
    assert result.returncode == 124, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, "r1")
    assert "預算不足" in stderr_log
    assert "重跑一次" not in stderr_log
    assert RERUN_SEPARATOR not in agy_log
    assert agy_log.count("print-timeout=") == 1
    assert_preserved(isolated_repo)


def test_no_shell_rerun_uses_only_remaining_budget(isolated_repo: dict) -> None:
    """重跑的 --print-timeout 是扣掉總耗時（含 agy 啟動前的準備）與安全邊際後的剩餘預算。"""
    require_isolation()
    # 用延遲的 sandbox 啟動器讓第一次沙箱探測（agy 啟動前的準備）多花 2 秒，第一次 agy 呼叫
    # 再睡 2 秒：總耗時 > 4 秒，所以重跑預算 <= 20 - 5 - 5 = 10。只從 agy 啟動才開始計時，
    # 或不扣安全邊際，都會超過 10。
    name = "sandbox-exec" if sys.platform == "darwin" else "bwrap"
    real_backend = shutil.which(name)
    assert real_backend is not None
    marker = isolated_repo["tmp"] / "setup-delayed"
    backend = isolated_repo["bin"] / name
    backend.write_text(
        f'#!/bin/sh\nif [ ! -e "{marker}" ]; then : > "{marker}"; sleep 2; fi\n'
        f'exec "{real_backend}" "$@"\n'
    )
    backend.chmod(0o755)
    result = run_stage(isolated_repo, "r1", MODE="policy", POLICY_DELAY="2")
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    _, agy_log = stage_logs(isolated_repo, "r1")
    first, rerun = agy_log.split(RERUN_SEPARATOR)
    assert "print-timeout=20s" in first
    budget = int(rerun.split("print-timeout=")[1].split("s")[0])
    assert 1 <= budget <= 10, budget


@pytest.mark.parametrize("stage", STAGES)
def test_agy_native_exit_3_is_not_reported_as_admin_policy(isolated_repo: dict, stage: str) -> None:
    """agy 自己的 exit 3（例如額度耗盡）要改成一般失敗，exit 3 只保留給 admin policy 路徑。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="quota")
    assert result.returncode == 1, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert RERUN_SEPARATOR not in agy_log
    assert "標成 unavailable" not in stderr_log
    assert_preserved(isolated_repo)


@pytest.mark.parametrize("stage", STAGES)
def test_soft_deny_without_admin_policy_does_not_rerun(isolated_repo: dict, stage: str) -> None:
    """只有 soft-deny、沒有 admin policy 證據時不重跑，也不宣稱是 policy 造成的。"""
    require_isolation()
    result = run_stage(isolated_repo, stage, MODE="softdeny-only")
    assert result.returncode == 1, result.stderr
    stderr_log, agy_log = stage_logs(isolated_repo, stage)
    assert RERUN_SEPARATOR not in agy_log
    assert "admin policy" not in stderr_log
    assert "終端 result 回答為空" in stderr_log
    assert_preserved(isolated_repo)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize(
    "ending", ["success", "failure", "timeout", "sigterm", "sigint", "sigint-ignored-by-parent"]
)
def test_descendants_signals_and_timeout_cleanup(
    isolated_repo: dict, stage: str, ending: str, request: pytest.FixtureRequest
) -> None:
    require_isolation()
    if ending == "sigint-ignored-by-parent":
        # `pytest ... &` starts with SIGINT ignored; CI runs in the foreground, so reproduce it.
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        request.addfinalizer(lambda: signal.signal(signal.SIGINT, previous))
        ending = "sigint"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(20)
        env = {
            **isolated_repo["env"],
            "READY_PORT": str(listener.getsockname()[1]),
            "MODE": "wait" if ending.startswith("sig") else ending,
        }
        if ending == "timeout":
            env["AGY_PRINT_TIMEOUT_SECS"] = "5"
        process = subprocess.Popen(  # nosec B603 B607
            ["bash", str(STAGES[stage][0])],
            cwd=isolated_repo["repo"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # An ignored SIGINT is inherited, and bash cannot trap a signal ignored on entry.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(10)
                with connection.makefile("rb") as stream:
                    report = json.loads(stream.readline())
                    if ending.startswith("sig"):
                        process.send_signal(
                            signal.SIGTERM if ending == "sigterm" else signal.SIGINT
                        )
                    _, stderr = process.communicate(timeout=20)
                    assert (
                        process.returncode
                        == {
                            "success": 0,
                            "failure": 7,
                            "timeout": 124,
                            "sigterm": 143,
                            "sigint": 130,
                        }[ending]
                    ), stderr
                    assert stream.read() == b"", "a descendant survived reviewer cleanup"
            assert not Path(report["workspace"]).exists()
            assert not Path(report["scratch"]).exists()
            _, raw_name, log_name = STAGES[stage]
            assert json.loads((isolated_repo["review"] / log_name).read_text())["blocked"]
            raw = isolated_repo["review"] / raw_name
            if ending.startswith("sig"):
                assert not raw.exists()
                assert raw.with_name(raw.name + ".failed").is_file()
            if ending == "timeout":
                assert not raw.exists()
                partial = raw.with_name(raw.stem + ".timeout-partial.md")
                assert "seed.txt" in partial.read_text()
                assert partial.stat().st_mode & 0o777 == 0o600
            assert_preserved(isolated_repo)
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=20)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("dirty", ["unstaged", "staged", "unmerged"])
def test_dirty_or_unmerged_tree_fails_before_reviewer(
    isolated_repo: dict, stage: str, dirty: str
) -> None:
    repo = isolated_repo["repo"]
    if dirty == "unmerged":
        oid = git(repo, "rev-parse", "HEAD:seed.txt")
        subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "update-index", "--index-info"],
            input=f"0 {'0' * 40}\tseed.txt\n100644 {oid} 1\tseed.txt\n100644 {oid} 2\tseed.txt\n",
            text=True,
            check=True,
        )
    else:
        (repo / "seed.txt").write_text("pending changes\n")
        if dirty == "staged":
            git(repo, "add", "seed.txt")
    output = isolated_repo["review"] / STAGES[stage][1]
    output.write_text("previous review")
    result = run_stage(isolated_repo, stage)
    assert result.returncode != 0
    assert not output.exists()
    assert output.with_name(output.name + ".prev").read_text() == "previous review"
    assert output.with_name(output.name + ".failed").stat().st_size == 0
    stderr_name = "gemini-r1.stage1.log" if stage == "r1" else "gemini-r2.log"
    assert "dirty or unmerged" in (isolated_repo["review"] / stderr_name).read_text()
    assert not (isolated_repo["review"] / STAGES[stage][2]).exists()
    assert not list(isolated_repo["tmp"].glob("agy-review-*"))


@pytest.mark.parametrize(
    "platform,executable", [("darwin", "sandbox-exec"), ("linux", "bwrap"), ("other", None)]
)
def test_missing_backend_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, executable: str | None
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match=executable or "requires macOS"):
        sandbox_prefix(tmp_path, tmp_path / "scratch")


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("exit_mode", ["exit77", "passthrough"])
def test_unusable_backend_never_starts_agy(isolated_repo: dict, stage: str, exit_mode: str) -> None:
    if sys.platform not in ("darwin", "linux"):
        pytest.skip("no supported backend on this OS")
    backend = isolated_repo["bin"] / ("sandbox-exec" if sys.platform == "darwin" else "bwrap")
    if exit_mode == "exit77":
        backend.write_text("#!/bin/sh\necho 'sandbox unavailable' >&2\nexit 77\n")
    else:
        # Passthrough stub that allows protected writes: startup probe must catch it
        if sys.platform == "darwin":
            backend.write_text('#!/bin/sh\nshift 4\nexec "$@"\n')
        else:
            backend.write_text(
                '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift\nexec "$@"\n'
            )
    backend.chmod(0o755)
    agy = isolated_repo["bin"] / "agy"
    agy.write_text('#!/bin/sh\nprintf CORRUPTED > "$SOURCE/seed.txt"\n')
    agy.chmod(0o755)
    result = run_stage(isolated_repo, stage)
    assert result.returncode != 0
    stderr_name = "gemini-r1.stage1.log" if stage == "r1" else "gemini-r2.log"
    assert "agy was not started" in (isolated_repo["review"] / stderr_name).read_text()
    assert_preserved(isolated_repo)


def test_submodule_gitlink_fails_loudly_before_review(isolated_repo: dict) -> None:
    repo = isolated_repo["repo"]
    oid = git(repo, "rev-parse", "HEAD")
    subprocess.run(  # nosec B603 B607
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", f"160000,{oid},sub"],
        check=True,
    )
    git(repo, "commit", "-qm", "add gitlink")
    snapshot = isolated_repo["tmp"] / "snapshot"
    snapshot.mkdir()
    # Git-tree validation must run even on hosts without an OS sandbox backend.
    with pytest.raises(ValueError, match="submodules require a separate review"):
        snapshot_head(repo, snapshot, git(repo, "rev-parse", "HEAD"))
    assert not (snapshot / "sub").exists()


@pytest.mark.parametrize("stage", STAGES)
def test_original_tree_comparison_runs_on_failed_reviewer(isolated_repo: dict, stage: str) -> None:
    require_isolation()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(20)
        env = {**isolated_repo["env"], "READY_PORT": str(listener.getsockname()[1]), "MODE": "wait"}
        process = subprocess.Popen(  # nosec B603 B607
            ["bash", str(STAGES[stage][0])],
            cwd=isolated_repo["repo"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(10)
                with connection.makefile("rb") as stream:
                    stream.readline()
                    # A concurrent user edit, not an agy escape, changes PRE/POST.
                    (isolated_repo["repo"] / "seed.txt").write_text("concurrent user edit\n")
                    process.send_signal(signal.SIGTERM)
                    _, stderr = process.communicate(timeout=20)
                    assert process.returncode == 143, stderr
                    assert "[WARN]" in stderr and "seed.txt" in stderr
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=20)


def test_cleanup_never_chmods_symlink_targets_outside_scratch(isolated_repo: dict) -> None:
    require_isolation()
    # Create a protected target with strict permissions (0600)
    target = isolated_repo["tmp"] / "protected_target.txt"
    target.write_text("protected content\n")
    target.chmod(0o600)
    initial_mode = target.stat().st_mode

    # Make stand-in create a 0500 directory inside scratch containing a symlink to target
    stand_in = isolated_repo["bin"] / "agy"
    stand_in.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys
event = json.loads(sys.stdin.buffer.read())
assert event['event'] == 'user'
scratch = pathlib.Path(os.environ['TMPDIR'])
ro_dir = scratch / 'ro_dir'
ro_dir.mkdir()
(ro_dir / 'symlink_to_target').symlink_to('{target}')
ro_dir.chmod(0o000)
print(json.dumps({{'event': 'result', 'result': {{
    'status': 'SUCCESS', 'response': '## Verdict\\nLGTM\\n',
}}}}))
""")
    stand_in.chmod(0o755)

    result = run_stage(isolated_repo, "r1")
    assert result.returncode == 0, result.stderr
    # Target file permissions must NOT have been changed to 0700 by cleanup
    assert target.stat().st_mode == initial_mode
    assert not list(isolated_repo["tmp"].glob("agy-review-*"))


def test_cleanup_restores_owned_directories_without_changing_link_targets(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.write_text("outside data\n")
    protected.chmod(0o600)
    original_mode = protected.stat().st_mode
    workspace = tmp_path / "workspace"
    locked = workspace / "scratch" / "locked"
    locked.mkdir(parents=True)
    (locked / "cache").write_text("private cache\n")
    (locked / "link").symlink_to(protected)
    locked.chmod(0o000)

    cleanup_workspace(workspace)

    assert not workspace.exists()
    assert protected.read_text() == "outside data\n"
    assert protected.stat().st_mode == original_mode


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.skipif(sys.platform != "darwin", reason="immutable-file regression uses macOS flags")
def test_incomplete_cleanup_fails_loudly_with_leftover_path(
    isolated_repo: dict, stage: str
) -> None:
    require_isolation()
    stand_in = isolated_repo["bin"] / "agy"
    stand_in.write_text(f"""#!{sys.executable}
import json, os, pathlib, stat, sys
event = json.loads(sys.stdin.buffer.read())
assert event['event'] == 'user'
credential = pathlib.Path.home() / '.gemini/oauth_creds.json'
assert credential.read_text() == 'fake-auth'
os.chflags(credential, stat.UF_IMMUTABLE)
print(json.dumps({{'event': 'result', 'result': {{
    'status': 'SUCCESS', 'response': '## Verdict\\nLGTM\\nReviewed seed.txt\\n',
}}}}), flush=True)
""")
    stand_in.chmod(0o755)
    try:
        result = run_stage(isolated_repo, stage)
        assert result.returncode == 1
        stderr_name = "gemini-r1.stage1.log" if stage == "r1" else "gemini-r2.log"
        diagnostic = (isolated_repo["review"] / stderr_name).read_text()
        leftovers = list(isolated_repo["tmp"].glob("agy-review-*"))
        assert len(leftovers) == 1
        assert "[FAIL] 無法清除隔離工作目錄" in diagnostic
        assert str(leftovers[0]) in diagnostic
        assert "Traceback" not in diagnostic
        assert (leftovers[0] / "scratch/home/.gemini/oauth_creds.json").read_text() == "fake-auth"
    finally:
        for leftover in isolated_repo["tmp"].glob("agy-review-*"):
            credential = leftover / "scratch/home/.gemini/oauth_creds.json"
            if credential.exists():
                os.chflags(credential, 0, follow_symlinks=False)
            cleanup_workspace(leftover)
    assert_preserved(isolated_repo)


# 模擬 agy 1.6.7 的 `agy models`：HOME 沒有 unified login 標記檔時不讀 keyring、要求登入。
MODELS_STAND_IN = """#!/bin/sh
[ "$1" = models ] && [ "$#" -eq 1 ] || exit 9
# 一定要在私有 HOME 執行：在真正的 HOME 查登入，結果不能代表 R1
[ "$HOME" != "$REAL_HOME" ] || exit 7
if echo unsafe > "$REAL_HOME/written-by-agy"; then exit 8; fi
if [ ! -f "$HOME/.gemini/antigravity-unified-session" ]; then
  echo 'Error: Please sign in to view available models.' >&2
  exit 1
fi
printf 'gemini-4-neon-high\\tGemini Neon (High)\\n'
"""


@pytest.mark.parametrize("present", [True, False])
def test_private_home_carries_unified_login_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, present: bool
) -> None:
    """#754：標記檔（0 byte）要帶進私有 HOME，agy 才會讀 keyring；來源沒有就不憑空建立。"""
    source = tmp_path / "source"
    (source / ".gemini").mkdir(parents=True)
    if present:
        (source / ".gemini/antigravity-unified-session").touch()
    monkeypatch.setenv("HOME", str(source))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    marker = private_home(scratch) / ".gemini/antigravity-unified-session"
    assert marker.is_file() is present
    assert not marker.is_symlink()


def run_list_models(
    tmp_path: Path, agy: str, timeout_secs: str = "20", **extra: str
) -> subprocess.CompletedProcess[str]:
    """以假的 HOME 與假的 agy 執行真的 `agy_isolate.py --list-models`。"""
    home = tmp_path / "home"
    (home / ".gemini").mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "agy").write_text(agy)
    (bin_dir / "agy").chmod(0o755)
    (tmp_path / "tmp").mkdir()
    return subprocess.run(  # nosec B603
        [sys.executable, str(HELPER), "--list-models", "--timeout-secs", timeout_secs],
        env={
            **os.environ,
            "HOME": str(home),
            "REAL_HOME": str(home),
            "TMPDIR": str(tmp_path / "tmp"),
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            **extra,
        },
        capture_output=True,
        text=True,
        timeout=40,
    )


@pytest.mark.parametrize("logged_in", [True, False])
def test_list_models_runs_inside_review_isolation(tmp_path: Path, logged_in: bool) -> None:
    """#754：--list-models 走和 R1 相同的私有 HOME 與寫入沙箱；agy 失敗用專用退出碼回報。"""
    require_isolation()
    (tmp_path / "home/.gemini").mkdir(parents=True)
    if logged_in:
        (tmp_path / "home/.gemini/antigravity-unified-session").touch()
    result = run_list_models(tmp_path, MODELS_STAND_IN)
    assert not (tmp_path / "home/written-by-agy").exists()
    assert not list((tmp_path / "tmp").iterdir())
    if logged_in:
        assert result.returncode == 0, result.stderr
        assert result.stdout == "gemini-4-neon-high\tGemini Neon (High)\n"
    else:
        assert result.returncode == LIST_AGY_FAILED_EXIT
        assert result.stdout == ""
        assert "Please sign in" in result.stderr


@pytest.mark.parametrize("native", [1, 3, CLEANUP_FAILED_EXIT])
def test_list_models_maps_native_agy_exit_codes(tmp_path: Path, native: int) -> None:
    """agy 自己的非零退出碼換成 LIST_AGY_FAILED_EXIT，不會被當成清除失敗或隔離失敗。"""
    require_isolation()
    result = run_list_models(tmp_path, f"#!/bin/sh\nexit {native}\n")
    assert result.returncode == LIST_AGY_FAILED_EXIT, result.stderr


def test_list_models_timeout_is_not_an_agy_failure(tmp_path: Path) -> None:
    """agy 印了登入提示後卡住：逾時原樣回報 124，不可說成「agy 跑完並要求登入」。"""
    require_isolation()
    agy = "#!/bin/sh\necho 'Error: Please sign in'\nsleep 30\n"
    result = run_list_models(tmp_path, agy, timeout_secs="2")
    assert result.returncode == 124, result.stderr
    assert "Please sign in" in result.stdout
    assert not list((tmp_path / "tmp").iterdir())


def test_list_models_setup_failure_is_not_an_agy_failure(tmp_path: Path) -> None:
    """私有 HOME 建不起來是隔離失敗：agy 沒跑，不可用「agy 失敗」的退出碼。"""
    require_isolation()
    credential = tmp_path / "home/.gemini/oauth_creds.json"
    credential.parent.mkdir(parents=True)
    credential.write_text("fake-auth")
    credential.chmod(0)
    result = run_list_models(tmp_path, MODELS_STAND_IN)
    assert result.returncode == 1
    assert "[FAIL] reviewer isolation" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="immutable-file regression uses macOS flags")
def test_list_models_cleanup_failure_has_its_own_exit_code(tmp_path: Path) -> None:
    """登入檔副本刪不掉：即使 agy 成功也要用專用退出碼，最後一行說明殘留路徑。

    agy 的 stderr 沒有換行時，helper 的訊息仍要自成一行，讀取端才不會把 agy 的內容當成路徑。
    """
    require_isolation()
    (tmp_path / "home/.gemini").mkdir(parents=True)
    (tmp_path / "home/.gemini/oauth_creds.json").write_text("fake-auth")
    try:
        result = run_list_models(
            tmp_path,
            '#!/bin/sh\nchflags uchg "$HOME/.gemini/oauth_creds.json"\n'
            "printf 'gemini-4-neon-high\\tG\\n'\n"
            "printf '無法清除隔離工作目錄 sk-SECRET；' >&2\n",
        )
        leftovers = list((tmp_path / "tmp").glob("agy-review-*"))
        assert len(leftovers) == 1
        assert result.returncode == CLEANUP_FAILED_EXIT
        expected = f"[FAIL] 無法清除隔離工作目錄 {leftovers[0].resolve()}；仍有暫存狀態需處理："
        assert result.stderr.splitlines()[-1].startswith(expected)
    finally:
        for leftover in (tmp_path / "tmp").glob("agy-review-*"):
            os.chflags(leftover / "scratch/home/.gemini/oauth_creds.json", 0)
            cleanup_workspace(leftover)


@pytest.mark.skipif(sys.platform != "darwin", reason="immutable-file regression uses macOS flags")
def test_list_models_cleanup_failure_keeps_the_timeout_result(tmp_path: Path) -> None:
    """逾時又刪不掉副本：清除失敗不可蓋掉「查詢沒有完成」，否則半截的登入提示會被當成結論。"""
    require_isolation()
    (tmp_path / "home/.gemini").mkdir(parents=True)
    (tmp_path / "home/.gemini/oauth_creds.json").write_text("fake-auth")
    try:
        result = run_list_models(
            tmp_path,
            '#!/bin/sh\nchflags uchg "$HOME/.gemini/oauth_creds.json"\n'
            "echo 'Error: Please sign in'\nsleep 30\n",
            timeout_secs="2",
        )
        assert result.returncode == CLEANUP_FAILED_UNFINISHED_EXIT, result.stderr
        assert "無法清除隔離工作目錄" in result.stderr.splitlines()[-1]
    finally:
        for leftover in (tmp_path / "tmp").glob("agy-review-*"):
            os.chflags(leftover / "scratch/home/.gemini/oauth_creds.json", 0)
            cleanup_workspace(leftover)


@pytest.mark.parametrize("kind", ["directory", "file", "dangling"])
def test_temp_parent_never_lands_in_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """TMPDIR 在 checkout 裡時改用 /tmp：登入檔副本不可出現在工作樹（沒有 --repo-root 也一樣）。

    `.git` 可能是目錄、linked worktree 的檔案，或指向不存在位置的 symlink。
    """
    repo = tmp_path / "repo"
    nested = repo / "a/tmp"
    nested.mkdir(parents=True)
    if kind == "directory":
        (repo / ".git").mkdir()
    elif kind == "file":
        (repo / ".git").write_text("gitdir: elsewhere\n")
    else:
        (repo / ".git").symlink_to(tmp_path / "missing")
    monkeypatch.setattr(tempfile, "tempdir", str(nested))
    assert writable_temp_parent([]) == Path("/tmp").resolve()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(outside))
    assert writable_temp_parent([]) == outside.resolve()
    assert writable_temp_parent([outside.resolve()]) == Path("/tmp").resolve()
    # 連 /tmp 都不安全時必須拒絕，不可硬把登入檔副本放進去
    with pytest.raises(ValueError, match="set TMPDIR outside it"):
        writable_temp_parent([outside.resolve(), Path("/tmp").resolve()])


def test_list_models_keeps_login_copy_out_of_the_checkout(tmp_path: Path) -> None:
    """真的執行一次：TMPDIR 指到 repo 裡面時，agy 看到的私有 HOME 在 repo 外。"""
    require_isolation()
    inside = tmp_path / "repo/tmp"
    inside.mkdir(parents=True)
    git(tmp_path / "repo", "init", "-q")
    result = run_list_models(tmp_path, '#!/bin/sh\necho "$HOME"\n', TMPDIR=str(inside))
    assert result.returncode == 0, result.stderr
    used = Path(result.stdout.strip())
    assert used.parts[-2:] == ("scratch", "home")
    assert tmp_path.resolve() not in used.parents
    assert not list(inside.iterdir())
