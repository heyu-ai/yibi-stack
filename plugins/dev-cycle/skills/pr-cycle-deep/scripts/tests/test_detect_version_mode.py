"""detect_version_mode.py 的行為測試：判斷合併前要不要問使用者升版號。

背景：有些 repo 的版號檔固定為佔位值 `0.0.0`，版號在部署時由 git tag 推導，PR 不改版號。
pr-cycle-deep／pr-review-cycle 合併前一律詢問要不要升版，在這類 repo 每個 PR 都多一次無意義的問答。

每個測試建一個拋棄式 git repo，放入該情境需要的檔案（版號檔、其他版號載體或 README）並 commit，
再從外部以 subprocess 執行腳本。腳本讀的是指定 commit（預設 HEAD）的內容，不是工作目錄。
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "detect_version_mode.py"

# 繼承的 GIT_DIR 等變數會蓋過 -C，讓 fixture 指令打到別的 repo
_GIT_ENV_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for name in _GIT_ENV_VARS:
        env.pop(name, None)
    return env


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(  # nosec B603 B607
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env=_clean_env(),
    )
    return proc.stdout


def _write(repo: Path, rel: str, body: str | bytes) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, bytes):
        p.write_bytes(body)
    else:
        p.write_text(body, encoding="utf-8")


def _commit(repo: Path, files: dict[str, str | bytes], message: str = "fixture") -> str:
    for rel, body in files.items():
        _write(repo, rel, body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


def _repo(
    tmp_path: Path,
    files: dict[str, str | bytes],
    untracked: dict[str, str] | None = None,
    name: str = "repo",
) -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, files)
    for rel, body in (untracked or {}).items():
        _write(repo, rel, body)
    return repo


def _run(
    repo: Path, *extra: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), "--repo-root", str(repo), *extra],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env=env if env is not None else _clean_env(),
    )


def _assert_exit_2(proc: subprocess.CompletedProcess[str]) -> None:
    assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
    assert proc.stdout == ""
    assert "[FAIL]" in proc.stderr


def _pkg(version: object = None) -> str:
    body: dict[str, object] = {"name": "x", "private": True}
    if version is not None:
        body["version"] = version
    return json.dumps(body)


def _pyproject(version: str) -> str:
    return f'[project]\nname = "x"\nversion = "{version}"\n'


def test_all_placeholder_versions_skip_the_question(tmp_path: Path) -> None:
    # 與 yibi-story-engine 相同的形狀：三個元件的版號檔都是 0.0.0。
    # stderr 列出每個檔案與版號是 accepted risk 的緩解措施，逐一鎖住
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
    for line in (
        "engine/pyproject.toml: 0.0.0",
        "studio/package.json: 0.0.0",
        "lab-web/package.json: 0.0.0",
    ):
        assert line in proc.stderr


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
    assert "web/package.json: 2.3.4" in proc.stderr


def test_no_version_file_keeps_asking(tmp_path: Path) -> None:
    # 沒有任何版號檔（也沒有其他版號載體）時無法判定，照舊詢問
    repo = _repo(tmp_path, {"README.md": "# x\n"})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "找不到含 version 欄位" in proc.stderr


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


def test_poetry_real_version_keeps_asking(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": '[tool.poetry]\nname = "x"\nversion = "1.2.3"\n',
            "web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pyproject.toml: 1.2.3" in proc.stderr


def test_poetry_placeholder_skips(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pyproject.toml": '[tool.poetry]\nname = "x"\nversion = "0.0.0"\n'})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"
    assert "pyproject.toml: 0.0.0" in proc.stderr


def test_pubspec_real_version_keeps_asking(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "mobile/pubspec.yaml": "name: app\nversion: 1.4.0+12\n",
            "web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "mobile/pubspec.yaml: 1.4.0" in proc.stderr


def test_pubspec_placeholder_with_build_number_skips(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pubspec.yaml": "name: app\nversion: 0.0.0+1\n"})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_pubspec_quoted_key_is_read(tmp_path: Path) -> None:
    # 帶引號的 key 也是合法 YAML；漏讀會讓真版號被忽略、判定變成 skip
    repo = _repo(
        tmp_path,
        {"pubspec.yaml": '"version": "1.4.0"\n', "web/package.json": _pkg("0.0.0")},
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pubspec.yaml: 1.4.0" in proc.stderr


def test_pubspec_with_bom_is_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pubspec.yaml": "\ufeffversion: 1.0.0\nname: app\n"})
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pubspec.yaml: 1.0.0" in proc.stderr


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('name: app\nversion: ""\n', id="empty-string"),
        pytest.param("version:\nenvironment:\n  sdk: '>=3.0.0'\n", id="value-on-next-line"),
        pytest.param("version: 1.0.0\nversion: 0.0.0\n", id="duplicate-key"),
        # 版號不在第 0 欄的 block key：讀不到就不能當成沒有版號，否則真版號被略過、判定變成 skip
        pytest.param("  name: app\n  version: 1.2.3\n", id="indented-root"),
        pytest.param("{name: app, version: 1.2.3}\n", id="flow-mapping"),
        pytest.param("--- {name: app,\n  version: 1.2.3}\n", id="doc-marker-flow"),
    ],
)
def test_malformed_pubspec_version_exits_2(tmp_path: Path, body: str) -> None:
    repo = _repo(tmp_path, {"pubspec.yaml": body, "web/package.json": _pkg("0.0.0")})
    _assert_exit_2(_run(repo))


def test_pubspec_block_without_version_is_not_counted(tmp_path: Path) -> None:
    # 一般的 block 寫法、只是沒有 version：不算版號檔，不可誤判成格式錯誤
    repo = _repo(
        tmp_path,
        {
            "pubspec.yaml": "# app\n---\nname: app\nenvironment:\n  sdk: '>=3.0.0'\n",
            "web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_pubspec_after_directive_and_marker_is_read(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "pubspec.yaml": "%YAML 1.2\n# c\n---\nname: app\nversion: 1.2.3\n",
            "web/package.json": _pkg("0.0.0"),
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pubspec.yaml: 1.2.3" in proc.stderr


def test_unexpected_internal_error_exits_2(tmp_path: Path) -> None:
    # 極深巢狀讓 json.loads 丟 RecursionError（不是 JSONDecodeError），
    # 只靠 main() 的最後防線維持 exit 2
    deep = '{"a":' * 200000 + "1" + "}" * 200000
    repo = _repo(tmp_path, {"package.json": deep})
    proc = _run(repo)
    _assert_exit_2(proc)
    assert "內部錯誤" in proc.stderr


def test_project_version_takes_precedence_over_poetry(tmp_path: Path) -> None:
    # Poetry 2 常同時設兩個 table；[tool.poetry] 的舊 0.0.0 不可蓋掉 [project] 的真版號
    repo = _repo(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "x"\nversion = "1.2.3"\n\n[tool.poetry]\nversion = "0.0.0"\n'
            )
        },
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "pyproject.toml: 1.2.3" in proc.stderr


def test_unparseable_version_file_exits_2(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"package.json": "{not json"})
    proc = _run(repo)
    _assert_exit_2(proc)
    assert "package.json" in proc.stderr


@pytest.mark.parametrize(
    ("rel", "body"),
    [
        pytest.param("pyproject.toml", 'tool = "x"\n', id="tool-not-table"),
        pytest.param("pyproject.toml", 'project = "x"\n', id="project-not-table"),
        pytest.param("pyproject.toml", '[tool]\npoetry = "x"\n', id="poetry-not-table"),
        pytest.param(
            "pyproject.toml", '[project]\nname = "x"\ndynamic = 5\n', id="dynamic-not-list"
        ),
        pytest.param("pyproject.toml", "[project\nversion =", id="toml-syntax-error"),
        pytest.param(
            "pyproject.toml", '[project]\nname = "x"\nversion = 1\n', id="pyproject-version-int"
        ),
        pytest.param("pyproject.toml", "[tool.poetry]\nversion = 1\n", id="poetry-version-int"),
        pytest.param("package.json", b"\xff\xfe", id="package-json-not-utf8"),
        pytest.param("package.json", "[1, 2]", id="package-json-root-list"),
        pytest.param("package.json", '{"version": 1}', id="package-json-version-int"),
        pytest.param("package.json", '{"version": null}', id="package-json-version-null"),
    ],
)
def test_malformed_version_file_exits_2(tmp_path: Path, rel: str, body: str | bytes) -> None:
    # 型別不符不可當成「沒有版號」：否則同 repo 另一個 0.0.0 的版號檔會讓判定變成 skip
    repo = _repo(tmp_path, {rel: body, "w/package.json": _pkg("0.0.0")})
    proc = _run(repo)
    _assert_exit_2(proc)
    assert rel in proc.stderr


def test_malformed_version_file_is_validated_even_with_other_carrier(tmp_path: Path) -> None:
    # 有其他版號載體時也要先驗證全部版號檔，不可提早回 ask 而跳過格式錯誤
    repo = _repo(tmp_path, {"Cargo.toml": 'version = "1.2.3"\n', "package.json": "{not json"})
    _assert_exit_2(_run(repo))


def test_malformed_version_file_is_validated_even_with_dynamic(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "a/pyproject.toml": '[project]\nname = "x"\ndynamic = ["version"]\n',
            "b/pyproject.toml": 'tool = "x"\n',
        },
    )
    _assert_exit_2(_run(repo))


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
        "version.txt",
        "setup.py",
        "setup.cfg",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "mix.exs",
        "x.gemspec",
        "src/App/App.csproj",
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
    _assert_exit_2(_run(tmp_path))


def test_uncommitted_edit_does_not_change_result(tmp_path: Path) -> None:
    # 判定綁定 commit：工作目錄裡未 commit 的改動不影響要合併的內容
    repo = _repo(tmp_path, {"package.json": _pkg("0.0.0")})
    _write(repo, "package.json", _pkg("1.2.3"))
    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"


def test_rev_evaluates_that_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"package.json": _pkg("1.2.3")})
    old = _git(repo, "rev-parse", "HEAD").strip()
    head = _commit(repo, {"package.json": _pkg("0.0.0")}, "placeholder")

    proc = _run(repo, "--rev", old)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert f"evaluated: {old}" in proc.stderr

    proc = _run(repo)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "skip"
    assert f"evaluated: {head}" in proc.stderr


@pytest.mark.parametrize("rev", ["no-such-rev", "--output=/dev/null"])
def test_bad_rev_exits_2(tmp_path: Path, rev: str) -> None:
    repo = _repo(tmp_path, {"package.json": _pkg("0.0.0")})
    _assert_exit_2(_run(repo, f"--rev={rev}"))


def test_inherited_git_dir_does_not_redirect_detection(tmp_path: Path) -> None:
    # 呼叫端環境的 GIT_DIR 指向全是 0.0.0 的 decoy repo 時，仍要判定 --repo-root 指定的 repo
    decoy = _repo(tmp_path, {"package.json": _pkg("0.0.0")}, name="decoy")
    real = _repo(tmp_path, {"package.json": _pkg("1.2.3")}, name="real")
    env = {**_clean_env(), "GIT_DIR": str(decoy / ".git"), "GIT_WORK_TREE": str(decoy)}
    proc = _run(real, env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ask"
    assert "package.json: 1.2.3" in proc.stderr
