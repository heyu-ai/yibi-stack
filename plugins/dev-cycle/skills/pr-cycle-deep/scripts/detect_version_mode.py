#!/usr/bin/env python3
"""detect_version_mode.py：合併前判斷要不要問使用者「這個 PR 要不要升版號」。

有些 repo 的版號檔固定為佔位值 `0.0.0`，版號在部署時才由 git tag 推導，PR 本身不改版號。
在這類 repo，pr-cycle-deep／pr-review-cycle 合併前的升版詢問每次的答案都是「不升」，只是多一輪問答。

判定的對象是一個 commit（`--rev`，預設 HEAD；合併前應傳入要合併的 PR head），以
`git ls-tree`／`git show` 讀該 commit 的內容，工作目錄裡未 commit 的改動與未追蹤的檔案
（node_modules、未追蹤的 worktree）都不算。讀取的版號檔：
  - package.json：頂層 `version`
  - pyproject.toml：`[project].version`，沒有時看 `[tool.poetry].version`
  - pubspec.yaml：頂層 `version:` 行（key 可帶引號），`+` 之後的 build number 不看。
    只用 stdlib 比對這一行，不驗證完整的 YAML 語法（腳本以裸 python3 執行，沒有 PyYAML）
沒有 version 欄位的檔案不算版號檔（例：workspace 根目錄的 package.json）。
欄位存在但型別不符（version 不是字串、package.json 根不是物件、`project`／`tool`／
`tool.poetry` 不是 table、`dynamic` 不是 list）視為格式錯誤，不當成「沒有版號」。

stdout 只印一個字：
  skip = 至少有一個版號檔，而且全部都是 0.0.0 → 不問，只確認 PR 標題的 conventional type
  ask  = 照舊詢問。下列任一情況：
         - 有任何一個版號檔不是 0.0.0
         - 根本沒有版號檔
         - 追蹤中有本腳本不讀的版號載體（Cargo.toml、go.mod、VERSION、setup.py、pom.xml 等）
         - pyproject 的 version 宣告為 dynamic
         後兩項是為了不把「真正版號放在別處、只有某個工具的 package.json 是 0.0.0」誤判成 skip
stderr 第一行是 `evaluated: <commit SHA>`，接著列出每個版號檔與讀到的版號，讓使用者看得到判定依據。

所有受支援的版號檔都先讀完並驗證格式，才依上述條件判定；任一個格式錯誤就是 exit 2，
即使另有其他版號載體或 dynamic 會讓結果是 ask。

退出碼：0 = 已判定（看 stdout）；2 = 無法判定（不是 git repo、`--rev` 不是 commit、
版號檔讀不了或格式錯誤、或腳本內部錯誤），stdout 為空、stderr 有 `[FAIL]` 行。
呼叫端遇到非 0 一律照舊詢問，不可當成 skip。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404
import sys
from pathlib import Path, PurePosixPath

PLACEHOLDER = "0.0.0"
_VERSION_FILES = {"package.json", "pyproject.toml", "pubspec.yaml"}
# 本腳本不讀、但可能才是 repo 真正版號所在的檔案。追蹤中出現任何一個就照舊詢問：
# 否則一個 0.0.0 的工具用 package.json 會讓 Rust／Go 等 repo 被誤判成 skip。
_OTHER_CARRIERS = {
    "cargo.toml",
    "go.mod",
    "version",
    "version.txt",
    "setup.py",
    "setup.cfg",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "mix.exs",
}
_OTHER_CARRIER_SUFFIXES = (".gemspec", ".csproj")
DYNAMIC = object()  # pyproject 的版號由建置工具產生（`dynamic = ["version"]`），讀不到實際值
# 頂層（行首無縮排）的 version key，可帶引號；只用 [ \t]，不可用 \s 跨行吃到下一行的值
_PUBSPEC_VERSION_LINE = re.compile(
    r"""^(?:version|"version"|'version')[ \t]*:(?P<rest>[^\r\n]*)""", re.MULTILINE
)
_PUBSPEC_TRAILING_COMMENT = re.compile(r"(?:^|[ \t]+)#.*$")
# 第 0 欄的 block key（可帶引號）；找不到 version 時用來確認文件確實是本腳本讀得懂的 block 寫法
_PUBSPEC_BLOCK_KEY = re.compile(r"""^(?:[A-Za-z_][\w.\-]*|"[^"\r\n]+"|'[^'\r\n]+')[ \t]*:""")
_PUBSPEC_VERSION_VALUE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+\-]*")
# 繼承的 GIT_DIR 等變數會蓋過 -C，讓偵測讀到別的 repo
_GIT_ENV_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")


class DetectError(RuntimeError):
    """無法判定；對應 exit 2。"""


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    for name in _GIT_ENV_VARS:
        env.pop(name, None)
    return env


def _git(cwd: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            timeout=60,
            check=False,
            env=_git_env(),
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise DetectError(f"無法執行 git {' '.join(args)}：{e}") from e
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise DetectError(f"git {' '.join(args)} 失敗（exit {proc.returncode}）：{stderr}")
    return proc.stdout


def resolve_commit(start: Path, rev: str) -> str:
    """把 rev 解析成完整的 commit SHA；不是 git repo 或不是 commit 丟 DetectError。"""
    if rev.startswith("-"):
        raise DetectError(f"--rev 不可以 '-' 開頭：{rev}")
    out = _git(start, "rev-parse", "--verify", f"{rev}^{{commit}}")
    return out.decode("ascii", errors="replace").strip()


def _tracked_files(start: Path, sha: str) -> list[str]:
    out = _git(start, "ls-tree", "-r", "-z", "--full-tree", "--name-only", sha)
    names = out.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted(p for p in names if p)


def _is_other_carrier(rel: str) -> bool:
    name = PurePosixPath(rel).name.lower()
    return name in _OTHER_CARRIERS or name.endswith(_OTHER_CARRIER_SUFFIXES)


def _require_table(container: dict[str, object], key: str, where: str) -> dict[str, object] | None:
    if key not in container:
        return None
    value = container[key]
    if not isinstance(value, dict):
        raise DetectError(f"{where} 不是 table（實際為 {type(value).__name__}）")
    return value


def _optional_str(container: dict[str, object] | None, key: str, where: str) -> str | None:
    if container is None or key not in container:
        return None
    value = container[key]
    if not isinstance(value, str):
        raise DetectError(f"{where} 不是字串（實際為 {type(value).__name__}）")
    return value


def _read_package_json(rel: str, text: str) -> str | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise DetectError(f"{rel} 不是合法的 JSON：{e}") from e
    if not isinstance(data, dict):
        raise DetectError(f"{rel} 的根不是物件（實際為 {type(data).__name__}）")
    return _optional_str(data, "version", f"{rel} 的 version")


def _read_pyproject(rel: str, text: str) -> object:
    try:
        import tomllib
    except ImportError as e:  # Python < 3.11
        raise DetectError(
            f"需要 Python 3.11 以上才能讀 {rel}，請改用 3.11 以上的 python3 執行"
        ) from e
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise DetectError(f"{rel} 不是合法的 TOML：{e}") from e
    project = _require_table(data, "project", f"{rel} 的 [project]")
    tool = _require_table(data, "tool", f"{rel} 的 [tool]")
    poetry = _require_table(tool, "poetry", f"{rel} 的 [tool.poetry]") if tool else None
    project_version = _optional_str(project, "version", f"{rel} 的 [project].version")
    poetry_version = _optional_str(poetry, "version", f"{rel} 的 [tool.poetry].version")
    if project is not None and "dynamic" in project:
        dynamic = project["dynamic"]
        if not isinstance(dynamic, list):
            raise DetectError(
                f"{rel} 的 [project].dynamic 不是 list（實際為 {type(dynamic).__name__}）"
            )
        if "version" in dynamic:
            return DYNAMIC
    return project_version if project_version is not None else poetry_version


def _read_pubspec(rel: str, text: str) -> str | None:
    text = text.removeprefix("\ufeff")
    matches = list(_PUBSPEC_VERSION_LINE.finditer(text))
    if not matches:
        # 縮排的 root、flow mapping 等寫法讀不到頂層 version，不能當成沒有版號
        # （會讓真版號被略過而錯判 skip）
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "%")) or stripped == "---":
                continue
            if not _PUBSPEC_BLOCK_KEY.match(line):
                raise DetectError(
                    f"{rel} 不是第 0 欄 block 寫法的 mapping，無法確認有沒有 version：{line!r}"
                )
            break
        return None
    if len(matches) > 1:
        raise DetectError(f"{rel} 有 {len(matches)} 行頂層 version，無法判定")
    value = _PUBSPEC_TRAILING_COMMENT.sub("", matches[0].group("rest")).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    if not _PUBSPEC_VERSION_VALUE.fullmatch(value):
        raise DetectError(f"{rel} 的頂層 version 讀不出合法的版號：{matches[0].group(0)!r}")
    return value.split("+", 1)[0]


def _read_version(rel: str, raw: bytes) -> object:
    """回傳版號字串；沒有 version 欄位回 None；pyproject 宣告 dynamic 回 DYNAMIC；
    讀不了或格式錯誤丟 DetectError。"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise DetectError(f"{rel} 不是 UTF-8：{e}") from e
    name = PurePosixPath(rel).name
    if name == "package.json":
        return _read_package_json(rel, text)
    if name == "pyproject.toml":
        return _read_pyproject(rel, text)
    return _read_pubspec(rel, text)


def detect(start: Path, sha: str) -> tuple[str, list[str]]:
    """回傳 (skip|ask, 說明行)。start 可以是 repo 內任何目錄；sha 是 resolve_commit 的結果。"""
    tracked = _tracked_files(start, sha)
    # 先讀完並驗證全部版號檔，格式錯誤一律 exit 2，不因其他條件提早回 ask 而被跳過
    versions: list[tuple[str, object]] = [
        (rel, _read_version(rel, _git(start, "show", f"{sha}:{rel}")))
        for rel in tracked
        if PurePosixPath(rel).name in _VERSION_FILES
    ]
    found = [(rel, v) for rel, v in versions if isinstance(v, str)]
    lines = [f"{rel}: {version}" for rel, version in found]

    others = [rel for rel in tracked if _is_other_carrier(rel)]
    dynamic = [rel for rel, v in versions if v is DYNAMIC]
    if others or dynamic:
        lines += [f"{rel}: 本腳本不讀這類版號檔，無法確認版號是否在部署時推導" for rel in others]
        lines += [f"{rel}: version 宣告為 dynamic，由建置工具產生" for rel in dynamic]
        lines.append("有無法判讀的版號檔：照舊詢問要不要升版")
        return "ask", lines
    if not found:
        return "ask", ["找不到含 version 欄位、且受 git 追蹤的版號檔，無法判定，照舊詢問"]
    if all(version == PLACEHOLDER for _rel, version in found):
        lines.append(f"全部版號檔都是 {PLACEHOLDER}：版號在部署時推導，PR 不改版號")
        return "skip", lines
    lines.append(f"有版號檔不是 {PLACEHOLDER}：照舊詢問要不要升版")
    return "ask", lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="判斷合併前要不要詢問升版號")
    parser.add_argument("--repo-root", default=".", help="repo 內的目錄（預設為目前目錄）")
    parser.add_argument(
        "--rev", default="HEAD", help="要判定的 commit（預設 HEAD；合併前傳入要合併的 PR head）"
    )
    args = parser.parse_args(argv)
    start = Path(args.repo_root)
    try:
        sha = resolve_commit(start, args.rev)
        print(f"evaluated: {sha}", file=sys.stderr)
        mode, lines = detect(start, sha)
    except DetectError as e:
        print(f"[FAIL] {e}；無法判定，照舊詢問", file=sys.stderr)
        return 2
    except Exception as e:  # 最後防線：任何未預期的錯誤也要守住 exit 2 契約，不可變成 exit 1
        print(f"[FAIL] 內部錯誤：{type(e).__name__}: {e}；無法判定，照舊詢問", file=sys.stderr)
        return 2
    for line in lines:
        print(line, file=sys.stderr)
    print(mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
