#!/usr/bin/env bash
# pr-retrospective/scripts/detect-pr.sh
# 從傳入引數或目前分支（REST）偵測 PR 號
# 用法：detect-pr.sh [--pr <n>]     ← 引數可 shell-split，用 $* 合併
# stdout: PR_NUMBER=<n>
# stderr: [FAIL] 說明
# exit 1: 找不到、無法判斷或查詢失敗

set -euo pipefail

RAW_ARGS="$*"

PR_NUMBER=""
if echo "$RAW_ARGS" | grep -qE -- '--pr [0-9]+'; then
  PR_NUMBER=$(echo "$RAW_ARGS" | grep -oE -- '--pr [0-9]+' | grep -oE '[0-9]+')
fi

if [ -z "$PR_NUMBER" ]; then
  SCRIPT_DIR=$(dirname "${BASH_SOURCE[0]}")
  exec python3 "$SCRIPT_DIR/pr_context.py" detect
fi

echo "PR_NUMBER=$PR_NUMBER"
