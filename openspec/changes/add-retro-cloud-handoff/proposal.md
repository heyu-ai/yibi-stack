## Why

`/pr-retro` 的結果寫在 `~/.agents/` 的 mycelium 資料庫，cloud 主機回收後就消失。mycelium 沒有匯出或匯入功能；
判斷教訓是否重複犯，也要查本機累積的歷史。結果是使用者在手機或瀏覽器上收尾一個 PR 時，只能等回到電腦再從頭想一次。

前置 change `read-retro-pr-context-over-rest` 讓雲端讀得到 PR；本 change 讓雲端討論的結果能帶回本機。

## What Changes

- **雲端定稿、本機存檔**：在 cloud session 執行 `/pr-retro`，會產生草稿並與使用者校準，再把定稿貼成該 PR 的一則留言。回到電腦執行同一個指令，會找到定稿、給使用者看過，再照現有流程存檔。
- **公開 repo 先問**：repo 不是私有時，貼文前顯示全文、說明會公開，使用者明確同意才貼。
- **不重複存**：同一份定稿最多只存一筆 retro。

第一個任務是在真的 cloud session 驗證能不能留言，不能就停下來重新討論，不實作後面的部分。

## User Stories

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
- **不讓 `/pr-retro-hard` 支援 cloud**：它需要 cloud 主機沒有的 codex 與 agy，在 cloud 會直接停止。
- **不處理其他 cloud 不能用的 skill**。
- **不自動存檔**：本機不會在背景掃描定稿，要由使用者執行指令。

## Capabilities

### New Capabilities

- `retro-cloud-handoff`：cloud session 把使用者確認過的定稿貼成 PR 留言，本機接手並存檔一次。

### Modified Capabilities

（無）

## Impact

- Affected specs：新增 `retro-cloud-handoff`
- Affected code：
  - New：`plugins/growth/skills/pr-retrospective/scripts/retro_handoff.py`
  - New：`scripts/tests/test_retro_handoff.py`
  - Modified：`plugins/growth/skills/pr-retrospective/scripts/bootstrap.sh`（輸出 `RETRO_MODE`）
  - Modified：`plugins/growth/skills/pr-retrospective/SKILL.md`、`plugins/growth/skills/pr-retro-hard/SKILL.md`、`plugins/growth/commands/pr-retro.md`
  - Modified：`README.md`（實測通過後，才把 `pr-retrospective` 移出「不能用」名單）
  - Modified：plugin 版號與 `CHANGELOG.md`

## 假設

單一來源是 [problem-frame.md](problem-frame.md) 的 W，本節只列會改變方向的兩條：

| # | 假設內容 | 若不成立的影響 |
|---|----------|----------------|
| W1 | cloud 的 `gh api` 可以對附掛的 repo 建立留言（未實測） | 本 change 停止，與使用者重新討論交接方式 |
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

## Done 定義

- [ ] US-002 與 US-003 的 AC 均已實作
- [ ] `testplan.md` 的 auto TC 都有以 `tc:` 綁定的測試，Manual Verification 全數勾選（`check_testplan_trace.py --strict` exit 0）
- [ ] 在真的 cloud session 對一個已合併的 PR 走完「雲端定稿、本機存檔」，mycelium 只有一筆帶 `handoff-<id>` 標籤的記錄，五題與定稿語意對應
- [ ] 本機沒有定稿時的流程與改動前相同
- [ ] 已 code review 並合併
