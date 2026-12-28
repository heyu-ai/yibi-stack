## Why

`/pr-retro` 在 Claude Code cloud session 用不了，有兩個原因（2026-12-27 於 PR #733 實測）：

1. **讀不到 PR**：`gh pr view` 與 `gh repo view` 走 GraphQL，cloud 的 GitHub proxy 一律回 403。
2. **存了也會消失**：結果寫在 `~/.agents/` 的 mycelium 資料庫，cloud 主機回收後就沒了。mycelium 沒有匯出或匯入功能；判斷教訓是否重複犯，也要查本機累積的歷史。

結果是使用者在手機或瀏覽器上收尾一個 PR 時，只能等回到電腦再從頭想一次。

## What Changes

- **雲端定稿、本機存檔**：在 cloud session 執行 `/pr-retro`，會讀取 PR、產生草稿並與使用者校準，再把定稿貼成該 PR 的一則留言。回到電腦執行同一個指令，會找到定稿、給使用者看過，再照現有流程存檔。
- **讀取改用 REST**：PR 與 repo 身分的查詢改用 REST，本機與 cloud 共用同一套，不為 cloud 另開一條路徑。
- **公開 repo 先問**：repo 不是私有時，貼文前顯示全文、說明會公開，使用者明確同意才貼。
- **不重複存**：同一份定稿最多只存一筆 retro。

分兩個 PR 交付。PR 1 只改讀取，本機行為不變。PR 2 加入交接；它的第一個任務是在真的 cloud session 驗證能不能留言，不能就停下來重新討論。

## User Stories

### US-001：在任何環境讀到 PR 資料

**Persona**：在手機上用 cloud session 收尾 PR 的開發者
**Action**：執行 `/pr-retro --pr <n>`
**Outcome**：agent 讀得到 PR，能產生有依據的草稿；在本機執行時結果與以前相同

**Acceptance Criteria**：

- AC-001-1：指定 PR 編號時，取得 PR 的網址、標題、內文、狀態、合併時間、標籤、增刪行數、commit 標題、檔案清單與 AI reviewer 的留言，過程中不送出 GraphQL 請求。
- AC-001-2：PR 已合併時，狀態顯示為 `MERGED`，不會因為 REST 回 `closed` 而被當成「關閉但沒合併」。
- AC-001-3：沒有指定編號時，依目前分支找到唯一對應的 PR；找不到或無法判斷是哪一個時停止，並要求提供 `--pr <n>`。
- AC-001-4：PR 所屬 repo 由 PR 的實際網址決定；目前目錄的 repo 不同或查不到時，仍要求使用者確認專案。
- AC-001-5：任何一段讀取失敗時停止並說明原因，不用部分資料產生草稿。

### US-002：在 cloud session 定稿並留在 PR 上

**Persona**：同上，手邊沒有電腦
**Action**：校準五題草稿並確認
**Outcome**：定稿保存在 PR 留言，回到電腦可以接手

**Acceptance Criteria**：

- AC-002-1：在 cloud session 不寫入 mycelium 與 Hindsight，並明確告訴使用者「還沒存檔，也還沒查過前例」。
- AC-002-2：使用者確認定稿後，PR 上出現一則留言，內容包含人看得懂的五題回顧，以及本機可以解析的同一份定稿。
- AC-002-3：repo 不是私有或查不到可見度時，先顯示留言全文並說明會公開；使用者沒有明確同意就不貼。
- AC-002-4：同一份定稿重複送出時，沿用既有留言，不產生第二則。
- AC-002-5：貼文失敗或結果不明時，不宣稱成功，並顯示完整內容讓使用者自行保存或貼上。

### US-003：回到電腦接手定稿並存檔

**Persona**：回到自己電腦的同一位開發者
**Action**：執行 `/pr-retro --pr <n>`
**Outcome**：不用重想，確認後完成存檔與教訓分派

**Acceptance Criteria**：

- AC-003-1：PR 上有自己貼的有效定稿時，用它取代 agent 推論的草稿，顯示給使用者確認後才寫入。
- AC-003-2：別人貼的、內容被改過的、或屬於其他 PR 的定稿不採用，並說明原因。
- AC-003-3：同一份定稿已經存過時，不再新增 retro 記錄，並顯示既有記錄的 id。
- AC-003-4：沒有有效定稿時，照現有流程推論草稿，不多出步驟。
- AC-003-5：採用定稿時不記錄這次本機 session 的 token 用量，因為回顧是在 cloud session 完成的。

## Non-Goals

- **不把 mycelium 搬上雲端**：共用資料庫要處理帳號、金鑰與資料搬移，成本遠大於這個需求。
- **不在 cloud 判斷教訓是否重複犯，也不寫入教訓**：歷史資料只在本機。
- **不改 Evidence Gate、Promotion Gate 與 Lesson Classifier**。
- **不讓 `/pr-retro-hard` 支援 cloud**：它需要 cloud 主機沒有的 codex 與 agy。
- **不處理其他 cloud 不能用的 skill**：例如 `pr-control-log` 有自己一份 `detect-pr.sh`，本 change 不動它。
- **不自動存檔**：本機不會在背景掃描定稿，要由使用者執行指令。

## Capabilities

### New Capabilities

- `retro-pr-context-read`：以 REST 取得 PR 身分與 retro 所需的 context，本機與 cloud 共用。
- `retro-cloud-handoff`：cloud session 把使用者確認過的定稿貼成 PR 留言，本機接手並存檔一次。

### Modified Capabilities

（無）

## Impact

- Affected specs：新增 `retro-pr-context-read`、`retro-cloud-handoff`
- Affected code：
  - New：`plugins/growth/skills/pr-retrospective/scripts/pr_context.py`
  - New：`plugins/growth/skills/pr-retrospective/scripts/retro_handoff.py`
  - New：`scripts/tests/test_retro_pr_context.py`、`scripts/tests/test_retro_handoff.py`
  - Modified：`plugins/growth/skills/pr-retrospective/scripts/bootstrap.sh`、`detect-pr.sh`
  - Modified：`plugins/growth/skills/pr-retrospective/SKILL.md`、`plugins/growth/commands/pr-retro.md`
  - Modified：`scripts/tests/test_retro_bootstrap.py`（stub 目前綁定 `gh pr view` 的呼叫形式）
  - Modified：`README.md`（兩個 PR 都完成並實測後，才把 `pr-retrospective` 移出「不能用」名單）
  - Modified：plugin 版號與 `CHANGELOG.md`（兩個 PR 各升一次）

## 假設

單一來源是 [problem-frame.md](problem-frame.md) 的 W1–W7，本節只列會改變方向的兩條：

| # | 假設內容 | 若不成立的影響 |
|---|----------|----------------|
| W1 | cloud 的 `gh api` 可以對附掛的 repo 建立留言（未實測） | PR 2 停止，與使用者重新討論交接方式 |
| W2 | 留言作者是使用者本人（未實測） | 重新設計身分驗證；不得放寬成接受任何人的留言 |

## 硬性限制

| # | 限制 | 來源 |
|---|------|------|
| C1 | cloud session 不能用 GraphQL，也讀不到沒有附掛的 repo | 官方文件「GitHub proxy」 |
| C2 | GitHub 單則留言上限 65,536 字元 | GitHub API；超過時停止並顯示內容，不截斷 |
| C3 | `yibi-stack` 是公開 repo，PR 留言任何人都看得到，也任何人都能留言 | 2026-12-28 以 `gh api` 確認 |
| C4 | 腳本只用 Python 標準函式庫，並支援 macOS 內建的 bash 3.2 | 隨 plugin 安裝，沒有依賴安裝步驟 |

## Out of Scope

| 功能 | 排除原因 | 未來考量 |
|------|----------|----------|
| mycelium 匯出／匯入或雲端同步 | 牽涉帳號與金鑰，超出需求 | 若更多 skill 需要跨機器共用再評估 |
| 存檔後自動刪除或標記 PR 留言 | 刪除無法復原；留言本身也是 PR 的討論記錄 | 使用者覺得干擾時再加 |
| 記錄 cloud session 的 token 用量 | 要從雲端主機帶出 transcript 統計，與回顧內容無關 | 有成本分析需求時再加 |
| `pr-control-log` 改用 REST | 另一個 skill，有自己的腳本與測試 | `pr_context.py` 穩定後可沿用 |

## Done 定義

- [ ] US-001 至 US-003 的 AC 均已實作
- [ ] `testplan.md` 的 auto TC 都有以 `tc:` 綁定的測試，Manual Verification 全數勾選（`check_testplan_trace.py --strict` exit 0）
- [ ] 在真的 cloud session 對一個已合併的 PR 走完「雲端定稿、本機存檔」，mycelium 只有一筆，內容與定稿相同
- [ ] 本機不使用 cloud 的流程與改動前相同
- [ ] 兩個 PR 都已 code review 並合併
