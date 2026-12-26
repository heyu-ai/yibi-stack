#!/usr/bin/env bash
# Claude Code cloud session 的 setup script：安裝 spectra CLI（OpenSpectra）與 yibi-stack。
#
# 用法：在 claude.ai/code 的環境設定 → Setup script 貼上（說明見 README「Cloud session」）：
#   curl -fsSL --retry 3 https://raw.githubusercontent.com/heyu-ai/yibi-stack/main/scripts/setup_cloud_session.sh | bash || true
#
# 裝三樣東西，彼此獨立、平行執行：
#   1. spectra               OpenSpectra 的 release binary，驗過 sha256 才安裝
#   2. mycelium / pr-orchestrator / portman   yibi-stack 的 CLI（uv tool）
#   3. yibi-stack plugins    claude plugin install，user scope
#
# Exit：
#   0  已執行完畢。單項失敗只印 [WARN]，不影響其他項目
#   1  不是 Linux，什麼都沒做（避免在本機誤跑，改到 /usr/local/bin 與 ~/.claude）
#
# 單項失敗仍回 0 是刻意的：官方文件寫明 setup script 非零結束時 session 可能無法啟動，
# 少一個工具比整個 session 開不起來好。
# https://code.claude.com/docs/en/cloud-environments#script-requirements
#
# 可覆寫的環境變數。setup script 執行時，環境設定裡的變數還沒生效，要覆寫就寫在指令前面，
# 例如 `curl ... | YIBI_STACK_REF=v1.25.4 bash`：
#   SPECTRA_VERSION / SPECTRA_SHA256   兩者要一起改；sha256 取自 release 的 .tar.gz.sha256
#   YIBI_STACK_REF                     CLI 的 git ref
#   YIBI_STACK_PLUGINS                 以空白分隔的 plugin 名稱
#   CLOUD_SETUP_BIN_DIR                binary 安裝位置

set -u

SPECTRA_VERSION="${SPECTRA_VERSION:-0.16.0}"
SPECTRA_SHA256="${SPECTRA_SHA256:-6346d8b852d9fb34b0a3627123efb7bdb3e5bd6007b5eac114ae5812daa59592}"
YIBI_STACK_REPO="heyu-ai/yibi-stack"
# 預設 main 而非 release tag：plugin 由 marketplace 從 main 安裝，CLI 要與它同源。
# 實測（2026-12-26）v1.24.3 的 CLI 缺 ship-check，過不了 main 上 pr-cycle-fast 的 Step 0。
YIBI_STACK_REF="${YIBI_STACK_REF:-main}"
# 不含 3rd-tools：它依賴的 codex / agy CLI 不在 cloud image 裡。
YIBI_STACK_PLUGINS="${YIBI_STACK_PLUGINS:-harness sdd growth dev-cycle methodology}"
BIN_DIR="${CLOUD_SETUP_BIN_DIR:-/usr/local/bin}"

warn() { echo "[WARN] $*" >&2; }

install_spectra() {
    local name="spectra-v${SPECTRA_VERSION}-x86_64-unknown-linux-musl"
    local url="https://github.com/heyu-ai/openspectra/releases/download/v${SPECTRA_VERSION}/${name}.tar.gz"
    local tarball="${WORK}/spectra.tar.gz"

    if ! curl -fsSL --retry 3 --max-time 90 "$url" -o "$tarball"; then
        warn "spectra：下載失敗 ${url}"
        return 1
    fi
    if ! echo "${SPECTRA_SHA256}  ${tarball}" | sha256sum -c -; then
        warn "spectra：sha256 驗證未通過，未安裝。確認 SPECTRA_VERSION 與 SPECTRA_SHA256 是同一個 release"
        return 1
    fi
    if ! tar -xzf "$tarball" -C "$WORK"; then
        warn "spectra：解壓縮失敗"
        return 1
    fi
    # 先執行再安裝：架構不符的 binary 在這裡就會失敗，不會留在 PATH 上。
    if ! "${WORK}/${name}/spectra" --version; then
        warn "spectra：binary 無法執行"
        return 1
    fi
    if ! install -m 0755 "${WORK}/${name}/spectra" "${BIN_DIR}/spectra"; then
        warn "spectra：無法寫入 ${BIN_DIR}"
        return 1
    fi
}

install_yibi_stack_cli() {
    if ! command -v uv >/dev/null 2>&1; then
        warn "yibi-stack CLI：找不到 uv，略過"
        return 1
    fi
    if ! UV_TOOL_BIN_DIR="$BIN_DIR" uv tool install --force \
        "yibi-stack @ git+https://github.com/${YIBI_STACK_REPO}@${YIBI_STACK_REF}"; then
        warn "yibi-stack CLI：uv tool install 失敗"
        return 1
    fi
}

install_yibi_stack_plugins() {
    local plugin failed=0
    if ! command -v claude >/dev/null 2>&1; then
        warn "yibi-stack plugins：找不到 claude，略過"
        return 1
    fi
    if ! claude plugin marketplace add "$YIBI_STACK_REPO"; then
        warn "yibi-stack plugins：無法加入 marketplace，略過所有 plugin"
        return 1
    fi
    # 依序安裝：每次安裝都會改寫 ~/.claude/settings.json，平行執行會互相覆蓋。
    # shellcheck disable=SC2086  # 刻意分詞，plugin 名稱不含空白
    for plugin in $YIBI_STACK_PLUGINS; do
        if ! claude plugin install "${plugin}@yibi-stack" --scope user; then
            warn "yibi-stack plugins：${plugin} 安裝失敗"
            failed=1
        fi
    done
    return "$failed"
}

# 整份邏輯放進 main 並在最後一行呼叫：以 `curl | bash` 執行而下載中斷時，不會只跑前半段。
main() {
    if [ "$(uname -s)" != "Linux" ]; then
        echo "[FAIL] 這支腳本只給 Claude Code cloud session（Linux）使用；本機安裝見 README" >&2
        return 1
    fi

    # 附加在最後，不蓋掉既有的優先順序。setup script 在 Claude Code 啟動前執行，官方文件沒有
    # 說明當時的 PATH；以下是 cloud session 內實測的 claude / uv 位置（2026-12-26）。
    # 兩個 claude 路徑都要列：執行檔 /opt/claude-code/bin/claude 屬於 image，
    # /opt/node22/bin/claude 是佈建 session 時才建立的 symlink，此時不一定存在。
    export HOME="${HOME:-/root}"
    export PATH="${PATH}:/opt/node22/bin:/opt/claude-code/bin:${HOME}/.local/bin"

    if ! WORK=$(mktemp -d); then
        warn "無法建立暫存目錄，全部略過"
        return 0
    fi
    trap 'rm -rf "$WORK"' EXIT

    # 平行執行以守住約五分鐘的時限（超過就不會建立環境快取）；輸出各自存檔，結束後依序印出。
    install_spectra >"${WORK}/spectra.log" 2>&1 &
    local spectra_pid=$!
    install_yibi_stack_cli >"${WORK}/cli.log" 2>&1 &
    local cli_pid=$!
    install_yibi_stack_plugins >"${WORK}/plugins.log" 2>&1 &
    local plugins_pid=$!

    report "$spectra_pid" "spectra CLI" "${WORK}/spectra.log"
    report "$cli_pid" "yibi-stack CLI" "${WORK}/cli.log"
    report "$plugins_pid" "yibi-stack plugins" "${WORK}/plugins.log"
    return 0
}

report() {
    local pid="$1" label="$2" log="$3" status="[OK]"
    wait "$pid" || status="[WARN] 未完整安裝："
    echo "=== ${label}"
    cat "$log"
    echo "${status} ${label}"
}

main "$@"
