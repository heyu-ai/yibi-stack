## Why

`/pr-retro` 在 Claude Code cloud session 第一步就失敗：`gh pr view` 與 `gh repo view` 走 GraphQL，
cloud 的 GitHub proxy 一律回 403（2026-12-27 於 PR #733 實測）。

這是讓 `/pr-retro` 支援雲端的第一步，只解決「讀不到」。讀到之後怎麼保存，由後續的 change
`add-retro-cloud-handoff` 處理。分成兩個 change，是因為後者要先證實雲端能留言；就算不成立，本 change 仍可單獨交付與歸檔。

## What Changes

- PR 與 repo 身分的查詢改用 REST，本機與 cloud 共用同一套，不為 cloud 另開一條路徑。
- 本機得到的資料與流程維持不變。

## User Stories

### US-001：在任何環境讀到 PR 資料

**Persona**：在手機上用 cloud session 收尾 PR 的開發者
**Action**：執行 `/pr-retro --pr <n>`
**Outcome**：agent 讀得到 PR，能產生有依據的草稿；在本機執行時結果與以前相同

**Acceptance Criteria**：

- AC-001-1：指定 PR 編號時，取得 PR 的網址、標題、內文、狀態、合併時間、標籤、增刪行數、commit（SHA、標題、內文、時間與作者姓名）、檔案清單與 AI reviewer 的留言，過程中不送出 GraphQL 請求。
- AC-001-2：PR 已合併時，狀態顯示為 `MERGED`，不會因為 REST 回 `closed` 而被當成「關閉但沒合併」。
- AC-001-3：沒有指定編號時，依目前分支找到唯一對應的 PR；找不到或無法判斷是哪一個時停止，並要求提供 `--pr <n>`。
- AC-001-4：PR 所屬 repo 由 PR 的實際網址決定；目前目錄的 repo 不同或查不到時，仍要求使用者確認專案。
- AC-001-5：任何一段讀取失敗時停止並說明原因，不用部分資料產生草稿。

## Non-Goals

- **不宣稱 `/pr-retro` 已支援雲端**：完成後雲端讀得到 PR，但結果仍不會保留，README 的「不能用」名單不變。
- **不處理其他用到 `gh pr` 的 skill**：例如 `pr-control-log` 有自己一份 `detect-pr.sh`。
- **不改 AI reviewer 留言的篩選規則**。

## Capabilities

### New Capabilities

- `retro-pr-context-read`：以 REST 取得 PR 身分與 retro 所需的 context，本機與 cloud 共用。

### Modified Capabilities

（無）

## Impact

- Affected specs：新增 `retro-pr-context-read`
- Affected code：
  - New：`plugins/growth/skills/pr-retrospective/scripts/pr_context.py`
  - New：`scripts/tests/test_retro_pr_context.py`
  - Modified：`plugins/growth/skills/pr-retrospective/scripts/bootstrap.sh`、`detect-pr.sh`
  - Modified：`plugins/growth/skills/pr-retrospective/SKILL.md`
  - Modified：`scripts/tests/test_retro_bootstrap.py`（stub 目前綁定 `gh pr view` 的呼叫形式）
  - Modified：plugin 版號與 `CHANGELOG.md`

## 假設

單一來源是 [problem-frame.md](problem-frame.md) 的 W。其中 W1 已於 2026-12-28 在 cloud session 實測成立（範圍見 design.md 的 Risks）。

## 硬性限制

| # | 限制 | 來源 |
|---|------|------|
| C1 | cloud session 不能用 GraphQL，也讀不到沒有附掛的 repo | 官方文件「GitHub proxy」 |
| C2 | 腳本只用 Python 標準函式庫，並支援 macOS 內建的 bash 3.2 | 隨 plugin 安裝，沒有依賴安裝步驟 |

## Out of Scope

| 功能 | 排除原因 | 未來考量 |
|------|----------|----------|
| 雲端定稿與本機接手 | 依賴尚未實測的假設 | `add-retro-cloud-handoff` |
| `pr-control-log` 改用 REST | 另一個 skill，有自己的腳本與測試 | `pr_context.py` 穩定後可沿用 |

## Done 定義

- [ ] US-001 的 AC 均已實作
- [ ] `testplan.md` 的 auto TC 都有以 `tc:` 綁定的測試，Manual Verification 全數勾選（`check_testplan_trace.py --strict` exit 0）
- [ ] 四個子指令都在真的 cloud session 執行成功
- [ ] 本機流程與改動前相同
- [ ] 已 code review 並合併
