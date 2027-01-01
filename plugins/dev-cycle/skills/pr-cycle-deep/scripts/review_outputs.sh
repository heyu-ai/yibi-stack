#!/usr/bin/env bash
# 六支 reviewer 共用。zsh 預設在函式返回時就執行該函式設定的 EXIT trap。
if [[ -n ${ZSH_VERSION:-} ]]; then
    setopt posix_traps nonomatch
fi

review_move() {
    local src=$1 dest=$2
    if [[ -d "$src" || -d "$dest" ]] || ! mv -f "$src" "$dest"; then
        echo "[FAIL] 無法將 $src 改名為 $dest" >&2
        return 1
    fi
}

review_rotate() {
    if [[ -e "$1" || -L "$1" ]]; then
        review_move "$1" "$1.prev"
    fi
}

review_exit() {
    local rc=$? partial failed="$review_output" keep=no
    if [[ $review_success != yes || $rc != 0 ]]; then
        if [[ $rc == 0 ]]; then rc=1; fi
        # agy 萃取可能在 JSON 正規化前就失敗，保留 decoder 寫出的內容。
        if [[ ! -s "$failed" && -f "$review_output.tmp" ]]; then
            failed="$review_output.tmp"
        fi
        if [[ -f "$failed" ]]; then
            review_move "$failed" "$review_final.failed" || keep=yes
        fi
        for partial in "$review_run"/*.timeout-partial.*; do
            [[ -f "$partial" ]] || continue
            review_move "$partial" "$REVIEW_DIR/${partial##*/}" || keep=yes
        done
    fi
    if [[ $keep == no ]]; then
        rm -rf "${review_run:?}" || rc=1
    fi
    exit "$rc"
}

review_begin() {
    local voice=$1 stage=$2 base
    if ! WT_ROOT=$(git rev-parse --show-toplevel 2>/dev/null); then
        echo "[FAIL] 當前目錄不在 git repo 內（請在 worktree 目錄執行此 script）" >&2
        exit 1
    fi
    REVIEW_DIR="$WT_ROOT/.pr-review"
    base="$REVIEW_DIR/$voice"
    case "$stage" in
        stage1|stage2)
            if [[ $stage == stage1 ]]; then
                review_rotate "$base-r1-raw.md.stamp"
                review_rotate "$base-r1-raw.md"
                review_final="$base-r1-raw.md"
            else
                review_final="$base-r1.json"
            fi
            review_rotate "$base-r1.json"
            review_rotate "$base-r1.md"
            if [[ $voice == gemini ]]; then review_rotate "$base-r1.json.tmp"; fi
            ;;
        r2)
            review_final="$base-r2.md"
            review_rotate "$review_final"
            review_rotate "$base-r2.json"
            ;;
        *) echo "[FAIL] 未知的 review 階段 $stage" >&2; exit 1 ;;
    esac
    if ! review_run=$(mktemp -d "$REVIEW_DIR/.running.XXXXXX"); then
        echo "[FAIL] 無法建立 reviewer 暫存目錄" >&2
        exit 1
    fi
    review_output="$review_run/${review_final##*/}"
    review_success=no
    trap review_exit EXIT
}

review_require_text() {
    if [[ ! -f "$1" ]] || ! python3 -c '
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    sys.exit(0 if any(c.isprintable() and not c.isspace() for line in source for c in line) else 1)
' "$1"; then
        echo "[FAIL] ${1##*/} 空白、不存在或無法讀取" >&2
        exit 1
    fi
}

review_complete() {
    if [[ $review_final == *-r1-raw.md ]]; then
        python3 "$SCRIPT_DIR/review_stamp.py" publish "$review_output"
    else
        review_move "$review_output" "$review_final"
    fi
    review_success=yes
    echo "$1"
}
