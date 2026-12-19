# 3rd-tools

Claude Code plugin for integrating third-party AI tools into your workflow.

## Install

```bash
# Register marketplace (one-time)
claude plugin marketplace add heyu-ai/yibi-stack

# Install plugin
claude plugin install 3rd-tools@yibi-stack
```

## What you get

| Component | Description |
|-----------|-------------|
| `codex-review` skill | 使用 OpenAI Codex 對當前 branch diff 做 code review 或 challenge 對抗模式找 bug 的 runbook |
| `codex-consult` skill | 使用 OpenAI Codex 閱讀 codebase 回答任意技術問題（第二意見）的 runbook |
| `codex-cli` skill | 委託 OpenAI Codex 實作（`-s workspace-write`）並由 Claude 驗收的 runbook；含委託契約 `contract.md` 與 rule picker |
| `agy-review` skill | 使用 Antigravity CLI（agy）對 diff 做輕量 code review 與對抗模式 bug hunt 的 runbook。預設模型 `gemini-4-hydrogen-high` |
| `agy-consult` skill | 使用 Antigravity CLI（agy）閱讀 codebase 回答任意技術問題（第二意見）的 runbook。預設模型 `gemini-4-neon-high`；把它當成跨廠商聲音前仍先讀腳本印出的 `[INFO] agy 模型`（可被 `AGY_MODEL` 覆寫回 Claude） |

| `verify-gemini-models` skill | 確認 Gemini 模型列表與 API 可用性 |

> `agy-review` 自 2026-12-09 起預設使用 `gemini-4-hydrogen-high`（agy 1.5.27 在台灣實測可用）。
> `agy-consult` 自 2026-12-09 起預設 `gemini-4-neon-high`（agy 1.5.27 在台灣實測可用）。
> `/pr-cycle-deep` 自 2026-12-13 起所有 agy stages 固定使用 `gemini-4-neon-high`；
> 已以 agy 1.5.30 在企業訂閱路徑實測文字回應成功，其他帳號仍須具備 Neon 權限。
> 明確指定模型代號（顯示名會隨 agy 版本改變），避免 auto-select 選到其他模型或 Claude 而破壞預期的模型與跨廠商 review 獨立性。

## Migration

The unused `detect-ai-slop` skill was removed from yibi-stack. There is no replacement plugin
to install.

The `agy` skill was renamed and split into `agy-review` + `agy-consult` (see the table above).
`make install`/`make uninstall` only walk currently-existing `skills/*/` directories — they do
**not** prune a symlink whose source directory was deleted or renamed. On an existing checkout,
`~/.claude/skills/agy` and `~/.agents/skills/agy` (created by a prior `make install` against the
old `plugins/3rd-tools/skills/agy/`) become dangling after this rename, silently — `git status`
does not surface it. Before re-running `make install`, remove the stale symlinks manually:

```bash
rm -f ~/.claude/skills/agy ~/.agents/skills/agy
```
