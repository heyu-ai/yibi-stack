---
name: protect-push
type: tool
scope: global
description: >
  Install a Claude Code PreToolUse hook to prevent direct git push from a worktree branch to
  origin/main. Applies to all projects using EnterWorktree or git worktree add.
  Trigger contexts: "install push protection", "configure worktree hook", "protect push",
  "new project initialization"
---

# protect-push

## Overview

This skill installs a PreToolUse hook in the target project's `.claude/` directory.
The hook automatically checks branch tracking before Claude executes any `git push`.

**Problem Statement**:

- Branches created by `EnterWorktree` or `git worktree add` track `origin/main` by default
- With `push.default=upstream`, any `git push` directly pushes to main, bypassing the PR workflow
- The `@{upstream}` syntax silently fails under zsh due to brace expansion;
  shell-level safety checks are unreliable

**Protection Mechanism**:

- Intercepts all `git push` commands in Bash
- Checks the upstream using `git config branch.X.remote` + `.merge`
  (no dependency on `@{upstream}` syntax)
- Blocks and displays a fix command if tracking points to `origin/main` or `origin/master`
- Blocks a push whose destination branch has a MERGED or CLOSED PR and no open PR
  (`push_pr_state.py`, needs an authenticated `gh`). It checks the **remote destination** branch
  (`local:remote` checks `remote`) in the repo where the push runs (`cd`, subshells, `git -C`,
  `env` / `nice` / `timeout` / `sudo` / `exec` and similar wrappers). It follows a branch switch made
  earlier in the same `&&` chain, and queries the GitHub repo of the push destination (plus
  `upstream` / `gh repo set-default` for fork workflows). `git -c push.*|branch.*|remote.*|url.*`
  overrides are applied; `--config-env` and `GIT_CONFIG*` / `GIT_DIR` overrides are reported
- Blocks a push that `push.default=upstream` would silently send to `main`/`master`,
  including `cd <worktree> && git push`

The PR state check skips `main`, `master`, `dev`, `develop`, the remote's default branch, and any
branch named in `PROTECT_PUSH_LONG_LIVED_BRANCHES` (space or comma separated).
When it cannot tell (no `gh`, offline, unresolvable path or refspec, a `cd` that may not have run,
an unrecognized `git push` long option or wrapper, a branch switch joined by `;`, a destination that
is not a GitHub repo) it allows the push and says so. The PR state check only adds
blocks: the branch checks above behave as before, including judging the session directory
(yibi-stack#677 is not fixed here).

Not covered: `bash -c`, `$(git push)`, aliases and scripts that push (or switch branches); GitHub
Enterprise hosts; a branch created from `origin/main` in the same command that then pushes with
`push.default=upstream`; `--all` / `--mirror`;
`remote.<name>.push` and `push.default=matching`; a merge that happens after the check.
A branch name reused after its old PR was merged is blocked until the new PR is open.

### Turning it off

- One push: `PROTECT_PUSH_SKIP_PR_STATE=1 git push ...` (disables only the PR state check)
- Whole session: set `PROTECT_PUSH_SKIP_PR_STATE=1` in the environment of Claude Code

## Execution Steps

### Step 1: Environment Check

Confirm you are in a git repo and `.claude/` exists:

```bash
git rev-parse --show-toplevel
[ -d .claude/ ] && echo "[OK] .claude/ 存在" || echo "[WARN] .claude/ 不存在，Step 2 會自動建立"
```

### Step 2: Run the Installer

Confirm the skill is installed, then run the install script (copies hook files,
creates or merges `settings.json`, and verifies — idempotent, safe to re-run):

```bash
SKILL_DIR="$HOME/.agents/skills/protect-push"
if [ ! -d "$SKILL_DIR" ]; then
    echo "[FAIL] protect-push skill 未安裝。請先在 yibi-stack 執行 make install-one SKILL=protect-push" >&2
    exit 1
fi
bash "$SKILL_DIR/scripts/install-hook.sh"
```

If the current cwd is not the target project (e.g. running from another directory),
pass the target repo root explicitly instead of `cd`-ing:

```bash
bash "$SKILL_DIR/scripts/install-hook.sh" /path/to/target-repo
```

The script exits non-zero with a `[FAIL]` message on any error
(not a git repo / skill files missing / settings.json corrupted).
It warns (`[WARN]`, stderr) when overwriting a `protect-push.sh` whose content differs
from the skill version — check `git diff` in the target repo if it may carry a customized hook.
On success the last line is `[DONE] 安裝完成！...`.

Implementation lives in `scripts/` (single source of truth — do not inline the
settings-merge logic here):

| Script | Responsibility |
|--------|----------------|
| `scripts/install-hook.sh` | Orchestrates: copy hook files → create-or-merge settings.json → verify |
| `scripts/merge-settings.py` | Owns the hook JSON definition; idempotent merge into `settings.json` |
| `scripts/verify-install.py` | Confirms the hook entry exists in `settings.json` |

## Troubleshooting

| Issue | Fix |
|-------|-----|
| `protect-push skill 未安裝` | Run `make install-one SKILL=protect-push` in the yibi-stack repo |
| Hook blocked a legitimate push | Run `git branch --unset-upstream && git push -u origin HEAD` to create a dedicated remote branch |
| settings.json format corrupted | Validate with `python3 -m json.tool .claude/settings.json` |
| PR state check blocked a push you want | Prefix the command with `PROTECT_PUSH_SKIP_PR_STATE=1` |
| Want to remove the hook | Delete the hook object from settings.json and remove `protect-push.sh`, `parse_git_dir.py`, `push_pr_state.py` from `.claude/hooks/` |
