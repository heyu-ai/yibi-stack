#!/usr/bin/env python3
"""detect_voices.py：pr-cycle-deep／mob-code-review-only Step 0 的外部 reviewer 偵測。

為什麼是 script：這段偵測原本是 SKILL.md 裡的 5 段 inline bash（多行 if/elif + 內嵌
`python -c`），agent 每次都照意圖重寫一份再跑——跑的版本不保證等於文件寫的版本、沒有測試守著，
而且多行指令無法用 prefix allow-list 覆蓋，每次 mob review 都要手動按確認。收進一支 script 後，
allow-list 只需兩條精確 entry（預設模式與 `--auth-only` 各一條絕對路徑）。

輸出（stdout，一行一項；前綴是 SKILL.md Mode determination 表與 mob-detection-cache 的介面，
不要改字串）：
  CODEX: BINARY_OK | NOT_FOUND
  CODEX_AUTH: KEY_SET | KEY_WHITESPACE_PREFIX | FILE_EXISTS | NOT_AUTHED
  GEMINI: BINARY_OK | NOT_FOUND            （agy；保留 GEMINI 前綴以相容 cache 的 GEMINI_OK）
  GEMINI_AUTH: ONBOARDED | KEY_SET | KEY_WHITESPACE_PREFIX | ISOLATION_NO_LOGIN | NOT_AUTHED
  GEMINI_MODEL: AVAILABLE | MISSING | UNKNOWN | NOT_CHECKED
  GEMINI_ALLOW_LIST: OK | MISSING

GEMINI_MODEL 以 `agy models` 確認釘選的模型代號（AGY_MODEL）存在；只在有 agy 且 auth 正常時查。
模型清單會因帳號與時間而不同，不查的話要到 R1 才失敗（issue #706）。查不出結論是 UNKNOWN
（[WARN]），不是 MISSING：不能因為查詢失敗就丟掉可用的 voice。

onboarding.json 在登出後仍是完成狀態，有設 API key 也不代表能用（agy 1.6.7 實測：沒有登入時，
設了假的 GEMINI_API_KEY／GOOGLE_API_KEY，`agy models` 與 `agy -p` 仍要求登入），所以一般環境的
`agy models` 要求登入時一律改回報 NOT_AUTHED。

一般環境沒有否決時，再以 agy_isolate.py --list-models 在 R1 的隔離環境查一次：
一般環境登入正常，不代表 R1 的私有 HOME 也讀得到登入（issue #754）。隔離環境的結果：
  要求登入：GEMINI_AUTH: ISOLATION_NO_LOGIN 與 GEMINI_MODEL: NOT_CHECKED。不用 NOT_AUTHED，因為
    那個狀態的處理是重新登入，一般環境已確認可用時沒有用；一般環境沒查出結論時，警告會請使用者
    先查清楚。
  清單沒有釘選的模型：MISSING。查不出結論：UNKNOWN。AVAILABLE 代表兩邊都確認過。
這個檢查看不到額度，額度用完仍要到 R1 才知道。

用法：
  python3 detect_voices.py              # Step 0b：完整偵測（6 行）
  python3 detect_voices.py --auth-only  # Step 0a warm path：只重驗 auth 與模型（3 行）

退出碼：0 偵測完成（不論結果——NOT_FOUND／NOT_AUTHED 是偵測結果，不是 script 失敗；
設定檔讀不到、壞掉或形狀不對時在 stderr 印 [WARN] 並視為不存在，仍 exit 0）；2 參數錯誤。
其他非 0（python 找不到 script 本身也是 exit 2，stderr 為 `can't open file`）都代表 script
沒跑成，呼叫端必須以 [FAIL] 停下，不可當成 0 個 voice。

安全：只輸出狀態字串，絕不印出任何 key 的值。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess  # nosec B404
import sys
from collections.abc import Mapping
from pathlib import Path

from agy_isolate import (
    CLEANUP_FAILED_EXIT,
    CLEANUP_FAILED_UNFINISHED_EXIT,
    LIST_AGY_FAILED_EXIT,
)

CODEX_KEYS = ("CODEX_API_KEY", "OPENAI_API_KEY")
GEMINI_KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
AGY_SCRIPTS = ("agy-r1-stage1.sh", "agy-r1-stage2.sh", "agy-r2.sh")
# 必須與 AGY_SCRIPTS、agy_isolate.py 的 --model 相同（DV-DT-056 檢查）。用代號不用顯示名：
# agy 1.6.1 把顯示名 `Gemini 4 Neon (High)` 改成 `Gemini Neon (High)`，代號沒變。
AGY_MODEL = "gemini-4-neon-high"
AGY_MODELS_TIMEOUT_SECS = 30.0
ISOLATION_HELPER = Path(__file__).resolve().parent / "agy_isolate.py"
# 後備上限：helper 通常會先自己逾時（沙箱探測 15 秒＋`agy models` 30 秒）。機器很忙時仍可能超過，
# 所以逾時先送 SIGTERM，讓 helper 停掉 agy、刪除含登入檔副本的私有 HOME，寬限期後才 SIGKILL。
ISOLATION_TIMEOUT_SECS = 60.0
ISOLATION_GRACE_SECS = 10.0
# 寫到 scratch/home 為止：/agy-review 的紀錄檔也叫 agy-review-*，不可叫人一起刪掉
LEFTOVER_HINT = "$TMPDIR 或 /tmp 底下的 agy-review-*/scratch/home"
# agy 1.6.7 實測：`agy models` 印 `Please sign in to view available models`，review 印
# `authentication required`，兩者都在行首（可有 `Error: `）。必須錨定行首：路徑名稱
# （/Users/sign-in）或 `407 Proxy Authentication Required` 不是沒登入。措辭不是 API；改掉時落到
# 「無法確認」並警告。
_SIGN_IN_RE = re.compile(
    r"^\s*(?:error:\s*)?(?:please\s+sign\s+in|authentication\s+required)\b",
    re.IGNORECASE | re.MULTILINE,
)
# 「讀不到檔案」與「JSON 內容是 null」要分開：前者是正常的沒安裝，後者是形狀錯誤要警告
_ABSENT = object()


def _key_state(env: Mapping[str, str], keys: tuple[str, ...]) -> str | None:
    """回傳 key 狀態：任一 key 以非空白字元開頭 → KEY_SET；否則任一以空白開頭 →
    KEY_WHITESPACE_PREFIX；都沒有 → None。

    空字串視為未設定（對應原 bash 的 `=[^[:space:]]` / `=[[:space:]]` 兩者都不匹配空值）。
    「空白」用 `str.isspace()`：原 inline bash 在使用者的 UTF-8 locale 下跑，macOS grep 的
    `[[:space:]]` 也匹配 U+00A0 等 Unicode 空白（`LANG=en_US.UTF-8` 實測），兩者一致。

    與原 `env | grep` 唯一刻意的差異：值以換行開頭時，原本逐行比對的 grep 看到的是 `KEY=` 後面
    沒有字元的一行，兩個 pattern 都不匹配而往下掉；這裡直接看值的首字元，判為
    KEY_WHITESPACE_PREFIX（較合理：使用者確實設了一把壞掉的 key）。
    """
    values = [env.get(k) or "" for k in keys]
    if any(v and not v[0].isspace() for v in values):
        return "KEY_SET"
    if any(v and v[0].isspace() for v in values):
        return "KEY_WHITESPACE_PREFIX"
    return None


def _warn(msg: str) -> None:
    print(f"[WARN] {msg}", file=sys.stderr)


def _read_json(path: Path, label: str) -> object:
    """讀 JSON，回傳解析結果（可能是 None，代表檔案內容是 JSON null）。

    檔案不存在或不是一般檔案回 `_ABSENT`（正常情況，不警告）；讀取或解析失敗也回 `_ABSENT`，
    但在 stderr 警告。存在與否用 `stat()` 判斷而不用 `is_file()`：Python 3.14 的 `is_file()`
    遇到權限錯誤會回 False 而不 raise，會把「讀不到」誤當成「不存在」而靜默。
    ValueError 同時涵蓋 JSONDecodeError 與非 UTF-8 的 UnicodeDecodeError。
    """
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return _ABSENT
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        # 不存在，或 stat() 與 read_text() 之間被刪（TOCTOU）：等同沒安裝，不警告
        return _ABSENT
    except (OSError, ValueError) as e:
        _warn(f"無法讀取 {label}（{path}）：{e}")
        return _ABSENT


def _nonempty_file(path: Path) -> bool:
    """近似 bash `test -s`：存在且大小 > 0；刻意多要求是一般檔案（名為 auth.json 的目錄不算登入）。

    只 stat 一次（避免 is_file() 與 stat() 之間的 TOCTOU）；不存在時靜默回 False，
    其他讀取錯誤（例如上層目錄無權限）印 [WARN] 後同樣回 False。
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return False
    except OSError as e:
        _warn(f"無法讀取 {path}：{e}（視為不存在）")
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size > 0


def codex_auth(env: Mapping[str, str], home: Path) -> str:
    state = _key_state(env, CODEX_KEYS)
    if state is not None:
        return state
    if _nonempty_file(home / ".codex" / "auth.json"):
        return "FILE_EXISTS"
    return "NOT_AUTHED"


def gemini_auth(env: Mapping[str, str], home: Path) -> str:
    # onboardingComplete 才是 OAuth 完成的可靠指標；installation_id 在 OAuth 完成前就存在
    onboarding = _read_json(
        home / ".gemini" / "antigravity-cli" / "cache" / "onboarding.json", "agy onboarding.json"
    )
    if onboarding is not _ABSENT and not isinstance(onboarding, dict):
        _warn("agy onboarding.json 頂層不是 object，視為未完成 onboarding")
    elif isinstance(onboarding, dict) and onboarding.get("onboardingComplete"):
        return "ONBOARDED"
    return _key_state(env, GEMINI_KEYS) or "NOT_AUTHED"


def _listed_slugs(stdout: str) -> list[str]:
    """`agy models` 左欄的代號；每列是「代號<TAB>顯示名」（agy 1.6.1 實測）。

    要求 tab：一般文字（例如要求登入的訊息）或只有顯示名的格式抓不到任何代號，
    不會誤判成 MISSING 或 AVAILABLE；抓不到時是什麼狀態由呼叫端決定。
    """
    return re.findall(r"^([a-z][a-z0-9.]*(?:-[a-z0-9.]+)+)\t", stdout, re.MULTILINE)


def gemini_model(env: Mapping[str, str], auth: str) -> str:
    """釘選的模型代號是否在 `agy models` 左欄。auth 不正常時不呼叫 agy（可能觸發登入流程）。

    多一個只給 detect() 用的 NO_LOGIN：agy 自己要求登入（例如已登出；有設 API key 也一樣）。
    """
    agy = shutil.which("agy", path=env.get("PATH"))
    if agy is None or auth not in ("ONBOARDED", "KEY_SET"):
        return "NOT_CHECKED"
    try:
        proc = subprocess.run(  # nosec B603
            [agy, "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            env=dict(env),
            timeout=AGY_MODELS_TIMEOUT_SECS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        _warn(f"`agy models` 無法完成（{type(e).__name__}），未確認 {AGY_MODEL} 是否可用")
        return "UNKNOWN"
    slugs = _listed_slugs(proc.stdout)
    if proc.returncode != 0 or not slugs:
        # 被訊號中止（負值，或經 shell 轉成 128 以上）就不是結論，和隔離檢查一致
        finished = 0 <= proc.returncode < 128
        if finished and _SIGN_IN_RE.search(proc.stdout + "\n" + proc.stderr):
            _warn("agy 要求登入；請執行 `agy` 登入後重跑 Step 0（有設 API key 也一樣）")
            return "NO_LOGIN"
        _warn(
            f"`agy models` 失敗或輸出無法解析（exit {proc.returncode}），"
            f"未確認 {AGY_MODEL} 是否可用；請直接執行 `agy models` 看原因"
        )
        return "UNKNOWN"
    if AGY_MODEL in slugs:
        return "AVAILABLE"
    choices = ", ".join(s for s in slugs if s.startswith("gemini-")) or "無"
    _warn(f"帳號沒有釘選的模型 {AGY_MODEL}；可用的 Gemini 代號：{choices}")
    return "MISSING"


def _warn_leftover(stderr: str) -> None:
    """helper 刪不掉私有 HOME：說明位置。

    stderr 混有 agy 的輸出，所以只接受格式完全符合、而且真的存在的 agy-review-* 目錄；其他情況
    只印固定說明，不轉印任何內容。
    """
    last = (stderr.strip().splitlines() or [""])[-1]
    found = re.fullmatch(r"\[FAIL\] 無法清除隔離工作目錄 (/.+)；仍有暫存狀態需處理：.*", last)
    where = LEFTOVER_HINT
    if found and Path(found[1]).name.startswith("agy-review-") and Path(found[1]).is_dir():
        where = found[1]
    _warn(f"隔離檢查刪不掉暫存的 agy 登入檔副本，agy 也可能還在執行；請手動確認並刪除：{where}")


def _stop_helper(proc: subprocess.Popen[str]) -> None:
    """先 SIGTERM 讓 helper 停掉 agy 並刪除私有 HOME；寬限期後才 SIGKILL，並說明可能的殘留。"""
    proc.terminate()
    try:
        _, stderr = proc.communicate(timeout=ISOLATION_GRACE_SECS)
    except BaseException as e:  # 寬限期間再按一次 Ctrl-C 也要終止並說明
        proc.kill()
        _warn(
            "隔離檢查無法正常結束，已強制終止；可能殘留 agy 登入檔副本與執行中的 agy，"
            f"請手動確認並清除：{LEFTOVER_HINT}"
        )
        if not isinstance(e, subprocess.TimeoutExpired):
            raise
        return
    if proc.returncode in (CLEANUP_FAILED_EXIT, CLEANUP_FAILED_UNFINISHED_EXIT):
        _warn_leftover(stderr)


def _run_isolated_models(env: Mapping[str, str]) -> tuple[int, str, str]:
    with subprocess.Popen(  # nosec B603
        [
            sys.executable,
            str(ISOLATION_HELPER),
            "--list-models",
            "--timeout-secs",
            str(int(AGY_MODELS_TIMEOUT_SECS)),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        env=dict(env),
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=ISOLATION_TIMEOUT_SECS)
        except BaseException:
            # 逾時與 Ctrl-C。本行程被 SIGTERM 直接終止時不會進來，由 helper 自己的逾時清理。
            _stop_helper(proc)
            raise
    return proc.returncode, stdout, stderr


def isolated_state(env: Mapping[str, str], *, normal_ok: bool) -> str:
    """在 R1 的隔離環境查登入與模型：OK | NO_LOGIN | MISSING | UNKNOWN。

    normal_ok 是一般環境有沒有確認可用，只影響 NO_LOGIN 的說明：沒確認過就不能說「只有隔離環境
    讀不到」，也可能是完全登出。

    OK 需要正向證據（清單裡有釘選的代號），exit 0 本身不算。NO_LOGIN 只看 agy 真的跑完的輸出：
    helper 自己的錯誤訊息帶有路徑，不能拿來判斷登入。警告不轉印 agy 的輸出：錯誤行可能帶 key
    （例如請求 URL），而這裡的 stderr 會進 session transcript。
    """
    try:
        code, stdout, stderr = _run_isolated_models(env)
    except (OSError, subprocess.TimeoutExpired) as e:
        _warn(f"無法在 R1 的隔離環境確認 agy 登入（{type(e).__name__}），R1 可能失敗")
        return "UNKNOWN"
    # 刪不掉副本時不採信這次的清單：R1 用同一套清理，也會失敗
    if code in (CLEANUP_FAILED_EXIT, CLEANUP_FAILED_UNFINISHED_EXIT):
        _warn_leftover(stderr)
    slugs = _listed_slugs(stdout)
    if code == 0 and AGY_MODEL in slugs:
        return "OK"
    if code == 0 and slugs:
        _warn(f"R1 的隔離環境列不出釘選的模型 {AGY_MODEL}；一般環境的 `agy models` 看不出原因")
        return "MISSING"
    agy_finished = code in (0, LIST_AGY_FAILED_EXIT, CLEANUP_FAILED_EXIT)
    if agy_finished and _SIGN_IN_RE.search(stdout + "\n" + stderr):
        check_files = (
            "檢查 agy_isolate.py 的 private_home() 是否漏帶 agy 新增的登入檔（issue #754）"
        )
        if normal_ok:
            _warn(
                "agy 在 R1 的隔離環境要求登入，一般環境則沒有；重新登入多半無效。請" + check_files
            )
        else:
            _warn(
                "agy 在 R1 的隔離環境要求登入，但一般環境沒有查出結論。請先執行 `agy models`："
                f"它也要求登入就先登入，否則{check_files}"
            )
        return "NO_LOGIN"
    _warn(
        f"無法在 R1 的隔離環境確認 agy 登入（exit {code}），R1 可能失敗；"
        f"原因請自行在終端機執行 `python3 {ISOLATION_HELPER} --list-models --timeout-secs "
        f"{int(AGY_MODELS_TIMEOUT_SECS)}` 查看（輸出可能含 key）"
    )
    return "UNKNOWN"


def agy_allow_list(home: Path) -> str:
    """三支 agy script 的 `Bash(bash <abs path>)` entry 是否都在 ~/.claude/settings.json。

    key 不存在（沒有 permissions／allow）是「沒設 allow-list」→ MISSING，不警告；
    key 存在但型別不對才是形狀錯誤 → MISSING + [WARN]。
    """
    label = "~/.claude/settings.json"
    settings = _read_json(home / ".claude" / "settings.json", label)
    if settings is _ABSENT:
        return "MISSING"
    if not isinstance(settings, dict):
        _warn(f"{label} 頂層不是 object，視為沒有 allow-list")
        return "MISSING"
    if "permissions" not in settings:
        return "MISSING"
    permissions = settings["permissions"]
    if not isinstance(permissions, dict):
        _warn(f"{label} 的 permissions 不是 object，視為沒有 allow-list")
        return "MISSING"
    if "allow" not in permissions:
        return "MISSING"
    allow = permissions["allow"]
    if not isinstance(allow, list):
        _warn(f"{label} 的 permissions.allow 不是 list，視為沒有 allow-list")
        return "MISSING"
    scripts_dir = home / ".agents" / "skills" / "pr-cycle-deep" / "scripts"
    needed = [f"Bash(bash {scripts_dir / name})" for name in AGY_SCRIPTS]
    # 用 list 成員比對而非 set.issubset：allow 可能含 dict 等不可 hash 的元素
    return "OK" if all(e in allow for e in needed) else "MISSING"


def _binary(name: str, env: Mapping[str, str]) -> str:
    return "BINARY_OK" if shutil.which(name, path=env.get("PATH")) else "NOT_FOUND"


def detect(env: Mapping[str, str], home: Path, *, auth_only: bool) -> list[str]:
    codex = codex_auth(env, home)
    gemini = gemini_auth(env, home)
    model = gemini_model(env, gemini)
    # 只有 agy 自己要求登入才否決；UNKNOWN 只警告，不丟掉 voice
    if model == "NO_LOGIN":
        gemini, model = "NOT_AUTHED", "NOT_CHECKED"
    elif model in ("AVAILABLE", "UNKNOWN"):
        isolated = isolated_state(env, normal_ok=model == "AVAILABLE")
        if isolated == "NO_LOGIN":
            gemini, model = "ISOLATION_NO_LOGIN", "NOT_CHECKED"
        elif isolated != "OK":
            model = isolated
    if auth_only:
        return [f"CODEX_AUTH: {codex}", f"GEMINI_AUTH: {gemini}", f"GEMINI_MODEL: {model}"]
    return [
        f"CODEX: {_binary('codex', env)}",
        f"CODEX_AUTH: {codex}",
        f"GEMINI: {_binary('agy', env)}",
        f"GEMINI_AUTH: {gemini}",
        f"GEMINI_MODEL: {model}",
        f"GEMINI_ALLOW_LIST: {agy_allow_list(home)}",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="偵測 mob review 可用的外部 reviewer（codex / agy）"
    )
    parser.add_argument(
        "--auth-only",
        action="store_true",
        help="只重驗 auth 與模型（Step 0a cache warm path 用），不檢查 binary 與 allow-list",
    )
    args = parser.parse_args(argv)
    for line in detect(os.environ, Path.home(), auth_only=args.auth_only):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
