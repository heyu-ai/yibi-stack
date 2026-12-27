"""scripts/setup_cloud_session.sh 的行為測試。

這支腳本由 Claude Code cloud session 的 setup script 以 root 執行，有四個承諾：

- 單項失敗不影響其他項目，且一律 exit 0（非零結束可能讓 session 無法啟動）。
- 失敗要立即在 stderr 留下指名該項目的 [WARN]，不能靜默，也不能同時印 [OK]。
- 任何一項卡住都會在總時限內放棄。
- sha256 不符的 spectra 不會被安裝。

測法：PATH 注入假的 uname / id / mktemp / curl / uv / claude，從 stdin 餵入整支腳本（與 README 的
`curl ... | bash` 相同）。timeout、sha256sum、tar、install 用真品，逾時與 checksum 因此是真的在跑。
"""

import hashlib
import os
import re
import shutil
import signal
import subprocess  # nosec B404
import sys
import tarfile
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "setup_cloud_session.sh"
README = REPO_ROOT / "README.md"
VERSION = "9.9.9"
RELEASE_NAME = f"spectra-v{VERSION}-x86_64-unknown-linux-musl"

SPECTRA = "spectra CLI"
CLI = "yibi-stack CLI"
PLUGINS = "yibi-stack plugins"

README_HEADINGS = (
    "#### Cloud sessions (Claude Code on the web)",
    "#### Cloud session（Claude Code on the web）",
)
README_COMMAND = (
    "#!/bin/bash\n"
    "set -o pipefail\n"
    "curl -fsSL --retry 2 --max-time 20 https://raw.githubusercontent.com/heyu-ai/yibi-stack/main/"
    f"{SCRIPT.relative_to(REPO_ROOT)} | bash"
    ' || echo "[WARN] yibi-stack setup failed"\n'
)

# macOS 沒有內建 timeout。只支援腳本用到的形式：timeout -v -k <寬限秒數> <時限秒數> <指令...>
TIMEOUT_SHIM = f"""#!{sys.executable}
import os, signal, subprocess, sys
grace, limit, command = float(sys.argv[3]), float(sys.argv[4]), sys.argv[5:]
proc = subprocess.Popen(command, start_new_session=True)
try:
    sys.exit(proc.wait(limit))
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, signal.SIGTERM)
try:
    proc.wait(grace)
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, signal.SIGKILL)
sys.exit(124)
"""


def _write_stub(path: Path, body: str) -> None:
    path.unlink(missing_ok=True)  # shim/timeout 是 symlink，直接寫會改到系統真正的 timeout
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _make_release(tmp_path: Path, spectra_body: str) -> bytes:
    """做一個與 OpenSpectra release 同結構的 tarball。"""
    release_dir = tmp_path / "release" / RELEASE_NAME
    release_dir.mkdir(parents=True)
    _write_stub(release_dir / "spectra", spectra_body)
    tarball = tmp_path / "release.tar.gz"
    with tarfile.open(tarball, "w:gz") as tar:
        tar.add(release_dir, arcname=RELEASE_NAME)
    return tarball.read_bytes()


def _readme_section(heading: str) -> str:
    """取出 README 中該標題到下一個同級或更高標題之間的內容；標題要剛好出現一次。"""
    lines = README.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines.count(f"{heading}\n") == 1, f"README 找不到（或重複）標題：{heading}"
    start = lines.index(f"{heading}\n") + 1
    end = next(i for i in range(start, len(lines)) if re.match(r"#{1,4} ", lines[i]))
    return "".join(lines[start:end])


class Sandbox:
    """隔離的執行環境：假工具、假 HOME、可檢查的安裝目錄與呼叫紀錄。"""

    def __init__(
        self,
        tmp_path: Path,
        spectra_body: str = "echo spectra 9.9.9",
        payload: bytes | None = None,
    ) -> None:
        self.shim = tmp_path / "shim"
        self.bin_dir = tmp_path / "bin"
        self.home = tmp_path / "home"
        self.extra_path = tmp_path / "extra"
        self.work = tmp_path / "work"
        self.calls = tmp_path / "calls.log"
        for directory in (self.shim, self.bin_dir, self.home, self.extra_path):
            directory.mkdir()
        self.calls.touch()
        download = tmp_path / "download"
        download.write_bytes(_make_release(tmp_path, spectra_body) if payload is None else payload)
        self.sha256 = hashlib.sha256(download.read_bytes()).hexdigest()

        _write_stub(self.shim / "uname", "echo Linux")
        _write_stub(self.shim / "id", "echo 0")
        _write_stub(self.shim / "mktemp", f'mkdir "{self.work}" && echo "{self.work}"')
        # 腳本以 `curl ... -o <path>` 下載，最後一個引數就是輸出路徑。
        _write_stub(
            self.shim / "curl", f'echo "curl $*" >>"{self.calls}"\ncp "{download}" "${{@: -1}}"'
        )
        _write_stub(self.shim / "uv", f'echo "uv bin=$UV_TOOL_BIN_DIR $*" >>"{self.calls}"')
        _write_stub(self.shim / "claude", f'echo "claude $*" >>"{self.calls}"')
        real_timeout = shutil.which("timeout")
        if real_timeout:
            (self.shim / "timeout").symlink_to(real_timeout)
        else:
            (self.shim / "timeout").write_text(TIMEOUT_SHIM, encoding="utf-8")
            (self.shim / "timeout").chmod(0o755)

    def env(self, **overrides: str | None) -> dict[str, str]:
        """腳本的環境變數；覆寫值為 None 表示不設定該變數。"""
        env: dict[str, str | None] = {
            # 只留系統目錄：開發機真正的 uv / claude 不可以被呼叫到。
            "PATH": os.pathsep.join([str(self.shim), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
            "HOME": str(self.home),
            "SPECTRA_VERSION": VERSION,
            "SPECTRA_SHA256": self.sha256,
            "CLOUD_SETUP_BIN_DIR": str(self.bin_dir),
            # 預設值指向 /opt，在 cloud session 裡那是真的 claude，所以改指向暫存目錄。
            "CLOUD_SETUP_EXTRA_PATH": str(self.extra_path),
            **overrides,
        }
        return {name: value for name, value in env.items() if value is not None}

    def run(
        self, script: str | None = None, **overrides: str | None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # nosec B603
            ["/bin/bash"],
            input=SCRIPT.read_text(encoding="utf-8") if script is None else script,
            capture_output=True,
            text=True,
            timeout=30,
            env=self.env(**overrides),
            check=False,
        )

    def call_lines(self, tool: str) -> list[str]:
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.startswith(f"{tool} ")]

    def assert_failed(
        self, result: subprocess.CompletedProcess[str], warnings: dict[str, str]
    ) -> None:
        """只有 warnings 列出的項目失敗並留下對應的 [WARN]，其餘項目都裝好，且 exit 0。"""
        output = f"--- stdout\n{result.stdout}\n--- stderr\n{result.stderr}"
        assert result.returncode == 0, output
        for label, warning in warnings.items():
            assert f"[WARN] {warning}" in result.stderr, output
            assert f"[WARN] 未完整安裝：{label}\n" in result.stderr, output
            assert f"[OK] {label}" not in result.stdout + result.stderr, output
        assert "[WARN]" not in result.stdout, output

        assert (self.bin_dir / "spectra").exists() == (SPECTRA not in warnings), output
        if SPECTRA not in warnings:
            assert f"[OK] {SPECTRA}\n" in result.stdout, output
        if CLI not in warnings:
            assert f"[OK] {CLI}\n" in result.stdout, output
            assert len(self.call_lines("uv")) == 1, output
        if PLUGINS not in warnings:
            assert f"[OK] {PLUGINS}\n" in result.stdout, output
            assert "claude plugin install" in self.call_lines("claude")[-1], output

    def assert_untouched(self) -> None:
        """沒有呼叫任何安裝工具，也沒有留下檔案。"""
        assert self.calls.read_text(encoding="utf-8") == ""
        assert not list(self.bin_dir.iterdir())
        assert not self.work.exists()


class TestSetupCloudSession:
    def test_scs_st_001_installs_everything(self, tmp_path: Path) -> None:
        """SCS-ST-001: 全部成功時，三個項目都安裝到位、沒有 [WARN]，暫存目錄也清掉。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "[WARN]" not in output
        for label in (SPECTRA, CLI, PLUGINS):
            assert f"[OK] {label}\n" in result.stdout
        assert os.access(sandbox.bin_dir / "spectra", os.X_OK)
        assert f"/download/v{VERSION}/{RELEASE_NAME}.tar.gz" in sandbox.call_lines("curl")[0]
        assert sandbox.call_lines("uv") == [
            f"uv bin={sandbox.bin_dir} tool install --force "
            "yibi-stack @ git+https://github.com/heyu-ai/yibi-stack@main"
        ]
        assert sandbox.call_lines("claude") == [
            "claude plugin marketplace add heyu-ai/yibi-stack",
            "claude plugin install harness@yibi-stack --scope user",
            "claude plugin install sdd@yibi-stack --scope user",
            "claude plugin install growth@yibi-stack --scope user",
            "claude plugin install dev-cycle@yibi-stack --scope user",
            "claude plugin install methodology@yibi-stack --scope user",
        ]
        assert not sandbox.work.exists()

    def test_scs_st_002_defaults(self, tmp_path: Path) -> None:
        """SCS-ST-002: 沒有覆寫時，PATH 補上 image 目錄，所有對外呼叫共用 200 秒的總時限。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(
            sandbox.shim / "timeout", f'echo "timeout $*" >>"{sandbox.calls}"\nshift 4\nexec "$@"'
        )
        path_log = tmp_path / "path.log"
        _write_stub(sandbox.shim / "claude", f'echo "$HOME $PATH" >"{path_log}"')
        # stub 都排在 PATH 最前面，所以附加真的 image 目錄也不會呼叫到真的 claude。
        result = sandbox.run(HOME="", CLOUD_SETUP_EXTRA_PATH=None)

        assert result.returncode == 0, result.stdout + result.stderr
        home, path = path_log.read_text(encoding="utf-8").strip().split(" ", 1)
        assert home == "/root"
        assert path.endswith(":/sbin:/opt/node22/bin:/opt/claude-code/bin:/root/.local/bin")

        calls = "\n".join(sandbox.call_lines("timeout"))
        limits = [int(n) for n in re.findall(r"^timeout -v -k 5 (\d+) ", calls, re.MULTILINE)]
        assert len(limits) == 8, calls  # curl、uv、marketplace add、五個 plugin
        assert all(190 <= limit <= 200 for limit in limits), calls
        curl = re.search(r"--retry (\d+) --max-time (\d+) ", sandbox.call_lines("curl")[0])
        assert curl
        retries, max_time = int(curl[1]), int(curl[2])
        assert retries >= 1
        assert (retries + 1) * max_time < 200

    def test_scs_st_003_ref_and_plugins_overrides(self, tmp_path: Path) -> None:
        """SCS-ST-003: YIBI_STACK_REF 與 YIBI_STACK_PLUGINS 可以覆寫。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run(YIBI_STACK_REF="some-ref", YIBI_STACK_PLUGINS="sdd growth")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "[WARN]" not in result.stderr
        assert sandbox.call_lines("uv")[0].endswith("/heyu-ai/yibi-stack@some-ref")
        assert sandbox.call_lines("claude")[1:] == [
            "claude plugin install sdd@yibi-stack --scope user",
            "claude plugin install growth@yibi-stack --scope user",
        ]

    def test_scs_st_004_tools_do_not_hold_setup_stderr(self, tmp_path: Path) -> None:
        """SCS-ST-004: 安裝工具拿不到腳本原本的 stderr，殘留的子行程才不會拖住 setup log。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "uv", "if { : >&3; } 2>/dev/null; then echo fd3-open; fi")
        result = sandbox.run()

        assert "[OK] yibi-stack CLI" in result.stdout, result.stdout + result.stderr
        assert "fd3-open" not in result.stdout

    def test_scs_dt_001_checksum_mismatch_blocks_only_spectra(self, tmp_path: Path) -> None:
        """SCS-DT-001: sha256 不符時不安裝 spectra，其他項目照裝，仍 exit 0。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run(SPECTRA_SHA256="0" * 64)

        sandbox.assert_failed(result, {SPECTRA: "spectra：sha256 驗證未通過"})
        assert "同一個 release" in result.stderr
        assert len(sandbox.call_lines("claude")) == 6

    def test_scs_dt_002_download_failure(self, tmp_path: Path) -> None:
        """SCS-DT-002: 下載失敗時留下含網址的 [WARN]，仍 exit 0。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "curl", "exit 22")

        sandbox.assert_failed(
            sandbox.run(),
            {SPECTRA: "spectra：下載失敗 https://github.com/heyu-ai/openspectra/"},
        )

    def test_scs_dt_003_unrunnable_binary_not_installed(self, tmp_path: Path) -> None:
        """SCS-DT-003: checksum 正確但無法執行的 binary（例如架構不符）不會留在 PATH 上。"""
        sandbox = Sandbox(tmp_path, spectra_body="exit 126")

        sandbox.assert_failed(sandbox.run(), {SPECTRA: "spectra：binary 無法執行"})

    def test_scs_dt_004_missing_tools(self, tmp_path: Path) -> None:
        """SCS-DT-004: 沒有 uv 與 claude 時各自 [WARN] 並印出 PATH，spectra 照裝。"""
        sandbox = Sandbox(tmp_path)
        (sandbox.shim / "uv").unlink()
        (sandbox.shim / "claude").unlink()
        result = sandbox.run()

        sandbox.assert_failed(
            result,
            {CLI: "yibi-stack CLI：找不到 uv", PLUGINS: "yibi-stack plugins：找不到 claude"},
        )
        assert result.stderr.count(f"PATH={sandbox.shim}:") == 2

    def test_scs_dt_005_marketplace_failure_skips_plugins(self, tmp_path: Path) -> None:
        """SCS-DT-005: marketplace 加入失敗時不再逐一嘗試安裝 plugin。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "claude", f'echo "claude $*" >>"{sandbox.calls}"\nexit 1')

        sandbox.assert_failed(sandbox.run(), {PLUGINS: "yibi-stack plugins：無法加入 marketplace"})
        assert len(sandbox.call_lines("claude")) == 1

    def test_scs_dt_006_one_plugin_failure_continues(self, tmp_path: Path) -> None:
        """SCS-DT-006: 單一 plugin 失敗時指名該 plugin，後面的照裝，且不回報 [OK]。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(
            sandbox.shim / "claude",
            f'echo "claude $*" >>"{sandbox.calls}"\n[[ "$*" != *"sdd@yibi-stack"* ]]',
        )

        sandbox.assert_failed(sandbox.run(), {PLUGINS: "yibi-stack plugins：sdd 安裝失敗"})
        assert "methodology@yibi-stack" in sandbox.call_lines("claude")[-1]

    def test_scs_dt_007_refuses_non_linux(self, tmp_path: Path) -> None:
        """SCS-DT-007: 非 Linux 時 exit 1，且沒有呼叫任何安裝工具。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "uname", "echo Darwin")
        result = sandbox.run()

        assert result.returncode == 1
        assert "[FAIL]" in result.stderr
        sandbox.assert_untouched()

    def test_scs_dt_008_finds_uv_outside_initial_path(self, tmp_path: Path) -> None:
        """SCS-DT-008: PATH 沒有 uv 時，從 cloud image 的 ~/.local/bin 找到它。"""
        sandbox = Sandbox(tmp_path)
        local_bin = sandbox.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        (sandbox.shim / "uv").rename(local_bin / "uv")
        result = sandbox.run()

        assert "[OK] yibi-stack CLI" in result.stdout, result.stdout + result.stderr
        assert len(sandbox.call_lines("uv")) == 1

    def test_scs_dt_009_finds_claude_in_extra_path(self, tmp_path: Path) -> None:
        """SCS-DT-009: PATH 沒有 claude 時，從附加的 image 目錄找到它。"""
        sandbox = Sandbox(tmp_path)
        (sandbox.shim / "claude").rename(sandbox.extra_path / "claude")
        result = sandbox.run()

        assert "[OK] yibi-stack plugins" in result.stdout, result.stdout + result.stderr
        assert len(sandbox.call_lines("claude")) == 6

    def test_scs_dt_010_refuses_non_root(self, tmp_path: Path) -> None:
        """SCS-DT-010: Linux 但不是 root（例如自己的 Linux 電腦）時 exit 1，什麼都不動。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "id", "echo 1000")
        result = sandbox.run()

        assert result.returncode == 1
        assert "[FAIL]" in result.stderr
        sandbox.assert_untouched()

    def test_scs_dt_011_truncated_download_runs_nothing(self, tmp_path: Path) -> None:
        """SCS-DT-011: 腳本下載到一半就中斷（缺最後一行）時，不會只跑前半段。"""
        sandbox = Sandbox(tmp_path)
        lines = SCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)
        assert lines[-1].startswith("main ")
        sandbox.run(script="".join(lines[:-1]))

        sandbox.assert_untouched()

    def test_scs_dt_012_uv_install_failure(self, tmp_path: Path) -> None:
        """SCS-DT-012: 有 uv 但安裝失敗時指名 yibi-stack CLI，其他項目照裝。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "uv", "exit 2")

        sandbox.assert_failed(sandbox.run(), {CLI: "yibi-stack CLI：uv tool install 失敗"})

    def test_scs_dt_013_unwritable_bin_dir(self, tmp_path: Path) -> None:
        """SCS-DT-013: 無法寫入安裝目錄時指名該目錄（用不存在的目錄，root 也寫不進去）。"""
        sandbox = Sandbox(tmp_path)
        missing = tmp_path / "missing"

        sandbox.assert_failed(
            sandbox.run(CLOUD_SETUP_BIN_DIR=str(missing)),
            {SPECTRA: f"spectra：無法寫入 {missing}"},
        )

    def test_scs_dt_014_payload_is_not_a_tarball(self, tmp_path: Path) -> None:
        """SCS-DT-014: sha256 相符但內容不是 tar 時，留下解壓縮失敗的 [WARN]。"""
        sandbox = Sandbox(tmp_path, payload=b"not a tarball")

        sandbox.assert_failed(sandbox.run(), {SPECTRA: "spectra：解壓縮失敗"})

    @pytest.mark.parametrize(
        ("tool", "label", "warning"),
        [
            ("curl", SPECTRA, "spectra：下載失敗"),
            ("uv", CLI, "yibi-stack CLI：uv tool install 失敗"),
            ("claude", PLUGINS, "yibi-stack plugins：無法加入 marketplace"),
        ],
        ids=["curl", "uv", "claude"],
    )
    def test_scs_dt_015_stalled_item_is_abandoned(
        self, tmp_path: Path, tool: str, label: str, warning: str
    ) -> None:
        """SCS-DT-015: 任一項卡住時在總時限內放棄並指名該項目，其他兩項照裝。"""
        sandbox = Sandbox(tmp_path)
        # 先正常跑一次：macOS 第一次執行新檔案要約半秒，會吃掉其他兩項的時限。
        sandbox.run()
        (sandbox.bin_dir / "spectra").unlink()
        sandbox.calls.write_text("", encoding="utf-8")

        _write_stub(sandbox.shim / tool, "exec sleep 10")
        started = time.monotonic()
        # 時限用 2：bash 的 SECONDS 只有整秒，設 1 可能一開始就歸零。
        result = sandbox.run(CLOUD_SETUP_BUDGET_SECONDS="2", YIBI_STACK_PLUGINS="harness")
        elapsed = time.monotonic() - started

        sandbox.assert_failed(result, {label: warning})
        assert elapsed < 6

    def test_scs_dt_016_no_time_left(self, tmp_path: Path) -> None:
        """SCS-DT-016: 時限用完後不再執行新的步驟（`timeout 0` 的意思是不限時）。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run(CLOUD_SETUP_BUDGET_SECONDS="0")

        sandbox.assert_failed(
            result,
            {
                SPECTRA: "spectra：下載失敗",
                CLI: "yibi-stack CLI：uv tool install 失敗",
                PLUGINS: "yibi-stack plugins：無法加入 marketplace",
            },
        )
        sandbox.assert_untouched()

    def test_scs_dt_017_early_warning_survives_kill(self, tmp_path: Path) -> None:
        """SCS-DT-017: 一項卡住期間整支腳本被強制結束時，先前的 [WARN] 已經在 stderr。"""
        sandbox = Sandbox(tmp_path)
        (sandbox.shim / "claude").unlink()
        _write_stub(sandbox.shim / "curl", "exec sleep 10")
        # timeout 自成一個 process group，killpg 殺不到；它會在 2 秒時自己結束假的 curl。
        with subprocess.Popen(  # nosec B603
            ["/bin/bash"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            env=sandbox.env(CLOUD_SETUP_BUDGET_SECONDS="2"),
            start_new_session=True,
        ) as proc:
            assert proc.stdin and proc.stderr
            proc.stdin.write(SCRIPT.read_text(encoding="utf-8"))
            proc.stdin.close()
            first_line = proc.stderr.readline()
            still_running = proc.poll() is None
            if still_running:
                os.killpg(proc.pid, signal.SIGKILL)

        assert "[WARN] yibi-stack plugins：找不到 claude" in first_line
        assert still_running

    def test_scs_dt_018_mktemp_failure(self, tmp_path: Path) -> None:
        """SCS-DT-018: 無法建立暫存目錄時留下 [WARN]、全部略過，仍 exit 0。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "mktemp", "exit 1")
        result = sandbox.run()

        assert result.returncode == 0
        assert "[WARN] 無法建立暫存目錄" in result.stderr
        assert "[OK]" not in result.stdout + result.stderr
        sandbox.assert_untouched()

    def test_scs_dt_019_default_checksum_mismatch(self, tmp_path: Path) -> None:
        """SCS-DT-019: 沒有覆寫版本時，sha256 不符的 [WARN] 不要使用者去核對覆寫值。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run(SPECTRA_VERSION=None, SPECTRA_SHA256=None)

        sandbox.assert_failed(result, {SPECTRA: "spectra：sha256 驗證未通過"})
        assert "同一個 release" not in result.stderr

    @pytest.mark.parametrize("heading", README_HEADINGS, ids=["en", "zh-TW"])
    def test_scs_vl_001_readme_points_at_this_script(self, heading: str) -> None:
        """SCS-VL-001: README 中英兩段都要有設定步驟，與使用者照貼、指向這支腳本的指令。"""
        block = f"```bash\n{README_COMMAND}```\n"
        section = _readme_section(heading)
        assert section.count(block) == 1
        prose = section.replace(block, "")
        assert "Setup script" in prose
        assert "claude.ai/code" in prose

    def test_scs_vl_002_script_header_shows_readme_command(self) -> None:
        """SCS-VL-002: 腳本開頭的用法與 README 的指令相同。"""
        usage = "".join(f"#   {line}\n" for line in README_COMMAND.splitlines())
        assert usage in SCRIPT.read_text(encoding="utf-8")

    def test_scs_vl_003_readme_command_reports_failed_download(self, tmp_path: Path) -> None:
        """SCS-VL-003: 腳本本身下載失敗時，README 的指令留下 [WARN] 且 exit 0。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "curl", "exit 22")
        result = sandbox.run(script=README_COMMAND)

        assert result.returncode == 0
        assert "[WARN] yibi-stack setup failed" in result.stdout
