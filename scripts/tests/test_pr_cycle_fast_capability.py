"""CLICAP-* tests for pr-cycle-fast/scripts/check-cli-capability.sh。

把 issue #333 的雙向對照固化成回歸鎖：探針必須對「缺 --repo-root 的 CLI」失敗、
對「具備 --repo-root 的 CLI」通過。只驗其中一邊沒有資訊量——一個永遠 PASS 的
guard 與不存在的 guard 無法區分。

另含一條防漂移測試：SKILL.md 實際帶 --repo-root 呼叫的子指令，必須被探針的
SUBCOMMANDS 清單涵蓋。本 issue 的病根正是「文件宣告的介面」與「檢查的介面」各走各的。
"""

import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SKILL_DIR = _REPO_ROOT / "plugins" / "dev-cycle" / "skills" / "pr-cycle-fast"
_SCRIPT = _SKILL_DIR / "scripts" / "check-cli-capability.sh"
_SKILL_MD = _SKILL_DIR / "SKILL.md"
_CANONICAL = "heyu-ai/yibi-stack"
_API = f"https://api.github.com/repos/{_CANONICAL}"
_TAG = "v1.25.4"
_SHA = "7e69d8d234ac70a5340338981a8ccc53b3499557"
_RAW = f"https://raw.githubusercontent.com/{_CANONICAL}/{_SHA}"
_TAG_REF = f"{_API}/git/ref/tags/{_TAG}"
_RELEASE_COMMIT = f"{_API}/commits/tags%2F{_TAG}"
_MAIN = f"{_API}/commits/heads%2Fmain"

# v1.11.0 實測結果：這 5 個子指令缺 --repo-root，detect / auto-fix 有。
_STALE_SUBCOMMANDS = {"resume", "status", "transition", "write-manifest", "log-view"}


def _write_stub(bin_dir: Path, body: str, name: str = "pr-orchestrator") -> None:
    """Install a stand-in executable on the probe's PATH."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / name
    stub.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    stub.chmod(0o755)


def _run(bin_dir: Path) -> subprocess.CompletedProcess[str]:
    """Isolate PATH so a simulated failure never consults a real GitHub endpoint."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    executable = shutil.which("grep")
    assert executable is not None
    (bin_dir / "grep").symlink_to(executable)
    return subprocess.run(  # nosec B603
        ["/bin/bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=10,
        env={"PATH": str(bin_dir), "PROBE_FIXTURES": str(bin_dir.parent)},
    )


def _recovery_stubs(tmp_path: Path, *, tag_response: str, main_sha: str = _SHA) -> Path:
    """Emulate canonical GitHub reads and record any attempted installer calls."""
    bin_dir = tmp_path / "bin"
    for command in ("uv", "git"):
        _write_stub(
            bin_dir,
            f'printf "%s\\n" {command} >> "$PROBE_FIXTURES/calls"\nexit 1',
            command,
        )
    _write_stub(
        bin_dir,
        "url=${@: -1}\n"
        'printf "%s\\n" "$url" >> "$PROBE_FIXTURES/calls"\n'
        'case "$url" in\n'
        f'  "{_TAG_REF}") {tag_response} ;;\n'
        f'  "{_RELEASE_COMMIT}") printf "%s\\n" "{_SHA}" ;;\n'
        f'  "{_MAIN}") printf "%s\\n" "{main_sha}" ;;\n'
        f'  "{_RAW}/pyproject.toml") printf "%s" "$(< "$PROBE_FIXTURES/pyproject.toml")" ;;\n'
        f'  "{_RAW}/tasks/pr_orchestrator/cli.py") printf "%s" "$(< "$PROBE_FIXTURES/cli.py")" ;;\n'
        "  *) exit 1 ;;\n"
        "esac",
        "curl",
    )
    return bin_dir


def _normalize_continuations(text: str) -> str:
    """把反斜線續行（`\\` + 換行 + 前導空白）折成單一空格，讓跨行指令能被單行 regex 偵測。"""
    return re.sub(r"\\\n\s*", " ", text)


def _script_subcommands() -> set[str]:
    text = _SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"^SUBCOMMANDS=\(([^)]*)\)", text, re.MULTILINE)
    assert match is not None, "找不到 SUBCOMMANDS 宣告——探針結構已變，測試需同步更新"
    return set(match.group(1).split())


class TestCapabilityProbe:
    def test_clicap_dt_001_passes_when_flag_present(self, tmp_path: Path) -> None:
        """CLICAP-DT-001: 每個子指令的 --help 都含 --repo-root 時 exit 0（正向對照）"""
        bin_dir = _recovery_stubs(tmp_path, tag_response="exit 28")
        _write_stub(
            bin_dir,
            'printf "%s\\n" "  --repo-root TEXT" "  --review-head TEXT" '
            '"  Protocol: fast-ship-receipt-v1"',
        )
        result = _run(bin_dir)
        assert result.returncode == 0, result.stderr
        assert "[OK]" in result.stdout
        assert result.stderr == ""
        assert not (tmp_path / "calls").exists()
        # 鎖住成功訊息的 count（否則把 ${#SUBCOMMANDS[@]} 改錯是 equivalent mutation；mob review F5）
        assert f"{len(_script_subcommands())} 個子指令" in result.stdout

    def test_clicap_dt_002_fails_when_flag_absent(self, tmp_path: Path) -> None:
        """CLICAP-DT-002: 完全沒有 --repo-root 時 exit 2（負向對照）"""
        _write_stub(tmp_path / "bin", 'echo "  --pr INTEGER  [required]"')
        result = _run(tmp_path / "bin")
        assert result.returncode == 2
        assert "--repo-root" in result.stderr

    def test_clicap_dt_003_fails_on_v1_11_0_shape(self, tmp_path: Path) -> None:
        """CLICAP-DT-003: 重現 v1.11.0 的實際形狀（detect/auto-fix 有、其餘 5 個沒有）→ exit 2

        這是本測試最重要的一條：部分子指令具備該 flag 時，探針不得因為「抽到有的那個」
        而放行。只探一個子指令的實作會在這裡通過而在真實環境失敗。
        """
        _write_stub(
            tmp_path / "bin",
            'case "$1" in\n'
            '  detect|auto-fix) echo "  --repo-root TEXT  repo 根目錄" ;;\n'
            '  *) echo "  --pr INTEGER  [required]" ;;\n'
            "esac",
        )
        result = _run(tmp_path / "bin")
        assert result.returncode == 2
        for sub in _STALE_SUBCOMMANDS:
            assert sub in result.stderr, f"stderr 未點名缺少 flag 的子指令 {sub}"
        assert "detect" not in result.stderr.split("子指令：")[1].split("\n")[0]

    def test_clicap_dt_007_substring_lookalike_flag_does_not_pass(self, tmp_path: Path) -> None:
        """CLICAP-DT-007: 只含 `--repo-root-dir`（無 `--repo-root`）的 CLI 須 exit 2

        F1 負向 fixture：證明探針做的是整個 token 的精確比對，不是子字串——`*--repo-root*`
        glob 會把 `--repo-root-dir` 誤認為齊備而 exit 0（mob review Codex F1，lead 實測確認可達）。
        """
        _write_stub(tmp_path / "bin", 'echo "  --repo-root-dir TEXT  a different option"')
        result = _run(tmp_path / "bin")
        assert result.returncode == 2
        assert "缺少 --repo-root" in result.stderr

    def test_clicap_dt_004_exit_1_when_binary_missing(self, tmp_path: Path) -> None:
        """CLICAP-DT-004: PATH 中沒有 pr-orchestrator → exit 1（與 exit 2 區分）"""
        result = _run(tmp_path / "bin")
        assert result.returncode == 1
        assert "缺少 pr-orchestrator" in result.stderr

    def test_clicap_dt_005_help_failure_is_not_reported_as_stale(self, tmp_path: Path) -> None:
        """CLICAP-DT-005: --help 執行失敗時，訊息須指向「安裝損毀」而非「版本過舊」

        「跑不起來」與「跑得起來但缺 flag」是兩種病，導向不同修法；混為一談會把使用者
        推去做無效的升級。
        """
        _write_stub(tmp_path / "bin", 'echo "boom" >&2\nexit 3')
        result = _run(tmp_path / "bin")
        assert result.returncode == 2
        assert "安裝可能損毀" in result.stderr
        # 斷言 stale branch 的「真實」訊息不出現——原本斷言的「版本過舊」是 SKILL.md 裡的
        # prose、script 任何路徑都不印，故恆真、無鑑別力（mob review F2，test-analyzer 抓）。
        # 用 stale branch 實際會印的 `缺少 --repo-root`：刪掉 help-failure 分支的 exit 2 會讓
        # 所有子指令 fall-through 到 stale 分支印出此訊息，此斷言即翻紅、擋住 branch-collapse 突變。
        assert "缺少 --repo-root" not in result.stderr

    @pytest.mark.parametrize(
        ("variant", "missing"),
        [
            (
                "ship-check) echo \"Error: No such command 'ship-check'.\" >&2; exit 2 ;;",
                "ship-check",
            ),
            ('transition) echo "  --repo-root TEXT --review-head-old TEXT" ;;', "--review-head"),
            ('ship-check) echo "  --repo-root TEXT" ;;', "fast-ship-receipt-v1"),
        ],
    )
    def test_clicap_dt_008_refuses_unbound_ship_cli(
        self, tmp_path: Path, variant: str, missing: str
    ) -> None:
        """CLI 有舊 lifecycle 介面但不能綁定 ship SHA 時，必須指名需要升級的能力。"""
        _write_stub(
            tmp_path / "bin",
            f'case "$1" in\n{variant}\n'
            '*) printf "%s\\n" "  --repo-root TEXT --review-head TEXT" '
            '"  Protocol: fast-ship-receipt-v1" ;;\nesac',
        )
        result = _run(tmp_path / "bin")
        assert result.returncode == 2
        assert missing in result.stderr
        assert "uv tool install" not in result.stderr


class TestRecoveryAdvice:
    @pytest.mark.parametrize("supports_fast", [True, False])
    def test_clicap_dt_009_suggests_only_compatible_published_tag(
        self, tmp_path: Path, supports_fast: bool
    ) -> None:
        """An exact tag still needs the compatible CLI; never execute the installer."""
        bin_dir = _recovery_stubs(tmp_path, tag_response="printf 200")
        cli = (_REPO_ROOT / "tasks/pr_orchestrator/cli.py").read_text(encoding="utf-8")
        if not supports_fast:
            cli = cli.replace('FAST_SHIP_PROTOCOL = "fast-ship-receipt-v1"', "")
        (tmp_path / "cli.py").write_text(cli, encoding="utf-8")
        (tmp_path / "pyproject.toml").write_bytes((_REPO_ROOT / "pyproject.toml").read_bytes())
        result = _run(bin_dir)
        assert result.returncode == 1
        source_reads = [f"{_RAW}/pyproject.toml", f"{_RAW}/tasks/pr_orchestrator/cli.py"]
        calls = [_TAG_REF, _RELEASE_COMMIT, *source_reads]
        if supports_fast:
            expected = (
                f'uv tool install --force "yibi-stack @ git+https://github.com/{_CANONICAL}@{_TAG}"'
            )
            assert expected in result.stderr
            assert "安裝後必須重跑 Step 0" in result.stderr
        else:
            assert f"{_TAG} 尚未提供 Fast 所需的 CLI" in result.stderr
            assert "uv tool install" not in result.stderr
            calls.extend([_MAIN, *source_reads])
        assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == calls

    @pytest.mark.parametrize(
        "missing_capability",
        [None, "protocol", "entrypoint"],
    )
    def test_clicap_dt_010_bridges_only_compatible_main_source(
        self, tmp_path: Path, missing_capability: str | None
    ) -> None:
        """Before release, only compatible source read at the exact main SHA is offered."""
        bin_dir = _recovery_stubs(tmp_path, tag_response="printf 404")
        _write_stub(bin_dir, 'printf "%s\\n" "  --repo-root TEXT"')
        cli = (_REPO_ROOT / "tasks/pr_orchestrator/cli.py").read_text(encoding="utf-8")
        build = (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        if missing_capability == "protocol":
            cli = cli.replace('FAST_SHIP_PROTOCOL = "fast-ship-receipt-v1"', "")
        elif missing_capability == "entrypoint":
            build = build.replace('pr-orchestrator = "tasks.pr_orchestrator.cli:cli"', "")
        (tmp_path / "cli.py").write_text(cli, encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text(build, encoding="utf-8")

        result = _run(bin_dir)
        assert result.returncode == 2
        assert "缺少 --review-head" in result.stderr
        assert f"@{_TAG}" not in result.stderr
        assert "@v1.23.2" not in result.stderr
        calls = [_TAG_REF, _MAIN, f"{_RAW}/pyproject.toml"]
        if missing_capability != "entrypoint":
            calls.append(f"{_RAW}/tasks/pr_orchestrator/cli.py")
        assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == calls
        if missing_capability:
            assert "GitHub main 尚未提供 Fast 所需的 CLI" in result.stderr
            assert "uv tool install" not in result.stderr
        else:
            assert "Fast 專用的選用方案" in result.stderr
            assert f"git+https://github.com/{_CANONICAL}@{_SHA}" in result.stderr
            assert "安裝後必須重跑 Step 0" in result.stderr

    @pytest.mark.parametrize(
        ("tag_response", "diagnostic"),
        [("printf 404; exit 28", "無法查詢 GitHub tag"), ("printf 403", "HTTP 403")],
    )
    def test_clicap_dt_011_failed_tag_lookup_does_not_offer_main(
        self, tmp_path: Path, tag_response: str, diagnostic: str
    ) -> None:
        bin_dir = _recovery_stubs(tmp_path, tag_response=tag_response)
        result = _run(bin_dir)
        assert result.returncode == 1
        assert diagnostic in result.stderr
        assert "尚無相容的發布版本" not in result.stderr and "uv tool install" not in result.stderr
        assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [_TAG_REF]

    def test_clicap_dt_012_non_sha_main_response_never_becomes_install_target(
        self, tmp_path: Path
    ) -> None:
        bin_dir = _recovery_stubs(tmp_path, tag_response="printf 404", main_sha="refs/heads/main")
        result = _run(bin_dir)
        assert result.returncode == 1
        assert "未回傳完整 commit SHA" in result.stderr
        assert "uv tool install" not in result.stderr
        assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [_TAG_REF, _MAIN]

    def test_clicap_dt_013_missing_curl_is_not_a_missing_release(self, tmp_path: Path) -> None:
        bin_dir = _recovery_stubs(tmp_path, tag_response="printf 200")
        (bin_dir / "curl").unlink()
        result = _run(bin_dir)
        assert result.returncode == 1
        assert "缺少 curl" in result.stderr
        assert "尚無相容的發布版本" not in result.stderr and "uv tool install" not in result.stderr


class TestNoDrift:
    def test_clicap_df_001_skill_md_subcommands_are_all_probed(self) -> None:
        """CLICAP-DF-001: SKILL.md 中每個帶 --repo-root 的子指令都在探針清單內

        新增一個帶 --repo-root 的呼叫卻忘了加進探針，會讓探針對該子指令的缺失無感——
        正是 issue #333 的失敗形狀在未來的重演。
        """
        # 先正規化反斜線續行（`\` + 換行 + 前導空白 → 單一空格），否則 `[^\n]*` 不跨行，
        # 一個 `pr-orchestrator foo \`（換行）`--repo-root ...` 的多行呼叫會漏抓，DF-001 仍綠、
        # 而探針實際缺該子指令——正是本 guard 要防的漂移在未來的重演（mob review F4，三 voice 共識）。
        text = _normalize_continuations(_SKILL_MD.read_text(encoding="utf-8"))
        used = set(re.findall(r"pr-orchestrator ([a-z-]+)[^\n]*--repo-root", text))
        assert used, "SKILL.md 未偵測到任何 --repo-root 呼叫——正則已失效，非真的沒有"
        missing = used - _script_subcommands()
        assert not missing, f"SKILL.md 用到但探針未涵蓋的子指令：{sorted(missing)}"

    def test_clicap_df_003_continuation_normalization_exposes_crossline_call(self) -> None:
        """CLICAP-DF-003: 反斜線續行的跨行 --repo-root 呼叫，正規化後須被同一 regex 抓到

        F4 修正的正向對照：證明 `_normalize_continuations` 真的讓 DF-001 看得見跨行呼叫，
        而非只是加了個沒作用的步驟。未正規化前此字串抓不到 `newsub`。
        """
        crossline = 'pr-orchestrator newsub --pr 1 \\\n  --repo-root "$REPO_ROOT"\n'
        raw_hits = set(re.findall(r"pr-orchestrator ([a-z-]+)[^\n]*--repo-root", crossline))
        assert "newsub" not in raw_hits, "前提失效：未正規化竟已抓到，測試無鑑別力"
        norm_hits = set(
            re.findall(
                r"pr-orchestrator ([a-z-]+)[^\n]*--repo-root",
                _normalize_continuations(crossline),
            )
        )
        assert "newsub" in norm_hits, "正規化後仍抓不到跨行子指令——F4 修正無效"

    def test_clicap_df_002_probe_list_has_no_dead_entries(self) -> None:
        """CLICAP-DF-002: 探針清單不得含 SKILL.md 已不再使用的子指令（避免探針空轉）"""
        text = _SKILL_MD.read_text(encoding="utf-8")
        used = set(re.findall(r"pr-orchestrator ([a-z-]+)", text))
        dead = _script_subcommands() - used
        assert not dead, f"探針清單中 SKILL.md 已不使用的子指令：{sorted(dead)}"


@pytest.mark.parametrize("stale_sub", sorted(_STALE_SUBCOMMANDS))
def test_clicap_dt_006_each_stale_subcommand_alone_trips_probe(
    tmp_path: Path, stale_sub: str
) -> None:
    """CLICAP-DT-006: 只有單一子指令缺 flag 時仍須 exit 2（逐一形狀的正向 fixture）"""
    _write_stub(
        tmp_path / "bin",
        f'if [ "$1" = "{stale_sub}" ]; then\n'
        '  echo "  --pr INTEGER  [required]"\n'
        "else\n"
        '  echo "  --repo-root TEXT  repo 根目錄"\n'
        "fi",
    )
    result = _run(tmp_path / "bin")
    assert result.returncode == 2
    assert stale_sub in result.stderr
