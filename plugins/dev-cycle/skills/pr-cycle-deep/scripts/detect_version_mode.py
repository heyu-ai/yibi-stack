#!/usr/bin/env python3
"""detect_version_mode.py：合併前判斷要不要問使用者「這個 PR 要不要升版號」。

有些 repo 的版號檔固定為佔位值 `0.0.0`，版號在部署時才由 git tag 推導，PR 本身不改版號。
在這類 repo，pr-cycle-deep／pr-review-cycle 合併前的升版詢問每次的答案都是「不升」，只是多一輪問答。

判定只看 git 追蹤中的版號檔（node_modules、未追蹤的 worktree 不算）：
  - package.json：頂層 `version`
  - pyproject.toml：`[project].version`，沒有時看 `[tool.poetry].version`
  - pubspec.yaml：`version:` 行，`+` 之後的 build number 不看
沒有 version 欄位的檔案不算版號檔（例：workspace 根目錄的 package.json）。

stdout 只印一個字：
  skip = 至少有一個版號檔，而且全部都是 0.0.0 → 不問，只確認 PR 標題的 conventional type
  ask  = 照舊詢問。下列任一情況：
         - 有任何一個版號檔不是 0.0.0
         - 根本沒有版號檔
         - 追蹤中有本腳本不讀的版號載體（Cargo.toml、go.mod、VERSION、setup.py、pom.xml 等）
         - pyproject 的 version 宣告為 dynamic
         後兩項是為了不把「真正版號放在別處、只有某個工具的 package.json 是 0.0.0」誤判成 skip
stderr 列出每個版號檔與讀到的版號，讓使用者看得到判定依據。

退出碼：0 = 已判定（看 stdout）；2 = 無法判定（不是 git repo、版號檔讀不了或格式錯誤），
stdout 為空。呼叫端遇到非 0 一律照舊詢問，不可當成 skip。
"""

from __future__ import annotations

import argparse
import json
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
_PUBSPEC_VERSION = re.compile(r"^version:\s*['\"]?([^\s'\"#]+)", re.MULTILINE)


class DetectError(RuntimeError):
    """無法判定；對應 exit 2。"""


def _git(cwd: Path, *args: str) -> str:
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise DetectError(f"無法執行 git {' '.join(args)}：{e}") from e
    if proc.returncode != 0:
        raise DetectError(
            f"git {' '.join(args)} 失敗（exit {proc.returncode}）：{proc.stderr.strip()}"
        )
    return proc.stdout


def _tracked_files(root: Path) -> list[str]:
    return sorted(p for p in _git(root, "ls-files", "-z").split("\0") if p)


def _is_other_carrier(rel: str) -> bool:
    name = PurePosixPath(rel).name.lower()
    return name in _OTHER_CARRIERS or name.endswith(_OTHER_CARRIER_SUFFIXES)


def _read_version(path: Path) -> object:
    """回傳版號字串；沒有 version 欄位回 None；pyproject 宣告 dynamic 回 DYNAMIC；
    讀不了或格式錯誤丟 DetectError。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise DetectError(f"無法讀取 {path}：{e}") from e
    name = path.name
    if name == "package.json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise DetectError(f"{path} 不是合法的 JSON：{e}") from e
        version = data.get("version") if isinstance(data, dict) else None
        return version if isinstance(version, str) else None
    if name == "pyproject.toml":
        try:
            import tomllib
        except ImportError as e:  # Python < 3.11
            raise DetectError(f"需要 Python 3.11 以上才能讀 {path}") from e
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise DetectError(f"{path} 不是合法的 TOML：{e}") from e
        project = data.get("project")
        if isinstance(project, dict) and "version" in (project.get("dynamic") or []):
            return DYNAMIC
        for section in (project, data.get("tool", {}).get("poetry")):
            if isinstance(section, dict) and isinstance(section.get("version"), str):
                return section["version"]
        return None
    match = _PUBSPEC_VERSION.search(text)
    return match.group(1).split("+", 1)[0] if match else None


def detect(start: Path) -> tuple[str, list[str]]:
    """回傳 (skip|ask, 說明行)。start 可以是 repo 內任何目錄，一律從 repo 根目錄掃描。"""
    root = Path(_git(start, "rev-parse", "--show-toplevel").strip())
    tracked = _tracked_files(root)
    others = [rel for rel in tracked if _is_other_carrier(rel)]
    if others:
        return "ask", [
            f"{rel}: 本腳本不讀這類版號檔，無法確認版號是否在部署時推導" for rel in others
        ] + ["有無法判讀的版號檔：照舊詢問要不要升版"]
    found: list[tuple[str, str]] = []
    for rel in tracked:
        if PurePosixPath(rel).name not in _VERSION_FILES:
            continue
        version = _read_version(root / rel)
        if version is DYNAMIC:
            return "ask", [
                f"{rel}: version 宣告為 dynamic，由建置工具產生",
                "有無法判讀的版號檔：照舊詢問要不要升版",
            ]
        if isinstance(version, str):
            found.append((rel, version))
    if not found:
        return "ask", ["找不到含 version 欄位、且受 git 追蹤的版號檔，無法判定，照舊詢問"]
    lines = [f"{rel}: {version}" for rel, version in found]
    if all(version == PLACEHOLDER for _rel, version in found):
        lines.append(f"全部版號檔都是 {PLACEHOLDER}：版號在部署時推導，PR 不改版號")
        return "skip", lines
    lines.append(f"有版號檔不是 {PLACEHOLDER}：照舊詢問要不要升版")
    return "ask", lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="判斷合併前要不要詢問升版號")
    parser.add_argument("--repo-root", default=".", help="repo 根目錄（預設為目前目錄）")
    args = parser.parse_args(argv)
    try:
        mode, lines = detect(Path(args.repo_root))
    except DetectError as e:
        print(f"[FAIL] {e}；無法判定，照舊詢問", file=sys.stderr)
        return 2
    for line in lines:
        print(line, file=sys.stderr)
    print(mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
