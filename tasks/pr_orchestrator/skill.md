# pr_orchestrator — Developer Reference

## Module Purpose

PR 生命週期 Orchestrator 的 Python 實作層。管理可中斷/可 resume 的 state machine，
封裝 gh CLI 呼叫、CI log 解析、fixer 執行、spawn-manifest 生成。

## Entry Point

```bash
uv run python -m tasks.pr_orchestrator <command> [options]
```

## Commands

| Command | 說明 |
|---------|------|
| `detect [--pr N] [--branch B]` | 偵測 PR，建立初始 state file |
| `transition --pr N --to STATE [--reason R]` | `REVIEW_DONE` 須帶 Step 3.0 的 `--review-head SHA`；回到 `DETECTED` 從 GitHub 刷新 HEAD；`MERGED` 需同一已核可 SHA 的合併收據 |
| `ship-check --pr N` | 遠端 HEAD 等於已審 SHA 且該 commit CI 全綠時，記錄核可 HEAD 並輸出 SHA；HEAD 漂移或缺審查證據時轉 `BLOCKED` |
| `status [--pr N]` | 顯示 state JSON，含用於 `gh --repo` 的 `repo_selector`（含 hostname） |
| `resume [--pr N]` | 顯示 resume 指引與 blockers；若同一核可 HEAD 已合併，核對 GitHub 收據後補記 `MERGED` |
| `log-view [--pr N]` | 顯示 transition JSONL log |
| `gc --pr N [--dry-run]` | 清理已完成 PR 的 runtime 暫存 |

## State File Location

- Active: `.runtime/pr_orchestrator/<pr>.json`
- Archive: `~/.claude/pr_orchestrator/<repo>/<pr>.json`（CLEANED 後搬移）

## Fixer Extension

在 `tasks/pr_orchestrator/fixers/` 新增 fixer：

1. 繼承 `BaseFixer`，設定 `name`，實作 `can_fix(log_text)` 和 `run(repo_root, pr_files)`
2. 在 `registry.py` 的 `_FIXERS` list 中加入實例

## Test IDs

- State machine: `PROR-DT-NNN`
- Service integration: `PROR-ST-NNN`
- Edge cases: `PROR-EG-NNN`

## Agent Interface

見 `skills/pr-cycle-fast/SKILL.md`。
