#!/usr/bin/env bash
# pr-cycle-deep Step 4.3 — Codex R2：Cross-model debate
#
# 用法：
#   bash ~/.agents/skills/pr-cycle-deep/scripts/codex-r2.sh
#
# 副作用：
#   - codex-r2.md 寫到 $WT_ROOT/.pr-review/
#   - stderr log 寫到 $WT_ROOT/.pr-review/codex-r2.log
#   - 暫存 codex-r2-input.md（完成後自動刪除）
#
# 退出碼：0 成功；非零失敗（每種失敗都附 [FAIL] stderr 訊息）。

set -euo pipefail

SCRIPT_DIR=$(CDPATH="" cd "$(dirname "$0")" && pwd)
# shellcheck source=review_outputs.sh
source "$SCRIPT_DIR/review_outputs.sh"
review_begin codex r2

# 版本門檻與下方 -m 的 pin 必須一起改，理由見 codex-r1-stage1.sh 同段。
if ! python3 "$SCRIPT_DIR/codex_version_gate.py" --min-version 0.154.0 --model gpt-6-astra --label "Codex R2"; then
    exit 1
fi

if [ ! -f "$REVIEW_DIR/prompt-r2.md" ]; then
    echo "[FAIL] prompt-r2.md 不存在；請確認 Step 4.2 已完成" >&2
    exit 1
fi

if [ ! -f "$REVIEW_DIR/r1-aggregate.md" ]; then
    echo "[FAIL] r1-aggregate.md 不存在；請確認 Step 4.1 已完成" >&2
    exit 1
fi

if ! cat "$REVIEW_DIR/prompt-r2.md" "$REVIEW_DIR/r1-aggregate.md" > "$review_run/codex-r2-input.md"; then
    echo "[FAIL] cat 串接失敗" >&2
    exit 1
fi

# -m pins the frontier model; see codex-r1-stage1.sh for why this is not left to
# ~/.codex/config.toml. R2 debate is the same reasoning-heavy workload as R1, so it gets
# the same tier.
if ! codex exec -C "$WT_ROOT" -s read-only -m gpt-6-astra -c 'model_reasoning_effort="high"' \
    < "$review_run/codex-r2-input.md" \
    2>"$REVIEW_DIR/codex-r2.log" \
    | tee "$review_run/codex-r2.md" > /dev/null; then
    echo "[FAIL] codex R2 失敗，請查看 $REVIEW_DIR/codex-r2.log" >&2
    exit 1
fi

review_require_text "$review_run/codex-r2.md"

review_complete "Codex R2 complete"
