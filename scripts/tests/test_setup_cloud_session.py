"""scripts/setup_cloud_session.sh 的行為測試。

這支腳本由 Claude Code cloud session 的 setup script 以 root 執行，有三個承諾：

- 單項失敗不影響其他項目，且一律 exit 0（非零結束可能讓 session 無法啟動）。
- 失敗要留下指名該項目的 [WARN]，不能靜默。
- sha256 不符的 spectra 不會被安裝。

測法：PATH 注入假的 uname / curl / uv / claude，真的執行整支腳本。sha256sum、tar、install 用
系統的真品，checksum 驗證因此是真的在跑。
"""

import hashlib
import os
import subprocess  # nosec B404
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "setup_cloud_session.sh"
VERSION = "9.9.9"
RELEASE_NAME = f"spectra-v{VERSION}-x86_64-unknown-linux-musl"


def _write_stub(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _make_release(tmp_path: Path, spectra_body: str = "echo spectra 9.9.9") -> Path:
    """做一個與 OpenSpectra release 同結構的 tarball。"""
    release_dir = tmp_path / "release" / RELEASE_NAME
    release_dir.mkdir(parents=True)
    _write_stub(release_dir / "spectra", spectra_body)
    tarball = tmp_path / "release.tar.gz"
    with tarfile.open(tarball, "w:gz") as tar:
        tar.add(release_dir, arcname=RELEASE_NAME)
    return tarball


class Sandbox:
    """隔離的執行環境：假工具、假 HOME、可檢查的安裝目錄與呼叫紀錄。"""

    def __init__(self, tmp_path: Path, spectra_body: str = "echo spectra 9.9.9") -> None:
        self.shim = tmp_path / "shim"
        self.bin_dir = tmp_path / "bin"
        self.home = tmp_path / "home"
        self.calls = tmp_path / "calls.log"
        for directory in (self.shim, self.bin_dir, self.home):
            directory.mkdir()
        self.calls.touch()
        tarball = _make_release(tmp_path, spectra_body)
        self.sha256 = hashlib.sha256(tarball.read_bytes()).hexdigest()

        _write_stub(self.shim / "uname", "echo Linux")
        # 腳本以 `curl ... -o <path>` 下載，最後一個引數就是輸出路徑。
        _write_stub(
            self.shim / "curl", f'echo "curl $*" >>"{self.calls}"\ncp "{tarball}" "${{@: -1}}"'
        )
        _write_stub(self.shim / "uv", f'echo "uv bin=$UV_TOOL_BIN_DIR $*" >>"{self.calls}"')
        _write_stub(self.shim / "claude", f'echo "claude $*" >>"{self.calls}"')

    def run(self, **overrides: str) -> subprocess.CompletedProcess[str]:
        env = {
            # 只留系統目錄：開發機真正的 uv / claude 不可以被呼叫到。
            "PATH": os.pathsep.join([str(self.shim), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
            "HOME": str(self.home),
            "SPECTRA_VERSION": VERSION,
            "SPECTRA_SHA256": self.sha256,
            "CLOUD_SETUP_BIN_DIR": str(self.bin_dir),
            **overrides,
        }
        return subprocess.run(  # nosec B603
            ["/bin/bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            check=False,
        )

    def call_lines(self, tool: str) -> list[str]:
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.startswith(f"{tool} ")]


class TestSetupCloudSession:
    def test_scs_st_001_installs_everything(self, tmp_path: Path) -> None:
        """SCS-ST-001: 全部成功時，三個項目都安裝到位且沒有 [WARN]。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "[WARN]" not in output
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

    def test_scs_dt_001_checksum_mismatch_blocks_only_spectra(self, tmp_path: Path) -> None:
        """SCS-DT-001: sha256 不符時不安裝 spectra，其他項目照裝，仍 exit 0。"""
        sandbox = Sandbox(tmp_path)
        result = sandbox.run(SPECTRA_SHA256="0" * 64)

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert not (sandbox.bin_dir / "spectra").exists()
        assert "[WARN] spectra：sha256 驗證未通過" in output
        assert sandbox.call_lines("uv")
        assert len(sandbox.call_lines("claude")) == 6

    def test_scs_dt_002_download_failure(self, tmp_path: Path) -> None:
        """SCS-DT-002: 下載失敗時留下含網址的 [WARN]，仍 exit 0。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "curl", "exit 22")
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert not (sandbox.bin_dir / "spectra").exists()
        assert "[WARN] spectra：下載失敗 https://github.com/heyu-ai/openspectra/" in output

    def test_scs_dt_003_unrunnable_binary_not_installed(self, tmp_path: Path) -> None:
        """SCS-DT-003: checksum 正確但無法執行的 binary（例如架構不符）不會留在 PATH 上。"""
        sandbox = Sandbox(tmp_path, spectra_body="exit 126")
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert not (sandbox.bin_dir / "spectra").exists()
        assert "[WARN] spectra：binary 無法執行" in output

    def test_scs_dt_004_missing_tools(self, tmp_path: Path) -> None:
        """SCS-DT-004: 沒有 uv 與 claude 時各自 [WARN]，spectra 照裝。"""
        sandbox = Sandbox(tmp_path)
        (sandbox.shim / "uv").unlink()
        (sandbox.shim / "claude").unlink()
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "[WARN] yibi-stack CLI：找不到 uv" in output
        assert "[WARN] yibi-stack plugins：找不到 claude" in output
        assert (sandbox.bin_dir / "spectra").exists()

    def test_scs_dt_005_marketplace_failure_skips_plugins(self, tmp_path: Path) -> None:
        """SCS-DT-005: marketplace 加入失敗時不再逐一嘗試安裝 plugin。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "claude", f'echo "claude $*" >>"{sandbox.calls}"\nexit 1')
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "[WARN] yibi-stack plugins：無法加入 marketplace" in output
        assert len(sandbox.call_lines("claude")) == 1

    def test_scs_dt_006_one_plugin_failure_continues(self, tmp_path: Path) -> None:
        """SCS-DT-006: 單一 plugin 失敗時指名該 plugin，後面的照裝，且不回報 [OK]。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(
            sandbox.shim / "claude",
            f'echo "claude $*" >>"{sandbox.calls}"\n[[ "$*" != *"sdd@yibi-stack"* ]]',
        )
        result = sandbox.run()

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "[WARN] yibi-stack plugins：sdd 安裝失敗" in output
        assert "methodology@yibi-stack" in sandbox.call_lines("claude")[-1]
        assert "[OK] yibi-stack plugins" not in output

    def test_scs_dt_007_refuses_non_linux(self, tmp_path: Path) -> None:
        """SCS-DT-007: 非 Linux 時 exit 1，且沒有呼叫任何安裝工具。"""
        sandbox = Sandbox(tmp_path)
        _write_stub(sandbox.shim / "uname", "echo Darwin")
        result = sandbox.run()

        assert result.returncode == 1
        assert "[FAIL]" in result.stderr
        assert sandbox.calls.read_text(encoding="utf-8") == ""

    def test_scs_dt_008_finds_uv_outside_initial_path(self, tmp_path: Path) -> None:
        """SCS-DT-008: PATH 沒有 uv 時，從 cloud image 的 ~/.local/bin 找到它。"""
        sandbox = Sandbox(tmp_path)
        local_bin = sandbox.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        (sandbox.shim / "uv").rename(local_bin / "uv")
        result = sandbox.run()

        assert "[OK] yibi-stack CLI" in result.stdout, result.stdout + result.stderr
        assert len(sandbox.call_lines("uv")) == 1

    def test_scs_vl_001_readme_points_at_this_script(self) -> None:
        """SCS-VL-001: README 中英兩段都要有使用者照貼的指令，且指向這支腳本。"""
        command = (
            "curl -fsSL --retry 3 https://raw.githubusercontent.com/heyu-ai/yibi-stack/main/"
            f"{SCRIPT.relative_to(REPO_ROOT)} | bash || true"
        )
        lines = (REPO_ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        assert lines.count(command) == 2
        assert command in SCRIPT.read_text(encoding="utf-8")
