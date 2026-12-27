#!/bin/bash
# PreToolUse hook: block rg patterns that use BRE alternation.
# Claude Code pipes PreToolUse data as JSON to stdin:
#   {"tool_name": "Bash", "tool_input": {"command": "..."}}
#
# rg "a\|b" searches for a literal pipe and silently returns nothing, so the caller
# reads "no matches" as a fact. Other bash style checks were removed from this shipped
# hook because the commands they blocked run correctly.
#
# Exit codes: 0 = allow, 2 = block

set -euo pipefail
trap 'exit 0' ERR

# The inline Python reads and writes by locale; without this, a non-UTF-8 locale fails on
# non-ASCII commands and the hook allows them. Linux also decodes arguments by locale, which
# only PYTHONUTF8 changes
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8

# shellcheck source=_audit_log.sh
source "$(dirname "$0")/_audit_log.sh"

if ! command -v python3 >/dev/null 2>&1; then
    echo "[bash-hygiene] python3 not found, rg check disabled" >&2
    exit 0
fi

_RULE_ID="13"

STDIN_DATA=$(cat 2>/dev/null || true)

CMD=$(printf '%s' "${STDIN_DATA:-}" | python3 -c "
import sys, json
try:
    data = json.loads(sys.stdin.read())
    cmd = data.get('tool_input', {}).get('command', '')
    sys.stdout.write(cmd)
except Exception:
    pass
" 2>/dev/null || true)

[ -z "${CMD:-}" ] && { audit_allow || true; exit 0; }

# Helper: print block messages, record audit event, then exit 2.
# Usage: block "reason-slug" "line1" "line2" ...
# Messages MUST go to stderr: Claude Code reads a PreToolUse exit-2 block reason
# from stderr, not stdout. Empty stderr surfaces as "hook error: No stderr output".
block() {
    local reason="$1"; shift
    for msg in "$@"; do echo "$msg" >&2; done
    audit_block "$reason" "$_RULE_ID" || true
    exit 2
}

# git commit message exemption
if [[ "${CMD:-}" == *"git commit"* ]]; then
    IS_COMMIT_HEREDOC=$(printf '%s' "${CMD:-}" | python3 -c "
import re, sys
cmd = sys.stdin.read()
bs = chr(92)
dl = chr(36)
dq = chr(34)
ptn = r'\bgit\s+commit\b[^;|&\n]*-[a-zA-Z]*m\s+' + dq + bs + dl + r'\(cat\s+<<'
if re.search(ptn, cmd):
    print('yes')
" 2>/dev/null || true)
    [ "${IS_COMMIT_HEREDOC:-}" = "yes" ] && { audit_allow || true; exit 0; }
fi

# rg '...\|...' BRE alternation misuse in ERE tool
# rg uses Rust ERE-like regex: | is alternation, \| is literal pipe.
# BRE \| syntax returns 0 results silently when searching for literal pipe.
RG_BRE_MATCH=$(printf '%s' "$CMD" | python3 -c "
import re, sys
cmd = sys.stdin.read()
bs = chr(92)
sq = chr(39)
dq = chr(34)
if not re.search(r'\brg\b', cmd):
    sys.exit(0)
found = False
for qt in (sq, dq):
    for m in re.finditer(qt + r'([^' + qt + r']*)' + qt, cmd):
        if bs + '|' not in m.group(1):
            continue
        rg_hits = list(re.finditer(r'\brg\b', cmd[:m.start()]))
        if not rg_hits:
            continue
        between = cmd[rg_hits[-1].end():m.start()]
        if re.search(r'[|&;()\n]', between):
            continue
        if re.search(r'-[a-zA-Z]*F[a-zA-Z]*\b|--fixed-strings', between):
            continue
        found = True
        break
    if found:
        break
if found:
    print('yes')
" 2>/dev/null || true)

if [ "${RG_BRE_MATCH:-}" = "yes" ]; then
    block "rg-bre-misuse" \
        "BLOCKED: rg pattern BRE alternation misuse" \
        "" \
        "rg uses Rust ERE-like regex: | is alternation, \\| is literal pipe." \
        "Pattern with \\| searches for literal pipe, not alternation. Results silently empty." \
        "" \
        "Fix (choose one):" \
        "  A) Use Claude Code built-in Grep tool (pattern uses | for alternation)" \
        "  B) rg ERE syntax: rg -rl 'pat1|pat2|pat3' /path" \
        "  C) Multiple -e flags: rg -l -e 'pat1' -e 'pat2' /path"
fi

audit_allow || true
exit 0
