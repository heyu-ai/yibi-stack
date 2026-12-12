"""detect_version_mode.py 的行為測試：判斷合併前要不要問使用者升版號。

背景：有些 repo 的版號檔固定為佔位值 `0.0.0`，版號在部署時由 git tag 推導，PR 不改版號。
pr-cycle-deep／pr-review-cycle 合併前一律詢問要不要升版，在這類 repo 每個 PR 都多一次無意義的問答。

每個測試建一個拋棄式 git repo，只放版號檔，從外部以 subprocess 執行腳本。
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "detect_version_mode.py"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )


def _repo(tmp_path: Path, files: dict[str, str], untracked: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for rel, body in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    if files:
        _git(repo, "add", "--", *files)
    for rel, body in (untracked or {}).items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return repo


def _run(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), "--repo-root", str(repo)],
        capture_output=True,
        text=True,
        check=False,
    )


def _pkg(version: str | None) -> str:
    body: dict[str, object] = {"name": "x", "private": True}
    if version is not None:
        body["version"] = version
    return json.dumps(body)


def _pyproject(version: str) -> str:
    return f'[project]\nname = "x"\nversion = "{version}"\n'


def test_all_placeholder_versions_skip_the_question(tmp_path: Path) -> None:
    # 與 yibi-story-engine 相同的形狀：三個元件的版號檔都是 0.0.0
    repo = _repo(
        tmp_path,
        {
            "engine/pyproject.toml": _pyproject("0.0.0"),
            "studio/package.json": _pkg("0.0.0"),
            "lab-web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"
    assert "engine/pyproject.toml" in proc.stderr


def test_real_version_keeps_asking(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pyproject.toml": _pyproject("1.25.5")})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"


def test_one_real_version_among_placeholders_keeps_asking(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {"engine/pyproject.toml": _pyproject("0.0.0"), "web/package.json": _pkg("2.3.4")},
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "web/package.json" in proc.stderr


def test_no_version_file_keeps_asking(tmp_path: Path) -> None:
    # Go 專案的版號只在 git tag，沒有版號檔，無法判定就照舊詢問
    repo = _repo(tmp_path, {"go.mod": "module example.com/x\n"})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"


def test_file_without_version_field_is_not_counted(tmp_path: Path) -> None:
    # workspace 根目錄的 package.json 常常沒有 version，不算版號檔
    repo = _repo(
        tmp_path,
        {"package.json": _pkg(None), "packages/a/package.json": _pkg("0.0.0")},
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_only_versionless_files_keep_asking(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"package.json": _pkg(None)})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"


def test_untracked_version_file_is_ignored(tmp_path: Path) -> None:
    # node_modules、未追蹤的 worktree 等不進 git 的檔案不可影響判定
    repo = _repo(
        tmp_path,
        {"package.json": _pkg("0.0.0")},
        untracked={"node_modules/dep/package.json": _pkg("4.1.0")},
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_poetry_and_pubspec_versions_are_read(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "api/pyproject.toml": '[tool.poetry]\nname = "x"\nversion = "0.0.0"\n',
            "mobile/pubspec.yaml": "name: app\nversion: 1.4.0+12\n",
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "mobile/pubspec.yaml" in proc.stderr


def test_pubspec_placeholder_with_build_number_skips(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pubspec.yaml": "name: app\nversion: 0.0.0+1\n"})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_unparseable_version_file_exits_2(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"package.json": "{not json"})
    proc = _run(repo)
    assert proc.returncode == 2
    assert proc.stdout.strip() == ""
    assert "package.json" in proc.stderr


def test_subdirectory_start_scans_whole_repo(tmp_path: Path) -> None:
    # 從元件子目錄呼叫時，其他元件的真版號仍要算進去
    repo = _repo(
        tmp_path,
        {"engine/pyproject.toml": _pyproject("0.0.0"), "web/package.json": _pkg("2.3.4")},
    )
    proc = _run(repo / "engine")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"


@pytest.mark.parametrize(
    "carrier",
    [
        "Cargo.toml",
        "crates/cli/Cargo.toml",
        "go.mod",
        "VERSION",
        "setup.py",
        "setup.cfg",
        "pom.xml",
        "build.gradle.kts",
        "x.gemspec",
    ],
)
def test_unrecognized_version_carrier_keeps_asking(tmp_path: Path, carrier: str) -> None:
    # 真正的版號放在腳本不讀的檔案時，一個 0.0.0 的工具用 package.json 不可讓判定變成 skip
    repo = _repo(tmp_path, {carrier: "version = 1.2.3\n", "tools/package.json": _pkg("0.0.0")})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert carrier in proc.stderr


def test_dynamic_pyproject_version_keeps_asking(tmp_path: Path) -> None:
    # 版號由建置工具從 git tag 等來源產生，讀不到實際值，不可忽略後判定 skip
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "x"\ndynamic = ["version"]\n',
            "web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pyproject.toml" in proc.stderr


def test_not_a_git_repo_exits_2(tmp_path: Path) -> None:
    proc = _run(tmp_path)
    assert proc.returncode == 2
    assert proc.stdout.strip() == ""
    assert "[FAIL]" in proc.stderr
