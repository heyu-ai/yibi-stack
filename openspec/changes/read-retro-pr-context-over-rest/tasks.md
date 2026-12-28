# Tasks：read-retro-pr-context-over-rest

> [PRIORITY-REVIEW] 優先序由系統自動推導（全部為 P1：`add-retro-cloud-handoff` 依賴它），請確認後移除此行。

每節先寫會失敗的測試，確認是因為缺少功能而失敗，再實作。
TC 與 MV 的內容見 [testplan.md](testplan.md)，介面與 exit code 見 [design.md](design.md)。

## 1. 讀取腳本

- [x] 1.1 建立共用的 fake `gh`：只接受 `gh api` 加 REST 路徑，會檢查參數、支援分頁、記錄每次呼叫；先以 RETCTX-EG-001 證明它真的會擋下 GraphQL。target：`scripts/tests/test_retro_pr_context.py`
- [x] 1.2 Red-first：撰寫 RETCTX-ST-001、RETCTX-ST-002、RETCTX-DT-001、RETCTX-CV-001、RETCTX-EG-002、RETCTX-SMK-001，涵蓋「Read PR context without GraphQL」「Report merged, closed and open states distinctly」「Stop on any failed PR read」。
- [x] 1.3 Red-first：撰寫 RETCTX-ST-003、RETCTX-ST-004、RETCTX-ST-005、RETCTX-DT-002、RETCTX-DT-003、RETCTX-CV-002、RETCTX-VL-002、RETCTX-EG-003、RETCTX-EG-004，涵蓋「Detect the PR from the current branch」「Determine the repository from the PR URL」。
- [x] 1.4 依設計決策「D1：本機與 cloud 共用同一條 REST 讀取路徑」「D2：目前目錄的 repo 由 git remote 解析，再以 REST 取得正式名稱」「D3：依分支找 PR 時，無法判斷就停止」實作 `context`、`cwd-repo`、`identity`、`detect`，讓 1.2 與 1.3 轉綠。target：`plugins/growth/skills/pr-retrospective/scripts/pr_context.py`

## 2. 接到現有流程

- [x] 2.1 把 `scripts/tests/test_retro_bootstrap.py` 的 stub 從 `gh pr view`／`gh repo view` 改成 REST，保留原有每個情境的斷言；新增 RETCTX-DT-004、RETCTX-DT-005、RETCTX-VL-001、RETCTX-EG-005、RETCTX-SMK-002。此時應為紅燈。
- [x] 2.2 `bootstrap.sh` 與 `detect-pr.sh` 改呼叫 `pr_context.py`，輸出的 KEY=VALUE 不變，讓 2.1 轉綠。
- [x] 2.3 Red-first：撰寫 RETCTX-VL-003，再把 SKILL.md Step 1 的四個 `gh pr` 指令換成一個 `context` 指令。
- [x] 2.4 對第 1、2 節的測試做突變檢查，至少涵蓋：狀態轉換、只讀第一頁、單一請求失敗被忽略、`upstream` 與 `origin` 順序對調、`head` 使用舊的擁有者名稱。每個突變都要轉紅。

## 3. 真實環境與收尾

- [x] 3.1 執行 MV-001：對至少 3 個真實 PR 比對新舊讀法，把差異與說明寫進 PR。
- [x] 3.2 執行 MV-002：在真的 cloud session 跑過所有子指令，結果寫回 problem-frame.md 的 W1。不通過就不合併。
- [x] 3.3 以 `scripts/sync-plugin-versions.sh` 升 plugin 版號、更新 `CHANGELOG.md`。README 的「不能用」名單不改。
- [x] 3.4 `check_testplan_trace.py --strict --change read-retro-pr-context-over-rest` exit 0，`make ci` 通過。
