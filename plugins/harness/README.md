# harness

Claude Code plugin for harness readiness evaluation, bash safety checks, hook audit
logging, worktree push protection, and fleet usage guarding.

## Prerequisites

`harness-eval` and `bash-hygiene-audit` require the yibi-stack repository to be cloned and
`make install` to be run because they invoke `python -m tasks.*`.
Plugin install provides the skill runbooks, slash command, and enforcement hooks.

```bash
git clone https://github.com/heyu-ai/yibi-stack && cd yibi-stack && make install
```

## Install

```bash
# Register marketplace (one-time)
claude plugin marketplace add heyu-ai/yibi-stack

# Install plugin
claude plugin install harness@yibi-stack
```

> **Upgrade note:** `bash-hygiene@yibi-stack` has been merged into `harness@yibi-stack`
> (including all hooks). Run
> `claude plugin uninstall bash-hygiene@yibi-stack && claude plugin install harness@yibi-stack`.
> **After installing, verify the hooks are actually firing**: ask Claude to run `set -e; true`
> with the Bash tool and to quote the reminder it gets from `bash-set-e-hint.py`. **No reminder
> means the hooks did not take effect**: do not treat the install as successful until you have run
> this check.

## What you get

| Component | Description |
|-----------|-------------|
| `harness-eval` skill | 11 維度 harness 就緒度評量；PASS/WARN/FAIL 健康清單與優先改善 TODO |
| `harness-eval-focus` skill | 針對 D1–D11 單一維度做深度稽核並提供具體修法 |
| `harness-weekly-review` skill | 每週用執行期資料（hook-events 紀錄、transcript、CI failed step、rules 必載字元）量測 rule／hook／gate 的觸發率、錯誤率與耗時，產出可機械化的 rule、該退役或修正的 hook／gate，並與上週快照比對形成閉環；可選擇寫入 Mycelium 與 Hindsight。`weekly` 子命令可接本機 scheduler 每週無人值守量測 |
| `bash-hygiene-audit` skill | 管理 hook audit log：啟用／停用記錄、查看攔截事件、統計違規比例與熱點 pattern |
| `bash-anti-patterns` skill | Full methodology guide for AP1/AP2/AP3 detection and shell quoting hygiene |
| `protect-push` skill | Git pre-push hook installer: blocks direct push to main/master from worktree branches |
| `plugin-migration-check` skill | Detects installed yibi-stack packs that were renamed/merged/split/removed and prints the exact `claude plugin uninstall`/`install` commands to fix them; also notes skills removed from a still-installed pack (with the replacement) and dangling skill symlinks |
| `plugin-cache-prune` skill | Scans `~/.claude/plugins/cache/` across all marketplaces for stale plugin version directories no longer referenced by `installed_plugins.json`, and removes them on request |
| `fleet-usage-guard` skill | Estimates recent fleet-wide transcript cost in USD/hour, deduplicates repeated request rows, and broadcasts a reason-specific stop when the user-owned threshold is exceeded |
| `set -e` PreToolUse hook | Reminds, without blocking, that `set -e` typed directly in a Bash command has no effect: the Bash tool runs `eval '...' && ...`, where zsh and bash 5 ignore errexit |
| zsh skipped-command PostToolUse and PostToolUseFailure hook | Reminds, after a Bash call, that zsh did not run a command, in two cases. A line starting with `(eval):N: no matches found:` means a glob matched no file, so empty output does not mean zero results. A line starting with `(eval):N: file exists:` means noclobber refused a `>` redirect, so the file still has its old content. The reminder also explains how to disable noclobber only in Claude Code shells |

## Use cases

- Run `harness-eval` for an 11-dimension readiness assessment, then use
  `harness-eval-focus` to investigate a weak dimension.
- Let the `set -e` hook point out that errexit does not apply to a command typed directly in the
  Bash tool. It only adds a reminder.
- Let the zsh skipped-command hook point out commands that zsh did not run, because an unquoted
  glob matched no file or because noclobber refused to overwrite a file with `>`.
- Inspect hook behavior and recurring violations with `bash-hygiene-audit`.
- Install `protect-push` to prevent worktree branches from pushing directly to main/master.
- Consult `bash-anti-patterns` for shell-safe command construction and remediation guidance.
- Run `plugin-migration-check` after a marketplace update if a skill you used to have
  seems to have disappeared, or right after any yibi-stack pack taxonomy refactor.
- Run `plugin-cache-prune` periodically to reclaim disk space from stale plugin version
  directories that accumulate under `~/.claude/plugins/cache/` every time a marketplace
  plugin is updated.
- Run `fleet-usage-guard` from a monitoring session to stop active peers when either the
  transcript-derived USD/hour rate or account quota reaches the configured boundary.

### Prevent unmatched glob errors and overwrite prompts in Claude Code shells

From the harness plugin directory, preview the change first. Run the second command only
if you want the overwrite behavior described below.

```sh
python3 scripts/zsh_agent_shell.py install
python3 scripts/zsh_agent_shell.py install --apply
python3 scripts/zsh_agent_shell.py check
```

The installer copies a marked block to the end of `~/.zshrc`, the file Claude Code reads when
it snapshots the shell (it ignores `$ZDOTDIR`; observed with 2.1.358). The block keeps
working when the versioned plugin cache changes. Run `install` again to preview an update.
Both `install` and `remove` only show a diff by default. With `--apply`, each change creates
a timestamped backup beside the real file and preserves symlinks and file permissions.

Only non-interactive shells with a nonempty `CLAUDECODE` use these settings. Claude Code
snapshots a non-interactive login shell (observed with 2.1.358). An interactive terminal that
inherited `CLAUDECODE`, for example from a tmux server started by Claude Code, is unchanged.

- `setopt no_nomatch` passes unmatched patterns literally to programs. This lets grep
  receive `--include=*.tf`. Matching globs still expand, so keep quoting patterns intended
  for a program. **If only `*.log` matches, `rm *.tmp *.log` now deletes the matching logs**
  and can report an error for the literal `*.tmp`. Previously zsh skipped the entire command.
  With no matches, `for f in *.x` runs once with the literal value `*.x`.
- **`cp` and `mv` can overwrite files without asking.** The block removes the entire alias
  if it runs `cp`/`mv` (or `gcp`/`gmv`) with `-i`, a group such as `-iv`, or `--interactive`.
  Other aliases, including `rm` and `cp='rsync -ai'`, stay in place. The separate noclobber setting below is unchanged.

`check` sources `~/.zshrc` in a `CLAUDECODE=1 zsh -lc` shell, then runs `cp` and `mv` over
existing files in a temporary directory with no input, and reads the nomatch option. A shell
function or an alias chain that still prompts therefore fails the check, although the block
only removes direct aliases. Exit 0 means the current block is installed and effective. Exit 1
means it is missing, edited, outdated or ineffective. Exit 2 means verification failed, for
example because the markers are broken, the file is unreadable, or zsh is missing or timed out.

`install` and `remove` refuse to touch a block whose content differs from what was installed.
Move your own lines outside the markers, delete the whole block by hand, and run again.

Limits:

- A function or alias chain that adds `-i` is reported by `check`, not fixed.
- A file converted to CRLF after installation counts as edited or broken; fix it by hand.
- Writing replaces the file: hard links are split, extended attributes are lost, and a
  read-only `~/.zshrc` is still rewritten (its mode is kept).
- The concurrent-edit check leaves a very short window between the re-read and the rename.
- A missing `~/.zshrc` is not created. An rc that returns early for non-interactive shells
  never reaches the block; `check` then exits 1.
- If `~/.zshrc` is a symlink into a dotfiles repository, the backup lands there too. Do not
  commit it.
- If you add lines after the block, `install` moves the block back to the end.

To disable the settings, preview with `python3 scripts/zsh_agent_shell.py remove`, then run
`python3 scripts/zsh_agent_shell.py remove --apply`. **Start a new Claude Code session after
installing, updating or removing the block.** Existing sessions keep their shell snapshot.

### Prevent noclobber failures in Claude Code shells

To let Claude Code overwrite existing files with `>`, add this line at the **end of `~/.zshrc`**,
after loading anything that enables noclobber (prezto's `directory` module does):

```zsh
if [[ -n "${CLAUDECODE:-}" ]]; then setopt clobber; fi
```

This disables noclobber only in Claude Code shells, where `CLAUDECODE` is set. Your own terminal,
without `CLAUDECODE`, keeps its existing setting. The `${CLAUDECODE:-}` default lets sourcing
the file return 0 in both cases even with nounset enabled.
Claude should tell you about this option and only edit your shell configuration if you ask it to.

Only sessions started after the change will pick it up: Claude Code snapshots shell options at
session start. The current session stays unchanged, so keep using `>|` there.

Measured on macOS with Claude Code 2.1.358 on 2027-01-01: its Bash tool used `/bin/zsh` 5.9
(`ZSH_VERSION=5.9`) with `CLAUDECODE=1`; `zsh -ic`, `zsh -c`, and the tests used zsh 5.9.3 on PATH.
With the `if` line above at the end of `~/.zshrc`,
`CLAUDECODE=1 zsh -ic 'setopt | grep -c noclobber'` printed `0`, and
`env -u CLAUDECODE zsh -c 'source ~/.zshrc; echo $?'` printed `0` with noclobber still on.
With an rc file containing `setopt nounset`, `setopt noclobber`, and the line above, running
`/bin/zsh -f -c 'source "$1"; print -r -- "status=$? noclobber=$(setopt | grep -c noclobber)"' zsh <rc>`
printed `status=0 noclobber=1` without `CLAUDECODE` and `status=0 noclobber=0` with `CLAUDECODE=1`.
Using `if [[ -n "$CLAUDECODE" ]]; then setopt clobber; fi` without a default in the same rc file
printed `CLAUDECODE: parameter not set` and `status=126 noclobber=1` without `CLAUDECODE`, so
that form is not used. The earlier `[[ -n "$CLAUDECODE" ]] && setopt clobber` form returned 1
when sourcing the file without `CLAUDECODE`, so it is not used either.

At about 07:33 on 2027-01-01, all six shell snapshots created before the `~/.zshrc` change
contained `setopt noclobber`; all five created afterwards omitted it (four were created with
the `&&` form, one with the `if` form without a default). Snapshot files are removed when
their sessions end, so these counts cannot be checked again afterwards.
After `~/.zshrc` was changed to the `${CLAUDECODE:-}` form at 08:11:46, the one snapshot
created afterwards (08:16:38) also omitted `setopt noclobber`.
In a restarted Claude Code session whose snapshot was created with the `&&` form,
`echo x > existing-file` succeeded, changed the content to `x`, and emitted no file exists error.
These observations are specific to the date and versions above.

To verify, start a new Claude Code session and ask Claude to run `echo x > existing-file` against
an existing disposable file. If no noclobber reminder appears and the file's content changes to
`x`, the setting has taken effect.

## Known Limitations

### Blocking checks and SessionStart facts are disabled, not deleted

The `rg 'a\|b'` check, the zero-width character check, and the SessionStart bash facts are no
longer registered in `hooks/hooks.json`. Their files stay in the plugin during a 14-day
observation period, so registering them again restores the old behavior. The plugin no longer
writes to the audit log that `bash-hygiene-audit` reads; only repo-local copies of the hooks do.

### Output filter detection intentionally removed

`| tail -N` / `| head -N` detection was prototyped but removed: regex cannot distinguish
semantic data filters (`git branch | grep -v main`) from safety bounds on streaming
pipelines (`kubectl logs -f | head -20`). Removing a safety bound causes hangs.
Re-adding requires proper shell AST semantics, not regex.

## License

MIT
