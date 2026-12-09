#!/usr/bin/env bash
# pr-cycle-fast/scripts/check-cli-capability.sh
# 探測已安裝的 pr-orchestrator 是否具備「本 skill 實際會呼叫的介面」，而非只檢查它存在。
#
# 套件版本取自上次 release；兩次 release 之間的 commit 可能回報同一字串。
# 一律先探測本機介面，只有失敗後才查詢可供使用者手動安裝的目標。
#
# 用法：check-cli-capability.sh
# stdout: [OK] 說明
# stderr: [FAIL] 說明
# exit 0: 介面齊備
# exit 1: 找不到 pr-orchestrator（未安裝或不在 PATH）
# exit 2: 已安裝但介面過舊 / 無法執行 --help（兩者訊息不同，見下方）

set -euo pipefail

# 與 SKILL.md 中實際帶 --repo-root 的子指令一致；
# scripts/tests/test_pr_cycle_fast_capability.py 會斷言兩者不漂移。
SUBCOMMANDS=(detect resume status transition write-manifest log-view auto-fix ship-check)

FAST_TAG=v1.25.4
FAST_SHIP_PROTOCOL=fast-ship-receipt-v1
REPO=heyu-ai/yibi-stack
API="https://api.github.com/repos/${REPO}"

github_get() {
  curl --disable --silent --show-error --connect-timeout 3 --max-time 5 "$@"
}

# 0: 相容且 stdout 是完整 SHA；1: 確認不相容；2: 探測不可靠。
verified_sha() {
  local revision="$1" label="$2" sha source build
  if ! sha=$(github_get --fail --header 'Accept: application/vnd.github.sha' "${API}/commits/${revision}"); then
    echo "       無法查詢 ${label} 的 commit；未驗證安裝來源。" >&2
    return 2
  fi
  if ! [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "       ${label} 未回傳完整 commit SHA；未驗證安裝來源。" >&2
    return 2
  fi
  source="https://raw.githubusercontent.com/${REPO}/${sha}"
  if ! build=$(github_get --fail "${source}/pyproject.toml"); then
    echo '       無法讀取該 SHA 的套件設定；未驗證安裝來源。' >&2
    return 2
  fi
  if ! grep -Fxq 'pr-orchestrator = "tasks.pr_orchestrator.cli:cli"' <<< "${build}"; then
    echo "       ${label} 尚未提供 Fast 所需的 CLI。" >&2
    return 1
  fi
  if ! build=$(github_get --fail "${source}/tasks/pr_orchestrator/cli.py"); then
    echo '       無法讀取該 SHA 的 CLI 原始碼；未驗證安裝來源。' >&2
    return 2
  fi
  if ! grep -Fxq "FAST_SHIP_PROTOCOL = \"${FAST_SHIP_PROTOCOL}\"" <<< "${build}"; then
    echo "       ${label} 尚未提供 Fast 所需的 CLI。" >&2
    return 1
  fi
  printf '%s\n' "${sha}"
}

suggest_recovery() {
  local tool tag_status ref=""
  for tool in uv git curl; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      echo "       缺少 ${tool}，目前不提供安裝指令；請備妥工具後重跑 Step 0。"
      return
    fi
  done

  # 查詢精確 tag ref；只有 HTTP 404 才表示尚未發布 Git tag，不把離線／限流當作未發布。
  if ! tag_status=$(github_get --output /dev/null --write-out '%{http_code}' "${API}/git/ref/tags/${FAST_TAG}"); then
    echo '       無法查詢 GitHub tag；請確認網路後重跑 Step 0。'
    return
  fi
  case "${tag_status}" in
    200)
      if verified_sha "tags%2F${FAST_TAG}" "${FAST_TAG}" >/dev/null; then
        ref="${FAST_TAG}"
      elif [ "$?" -ne 1 ]; then
        return 0
      fi
      ;;
    404)
      # 可選的 main 來源只在沒有相容發布時檢查。
      ;;
    *)
      echo "       無法確認 GitHub tag（HTTP ${tag_status}）；請稍後重跑 Step 0。"
      return
      ;;
  esac
  if [ -z "${ref}" ]; then
    if ! ref=$(verified_sha 'heads%2Fmain' 'GitHub main'); then
      echo '       目前不提供安裝指令；請等待相容版本發布或重跑 Step 0。'
      return
    fi
    echo '       尚無相容的發布版本；這是 Fast 專用的選用方案，來源固定在已檢查的 GitHub main SHA。'
  fi
  printf '       使用者可手動安裝或升級：uv tool install --force "yibi-stack @ git+https://github.com/%s@%s"\n' "${REPO}" "${ref}"
  echo '       安裝後必須重跑 Step 0，通過才可繼續。'
}

if ! command -v pr-orchestrator >/dev/null 2>&1; then
  echo "[FAIL] 缺少 pr-orchestrator（未安裝或不在 PATH）。" >&2
  suggest_recovery >&2
  exit 1
fi

MISSING=""
TRANSITION_HELP=""
SHIP_HELP=""

for sub in "${SUBCOMMANDS[@]}"; do
  # 分辨「跑不起來」與「跑得起來但沒有這個 flag」——前者不可當成後者，否則
  # 一個壞掉的安裝會被誤報成「版本過舊」，把使用者導向錯誤的修法。
  if ! HELP_TEXT=$(pr-orchestrator "${sub}" --help 2>&1); then
    if [[ "${HELP_TEXT}" == *"No such command '${sub}'."* ]]; then
      echo "[FAIL] 已安裝的 pr-orchestrator 缺少 ${sub}。" >&2
    else
      echo "[FAIL] pr-orchestrator ${sub} --help 無法執行，安裝可能損毀：" >&2
      echo "${HELP_TEXT}" >&2
    fi
    suggest_recovery >&2
    exit 2
  fi
  if [ "${sub}" = transition ]; then
    TRANSITION_HELP="${HELP_TEXT}"
  fi
  if [ "${sub}" = ship-check ]; then
    SHIP_HELP="${HELP_TEXT}"
  fi
  # 精確比對整個選項 token，不用子字串：`*--repo-root*` glob 會把 `--repo-root-dir` /
  # `--repo-root-old` 等其他選項誤認為 --repo-root（mob review F1，Codex 抓、lead 實測確認可達）。
  # word boundary：--repo-root 後接空白 / `=` / 行尾（click TEXT 選項一律是 `--repo-root TEXT`）。
  if ! printf '%s\n' "${HELP_TEXT}" | grep -qE -- '(^|[[:space:]])--repo-root([[:space:]]|=|$)'; then
    MISSING="${MISSING}${MISSING:+ }${sub}"
  fi
done

if [ -n "${MISSING}" ]; then
  echo "[FAIL] 已安裝的 pr-orchestrator 缺少 --repo-root，子指令：${MISSING}" >&2
  echo "       本 skill 每個步驟都以 --repo-root 指定目標 repo；缺少它會在 workflow" >&2
  echo "       跑到一半才以 exit 2 浮現（issue #333）。" >&2
  suggest_recovery >&2
  exit 2
fi

if ! printf '%s\n' "${TRANSITION_HELP}" | grep -qE -- '(^|[[:space:]])--review-head([[:space:]]|=|$)'; then
  echo "[FAIL] pr-orchestrator transition 缺少 --review-head。" >&2
  suggest_recovery >&2
  exit 2
fi

if ! printf '%s\n' "${SHIP_HELP}" | grep -Fqx "  Protocol: ${FAST_SHIP_PROTOCOL}"; then
  echo "[FAIL] pr-orchestrator ship-check 缺少 ${FAST_SHIP_PROTOCOL}。" >&2
  suggest_recovery >&2
  exit 2
fi

echo "[OK] pr-orchestrator 介面檢查通過（${#SUBCOMMANDS[@]} 個子指令皆支援 --repo-root）"
