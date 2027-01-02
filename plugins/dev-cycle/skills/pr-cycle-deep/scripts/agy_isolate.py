#!/usr/bin/env python3
"""Run agy against committed HEAD inside a fail-closed OS write sandbox.

Only the private scratch/home is writable. The snapshot, original checkout, all
linked-worktree metadata, and every other host path stay read-only. Network and
credential reads remain available; no source permissions are changed.
"""

from __future__ import annotations

import argparse
import contextlib
import math
import os
import shutil
import signal
import subprocess  # nosec B404
import sys
import tempfile
import time
from pathlib import Path

from agy_print_timeout import resolve_budget
from agy_stream import decode_response, encode_prompt
from agy_validate import rescue_brain_artifact

# 企業版後端（settings.json 設了 gcp.project）會套用組織 admin policy。policy 為
# TERMINAL_COMMAND_AUTO_EXECUTION_POLICY_REQUIRE_REVIEW 時，agy 把 --dangerously-skip-permissions
# 蓋回 request-review；headless 模式無法核准，第一個 shell 呼叫就被 soft-deny，整個 review 取消、
# 回答為空。workspace 內的讀檔不受 terminal policy 管，所以改用「無 shell、只讀 workspace 內
# 檔案」模式重跑一次——這是順著 policy 走，不是繞過它（不改後端、不動 gcp 設定）。重跑能否成功
# 取決於模型是否遵守 guard，不是必然：必然重現的只有第一次的 shell 被拒。
# <!-- verified: probe, agy 1.5.25（2026-12-07）：企業版後端 log 出現下面兩行；同一後端下
# 單檔讀取 probe 成功；以真實 PR prompt 跑 helper，第一版 guard（未釘 workspace 根目錄）重跑在
# 第 22 步 ReadFile 被拒，釘住根目錄後重跑成功（n=1）。log 字串不是 API，升級 agy 後要重驗。 -->
ADMIN_POLICY_MARKER = b"Enforcing ToolPermission = request-review (admin policy"
SOFT_DENY_MARKER = b"soft-denying tool confirmation"
# 無 shell 重跑後仍有工具被 admin policy 擋下（shell，或讀取 workspace 以外的檔案）時的退出碼：
# 呼叫端應直接把 voice 標成 unavailable，不要再整段重跑。第一次的 shell 被拒必然重現，整段重跑
# 只是多花兩次呼叫，賭模型這次會遵守 guard。回這個碼時 helper 一定已經呼叫 agy 兩次。
ADMIN_POLICY_EXIT = 3
# --list-models 專用的退出碼，讓 detect_voices.py 不必從文字猜是誰失敗。agy 自己的非零退出碼
# 換成第一個（124 與 128 以上除外：和逾時、訊號分不開，原樣回報）。清除失敗優先於其他結果，所以
# 分成兩個：agy 跑完了，或沒有跑完。其餘非零代表 agy 沒有跑完（沙箱不可用、私有 HOME 建不起來、
# 逾時、訊號）。
LIST_AGY_FAILED_EXIT = 10
CLEANUP_FAILED_EXIT = 11
CLEANUP_FAILED_UNFINISHED_EXIT = 12
# 重跑預算額外扣掉的安全邊際（秒）。wrapper 的 AGY_ELAPSED 從啟動 helper 之前開始算，涵蓋
# 直譯器啟動、import 與結束時的工作目錄清理；這些時間不在 helper 自己的計時內，不扣就可能讓
# 重跑的有效結果被外層判成逾時（exit 124）。
RERUN_MARGIN_SECS = 5
# agy log 與 stderr log 共用的重跑分隔線，讓第一次嘗試的診斷與重跑的診斷分得開。
RERUN_SEPARATOR = b"\n===== agy no-shell re-run =====\n"
# 同一份 admin controls 把 workspace 以外的讀檔設成 FILE_ACCESS_POLICY_ALWAYS_ASK（agy log 實見）。
# live 實測：未釘根目錄的重跑讀了 21 步後，第 22 步的 ReadFile 被 soft-deny；被拒的路徑 log 沒記，
# 「讀到 workspace 外」是推論（企業版額度耗盡，無法再補 probe），但釘住根目錄後重跑即成功。
NO_SHELL_GUARD = (
    "[ADMIN POLICY — 無 shell 模式] 本環境的組織 admin policy 禁止自動執行 terminal 指令，"
    "也禁止讀取 workspace 以外的檔案；在這個 headless review 中違反任一項都會被拒絕，並讓整個 "
    "review 失敗。workspace 根目錄是 {workspace}。不要呼叫任何 shell／terminal／Bash 指令；"
    "只能用檔案讀取、列出目錄與搜尋工具讀取這個根目錄底下的檔案（用相對路徑，或以這個根目錄開頭"
    "的絕對路徑）。diff 或說明裡出現的其他絕對路徑（例如 /Users/...、~）只要不是以這個根目錄開頭，"
    "就不在 workspace 內，請改讀根目錄底下同名的相對路徑。讀完後輸出 review 文字。"
)


def admin_policy_blocked(log: bytes) -> bool:
    """True 只在 admin policy 覆寫權限且確實 soft-deny 了工具時成立；單獨的 soft-deny 不算。"""
    return ADMIN_POLICY_MARKER in log and SOFT_DENY_MARKER in log


class ReviewInterrupted(Exception):
    def __init__(self, signum: int):
        self.signum = signum
        super().__init__(f"interrupted by signal {signum}")


def git(repo: Path, *args: str) -> bytes:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    result = subprocess.run(  # nosec B603 B607
        ["git", "-C", str(repo), *args], capture_output=True, check=True, env=env
    )
    return result.stdout


def clean_head(repo: Path) -> str:
    if git(repo, "status", "--porcelain", "-z", "--untracked-files=no", "--ignore-submodules=none"):
        raise ValueError("tracked tree is dirty or unmerged; commit/stash changes before review")
    return git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()


def snapshot_head(repo: Path, snapshot: Path, head: str) -> None:
    """Read Git objects, not archive attributes, checkout filters or shared indexes."""
    entries = git(repo, "ls-tree", "-rz", "--full-tree", head).split(b"\0")
    regular_blobs = []
    symlinks = []
    with subprocess.Popen(  # nosec B603 B607
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as objects:
        assert objects.stdin is not None and objects.stdout is not None
        for entry in entries:
            if not entry:
                continue
            metadata, name = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            path = Path(os.fsdecode(name))
            if path.is_absolute() or any(part in {"..", ".git"} for part in path.parts):
                raise ValueError(f"unsafe tracked path: {path}")
            if kind != b"blob" or mode not in {b"100644", b"100755", b"120000"}:
                raise ValueError(
                    f"unsupported tracked entry {path} ({mode.decode()}); "
                    "submodules require a separate review"
                )
            objects.stdin.write(oid + b"\n")
            objects.stdin.flush()
            header = objects.stdout.readline().split()
            if len(header) != 3 or header[0] != oid or header[1] != b"blob":
                raise ValueError(f"cannot read committed blob for {path}")
            size = int(header[2])
            data = objects.stdout.read(size)
            if len(data) != size or objects.stdout.read(1) != b"\n":
                raise ValueError(f"incomplete committed blob for {path}")
            if mode == b"120000":
                symlinks.append((path, os.fsdecode(data)))
            else:
                regular_blobs.append((path, mode, data))
        objects.stdin.close()
        if objects.wait() != 0:
            raise ValueError("git cat-file failed while creating the review snapshot")

    def ensure_dir(target_dir: Path) -> None:
        current = snapshot
        for part in target_dir.relative_to(snapshot).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"snapshot directory traverses a symlink: {current}")
            if not current.exists():
                current.mkdir()
            elif not current.is_dir():
                raise ValueError(f"snapshot path collision for directory: {current}")

    for path, mode, data in regular_blobs:
        dest = snapshot / path
        ensure_dir(dest.parent)
        if dest.is_symlink() or dest.exists():
            raise ValueError(f"snapshot path collision: {dest}")
        fd = os.open(
            dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755 if mode == b"100755" else 0o644
        )
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    for path, target in symlinks:
        dest = snapshot / path
        ensure_dir(dest.parent)
        if dest.is_symlink() or dest.exists():
            raise ValueError(f"snapshot path collision for symlink: {dest}")
        dest.symlink_to(target)

    if clean_head(repo) != head:
        raise ValueError("HEAD moved while creating the review snapshot; restart review")


def private_home(scratch: Path) -> Path:
    """Copy only small auth/config files, never old conversations or cache trees."""
    source = Path.home()
    home = scratch / "home"
    home.mkdir()
    # Other credentials (e.g. ADC, Keychain support files) remain readable, not writable.
    for entry in source.iterdir():
        if entry.name != ".gemini":
            (home / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    gemini = home / ".gemini"
    state = gemini / "antigravity-cli"
    (state / "cache").mkdir(parents=True)
    for relative in (
        # 0 byte 標記檔：agy 看到它才從 keyring 讀 unified login 的 token。少了它，agy 會回
        # `authentication required`，也不退回 oauth_creds.json（agy 1.6.7 實測，issue #754）。
        "antigravity-unified-session",
        "oauth_creds.json",
        "google_accounts.json",
        "settings.json",
        "state.json",
        "integrity.key",
        "mcp-oauth-tokens-v2.json",
        "installation_id",
        "antigravity-cli/settings.json",
        "antigravity-cli/jetski_state.pbtxt",
        "antigravity-cli/installation_id",
        "antigravity-cli/cache/onboarding.json",
        "antigravity-cli/cache/default_project_id.txt",
    ):
        original = source / ".gemini" / relative
        if original.is_file():
            shutil.copyfile(original, gemini / relative)
    for relative in (
        "config",
        "skills",
        "extensions",
        "antigravity-cli/bin",
        "antigravity-cli/builtin",
        "antigravity-cli/plugins",
    ):
        original = source / ".gemini" / relative
        if original.exists():
            (gemini / relative).symlink_to(original, target_is_directory=original.is_dir())
    return home


def writable_temp_parent(protected: list[Path]) -> Path:
    """Never place writable scratch (it holds login copies) under a checkout or its metadata.

    TMPDIR is caller-controlled, and --list-models has no --repo-root, so any `.git` entry
    above the directory counts as a checkout (lexists: a file or a dangling link also does).
    """

    def unsafe(parent: Path) -> bool:
        ancestors = (parent, *parent.parents)
        return any(path in ancestors for path in protected) or any(
            os.path.lexists(path / ".git") for path in ancestors
        )

    parent = Path(tempfile.gettempdir()).resolve()
    if unsafe(parent):
        parent = Path("/tmp").resolve()  # nosec B108 -- mkdtemp creates a private 0700 directory
    if unsafe(parent):
        raise ValueError(
            "temporary directory is inside a git checkout or its metadata; set TMPDIR outside it"
        )
    return parent


def isolated_env(scratch: Path) -> dict[str, str]:
    """review 與 --list-models 共用的環境；兩者必須相同，Step 0 的檢查才代表 R1。"""
    return {
        **os.environ,
        "HOME": str(private_home(scratch)),
        "TMPDIR": str(scratch),
        "TMP": str(scratch),
        "TEMP": str(scratch),
        "XDG_CACHE_HOME": str(scratch / "cache"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def sandbox_prefix(root: Path, scratch: Path) -> list[str]:
    if sys.platform == "darwin":
        executable = shutil.which("sandbox-exec")
        if executable is None:
            raise ValueError(
                "sandbox-exec is required on macOS; restore /usr/bin/sandbox-exec "
                "or use a supported host"
            )
        profile = root / "review.sb"
        profile.write_text(
            "(version 1)\n(allow default)\n(deny file-write* file-link)\n"
            '(allow file-write* (subpath (param "SCRATCH")) (literal "/dev/null"))\n',
            encoding="utf-8",
        )
        return [executable, "-D", f"SCRATCH={scratch}", "-f", str(profile)]
    if sys.platform == "linux":
        executable = shutil.which("bwrap")
        if executable is None:
            raise ValueError(
                "bwrap is required on Linux; install bubblewrap "
                "and enable unprivileged user namespaces"
            )
        return [
            executable,
            "--die-with-parent",
            "--unshare-pid",
            "--unshare-user",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--bind",
            str(scratch),
            str(scratch),
            "--",
        ]
    raise ValueError(
        "review isolation requires macOS sandbox-exec or Linux bubblewrap; no unrestricted fallback"
    )


def stop_group(process: subprocess.Popen[bytes]) -> None:
    # Even a successful reviewer may have left commands running in its process group.
    # SIGKILL avoids racing scratch deletion against a descendant's SIGTERM handler.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def run_child(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
    input_data: bytes | None = None,
) -> tuple[int, bytes, bytes]:
    # Do not let a signal arrive between creation of a child and ownership of its PID.
    signals = {signal.SIGTERM, signal.SIGINT}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    process = None
    try:
        process = subprocess.Popen(  # nosec B603
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    finally:
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        except ReviewInterrupted:
            if process is not None:
                stop_group(process)
                process.communicate()
            raise
    output = None
    diagnostic = b""
    try:
        output = process.communicate(input=input_data, timeout=timeout)
        code = process.returncode
    except subprocess.TimeoutExpired:
        diagnostic = (
            f"\n[FAIL] print timeout after {timeout}s (OS-isolated reviewer terminated)\n"
        ).encode()
        code = 124
    except ReviewInterrupted as exc:
        diagnostic = f"\n[FAIL] isolated reviewer interrupted by signal {exc.signum}\n".encode()
        code = 128 + exc.signum
    finally:
        # Terminate exactly once, before reaping a timed-out/interrupted leader.
        # A second killpg after reaping can race macOS group teardown and fail
        # with EPERM, losing the review's timeout result and diagnostic artifacts.
        stop_group(process)
        if output is None:
            output = process.communicate()
    stdout, stderr = output
    return code if code >= 0 else 128 - code, stdout, stderr + diagnostic


_PROBE = """
import errno, pathlib, sys
scratch, protected = map(pathlib.Path, sys.argv[1:])
(scratch / 'probe-ok').write_text('ok')
try:
    (protected / 'probe-denied').write_text('unsafe')
except OSError as exc:
    if exc.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
        raise
else:
    raise RuntimeError('OS backend allowed a protected write')
"""


def check_backend(prefix: list[str], root: Path, scratch: Path, env: dict[str, str]) -> None:
    code, _, stderr = run_child(
        [*prefix, sys.executable, "-c", _PROBE, str(scratch), str(root)],
        cwd=root,
        env=env,
        timeout=15,
    )
    if code in (128 + signal.SIGTERM, 128 + signal.SIGINT):
        raise ReviewInterrupted(code - 128)
    if code:
        raise ValueError(
            "OS write sandbox is unavailable/unusable; agy was not started. "
            "Use a host permitting sandbox-exec or bubblewrap user namespaces. "
            + stderr.decode(errors="replace").strip()
        )


def interrupt(signum: int, _frame: object) -> None:
    # A terminal signal and the shell's forwarded signal can arrive together.
    # Cleanup must not itself be interrupted before the process group is reaped.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise ReviewInterrupted(signum)


def cleanup_workspace(root: Path) -> None:
    """Remove owned state without following links or concealing incomplete cleanup."""
    try:
        shutil.rmtree(root)
        return
    except PermissionError:
        # A command may create an unreadable/read-only directory in private scratch.
        # Restore only directory permissions, anchored to open parent descriptors.
        # Immutable flags and other deletion failures remain explicit errors.
        pass

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def restore_directories(parent_fd: int) -> None:
        with os.scandir(parent_fd) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                os.chmod(entry.name, 0o700, dir_fd=parent_fd, follow_symlinks=False)
                child_fd = os.open(entry.name, flags, dir_fd=parent_fd)
                try:
                    restore_directories(child_fd)
                finally:
                    os.close(child_fd)

    root_fd = os.open(root, flags)
    try:
        restore_directories(root_fd)
    finally:
        os.close(root_fd)
    shutil.rmtree(root)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-backend", action="store_true")
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="在與 review 相同的隔離環境執行 `agy models`（不送模型請求），供 Step 0 確認登入",
    )
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--agy-log", type=Path)
    parser.add_argument("--timeout-secs", default=os.environ.get("AGY_PRINT_TIMEOUT_SECS"))
    parser.add_argument("--model", default="gemini-4-neon-high")
    parser.add_argument("--prompt-file", type=Path)
    args = parser.parse_args()
    if not (args.check_backend or args.list_models) and any(
        value is None for value in (args.repo_root, args.agy_log, args.prompt_file)
    ):
        parser.error("--repo-root, --agy-log and --prompt-file are required")
    root = None
    cleanup_failed_exit = CLEANUP_FAILED_UNFINISHED_EXIT if args.list_models else 1
    old_handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        # 從 main 一開始就計時：沙箱探測、snapshot 與私有 HOME 的耗時也算在 wrapper 的總預算裡。
        started = time.monotonic()
        budget = resolve_budget(args.timeout_secs)
        repo = args.repo_root.resolve() if args.repo_root else None
        head = clean_head(repo) if repo else None
        protected = [repo] if repo else []
        if repo:
            common = os.fsdecode(git(repo, "rev-parse", "--git-common-dir")).strip()
            protected.append((repo / common).resolve())
        # A source rooted at /tmp must use another host.
        temp_parent = writable_temp_parent(protected)
        root = Path(tempfile.mkdtemp(prefix="agy-review-", dir=temp_parent)).resolve()
        scratch = root / "scratch"
        scratch.mkdir()
        prefix = sandbox_prefix(root, scratch)
        check_backend(prefix, root, scratch, dict(os.environ))
        if args.check_backend:
            return 0
        executable = shutil.which("agy")
        if executable is None:
            raise ValueError("agy not found on PATH")
        if args.list_models:
            code, stdout, stderr = run_child(
                [*prefix, executable, "models"],
                cwd=scratch,
                env=isolated_env(scratch),
                timeout=budget,
            )
            sys.stdout.buffer.write(stdout)
            sys.stdout.flush()
            sys.stderr.buffer.write(stderr)
            sys.stderr.flush()
            # 124 是 run_child 的逾時，128 以上是訊號：都不是 agy 自己的結論，原樣回報。
            if code == 124 or code >= 128:
                return code
            cleanup_failed_exit = CLEANUP_FAILED_EXIT
            return LIST_AGY_FAILED_EXIT if code else 0
        # prompt 檔由父行程讀取，不交給模型解析 @file；大 diff 也不進任何 argv。
        guard = (
            "[REVIEWER CONSTRAINT — 最高優先] 你是唯讀 code reviewer。"
            "禁止修改、建立或刪除任何檔案，禁止執行任何寫入／編輯指令。"
            "只讀取檔案與 diff，然後輸出你的 review 文字。"
            "改動工作樹是協議違規——若你發現自己正要編輯，停手，"
            "改在 review 裡用文字描述該修改建議。"
        )
        prompt = guard + "\n\n" + args.prompt_file.read_bytes().decode("utf-8")
        snapshot = root / "snapshot"
        snapshot.mkdir()
        snapshot_head(repo, snapshot, head)
        env = isolated_env(scratch)
        home = Path(env["HOME"])

        def invoke(text: str, log: Path, seconds: int) -> tuple[int, bytes, bytes, bytes]:
            code, stdout, stderr = run_child(
                [
                    *prefix,
                    executable,
                    "--input-format",
                    "stream-json",
                    "--output-format",
                    "stream-json",
                    "--model",
                    args.model,
                    "--add-dir",
                    str(snapshot),
                    "--dangerously-skip-permissions",
                    "--print-timeout",
                    f"{seconds}s",
                    "--log-file",
                    str(log),
                ],
                cwd=snapshot,
                env=env,
                timeout=seconds,
                input_data=encode_prompt(text),
            )
            stream_code, stdout, diagnostic = decode_response(stdout)
            # 保留行程本身的失敗／訊號退出碼，不能讓 stream 解析掩蓋真正原因。
            if code == 0:
                code = stream_code
            # Copy only the explicitly requested log. Never follow a reviewer-created
            # symlink out of scratch when recovering artifacts.
            if log.is_symlink():
                raise ValueError("agy log was replaced by a symlink; refusing artifact recovery")
            return code, stdout, stderr + diagnostic, log.read_bytes() if log.is_file() else b""

        code, stdout, stderr, log_bytes = invoke(prompt, scratch / "agy.log", budget)
        # 第一次的 agy log 先落地，重跑途中拋例外也不會遺失 denial 證據。
        args.agy_log.write_bytes(log_bytes)
        # agy 本身也用 exit 3（實測：企業版額度耗盡時 RESOURCE_EXHAUSTED 即 exit 3），先改成
        # 一般失敗，讓 exit 3 只代表下面的 admin policy 路徑。
        if code == ADMIN_POLICY_EXIT:
            code = 1
        if code not in (0, 124) and code < 128 and admin_policy_blocked(log_bytes):
            # 重跑只用剩餘預算，外層以總耗時對照同一個 budget 判定 timeout；無條件進位並扣掉
            # 安全邊際，寧可少給也不要多給。
            remaining = budget - math.ceil(time.monotonic() - started) - RERUN_MARGIN_SECS
            if remaining < 1:
                stderr += (
                    "[FAIL] 組織 admin policy 擋下 agy 的工具呼叫，但剩餘預算不足，"
                    "無法進行無 shell 重跑；可調高 AGY_PRINT_TIMEOUT_SECS 後再試\n"
                ).encode()
                code = 124
            else:
                stderr += (
                    "[WARN] 組織 admin policy 要求工具呼叫需人工核准，agy 的工具（通常是 shell）在 "
                    "headless 模式被拒；改用無 shell（只讀檔）模式重跑一次\n"
                ).encode()
                # 第一次嘗試的診斷先寫出，重跑途中拋例外也不會遺失。
                sys.stderr.buffer.write(stderr)
                sys.stderr.flush()
                stderr = RERUN_SEPARATOR
                code, stdout, retry_stderr, retry_log = invoke(
                    NO_SHELL_GUARD.format(workspace=snapshot) + "\n\n" + prompt,
                    scratch / "agy-noshell.log",
                    remaining,
                )
                stderr += retry_stderr
                log_bytes += RERUN_SEPARATOR + retry_log
                if code == 0:
                    stderr += (
                        "[WARN] 本次 review 在無 shell 模式產出：這個 voice 只能讀檔，"
                        "無法跑指令探索周邊程式碼\n"
                    ).encode()
                elif code != 124 and code < 128 and admin_policy_blocked(retry_log):
                    stderr += (
                        "[FAIL] 無 shell 重跑仍有工具被組織 admin policy 擋下（shell，或讀取 "
                        "workspace 以外的檔案）；agy 已呼叫兩次，請直接把這個 voice 標成 "
                        "unavailable，不要再重跑\n"
                    ).encode()
                    code = ADMIN_POLICY_EXIT
                elif code == ADMIN_POLICY_EXIT:
                    code = 1
                args.agy_log.write_bytes(log_bytes)
        text = stdout.decode("utf-8", errors="replace")
        if code == 0:
            text, rescued = rescue_brain_artifact(text, home)
            if rescued:
                stderr += b"[WARN] rescued review from isolated brain artifact\n"
        # Validators consume repo-relative references, not deleted temporary paths.
        text = text.replace(str(snapshot) + "/", "")
        sys.stdout.write(text)
        sys.stdout.flush()
        sys.stderr.buffer.write(stderr)
        sys.stderr.flush()
        return code
    except ReviewInterrupted as exc:
        print(f"[FAIL] isolated reviewer interrupted by signal {exc.signum}", file=sys.stderr)
        return 128 + exc.signum
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"[FAIL] reviewer isolation: {exc}", file=sys.stderr)
        return 1
    finally:
        for sig in old_handlers:
            signal.signal(sig, signal.SIG_IGN)

        try:
            if root is not None:
                cleanup_workspace(root)
        except (OSError, NotImplementedError) as exc:
            # detect_voices.py 從 stderr 最後一行取出這個路徑；改措辭要一起改。先換行：agy 的輸出
            # 可能沒有換行，接在同一行就分不出哪一段是 agy 的內容。
            print(
                f"\n[FAIL] 無法清除隔離工作目錄 {root}；仍有暫存狀態需處理：{exc}", file=sys.stderr
            )
            raise SystemExit(cleanup_failed_exit) from exc
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)


if __name__ == "__main__":
    sys.exit(main())
