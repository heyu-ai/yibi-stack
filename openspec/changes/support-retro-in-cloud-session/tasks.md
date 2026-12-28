# Tasks：support-retro-in-cloud-session

> [PRIORITY-REVIEW] 優先序由系統自動推導，請確認後移除此行。

分兩個 PR：第 1–3 節是 PR 1（讀取），第 4–8 節是 PR 2（交接）。每節先寫會失敗的測試，確認是因為缺少功能而失敗，再實作。
TC 與 MV 的內容見 [testplan.md](testplan.md)，介面與 exit code 見 [design.md](design.md)。

## 1. PR 1：讀取腳本（US-001，P1，後面都依賴它）

- [ ] 1.1 建立共用的 fake `gh`：只接受 `gh api` 加 REST 路徑，會檢查參數、支援分頁、記錄每次呼叫；先以 RETCTX-EG-001 證明它真的會擋下 GraphQL。target：`scripts/tests/test_retro_pr_context.py`
- [ ] 1.2 Red-first：撰寫 RETCTX-ST-001、ST-002、DT-001、CV-001、EG-002、SMK-001，涵蓋「Read PR context without GraphQL」「Report merged, closed and open states distinctly」「Stop on any failed PR read」。
- [ ] 1.3 Red-first：撰寫 RETCTX-ST-003、ST-004、DT-002、DT-003、CV-002、VL-002、EG-003、EG-004，涵蓋「Detect the PR from the current branch」「Determine the repository from the PR URL」。
- [ ] 1.4 依 design D1–D3 實作 `context`、`detect`、`cwd-repo`、`identity`，讓 1.2 與 1.3 轉綠。target：`plugins/growth/skills/pr-retrospective/scripts/pr_context.py`

## 2. PR 1：接到現有流程

- [ ] 2.1 把 `scripts/tests/test_retro_bootstrap.py` 的 stub 從 `gh pr view`／`gh repo view` 改成 REST，保留原有每個情境的斷言；新增 RETCTX-DT-004、DT-005、VL-001、EG-005、SMK-002。此時應為紅燈。
- [ ] 2.2 `bootstrap.sh` 與 `detect-pr.sh` 改呼叫 `pr_context.py`，輸出的 KEY=VALUE 不變，讓 2.1 轉綠。
- [ ] 2.3 Red-first 撰寫 RETCTX-VL-003，再把 SKILL.md Step 1 的四個 `gh pr` 指令換成一個 `context` 指令。
- [ ] 2.4 對 1.2 至 2.3 的測試做突變檢查，至少涵蓋：狀態轉換、只讀第一頁、單一請求失敗被忽略、`upstream` 與 `origin` 順序對調。每個突變都要轉紅。

## 3. PR 1：收尾

- [ ] 3.1 執行 MV-003，對至少 3 個真實 PR 比對新舊讀法，把差異與說明寫進 PR。
- [ ] 3.2 以 `scripts/sync-plugin-versions.sh` 升 plugin 版號、更新 `CHANGELOG.md`。README 的「不能用」名單先不改。
- [ ] 3.3 `make ci` 通過後開 PR 1。

## 4. PR 2：先驗證雲端能不能留言（擋住後面所有任務）

- [ ] 4.1 在真的 cloud session 依序確認：空內容的留言請求回 422 而不是 403；`gh api user` 查得到登入者；在使用者同意的 PR 上貼一則留言，作者是使用者本人。結果寫回 problem-frame.md 的 W1、W2。
- [ ] 4.2 任一項不成立就停止，向使用者回報並重新討論交接方式，不進入第 5 節。

## 5. PR 2：定稿與貼文（US-002，P1）

- [ ] 5.1 Red-first：撰寫 RETHND-CV-001、CV-002、CV-003、EG-001、EG-002、VL-001，涵蓋「Confirmed draft is kept on the PR as a comment」。id 的預期值以 `shasum` 另外算出，不用被測程式產生。target：`scripts/tests/test_retro_handoff.py`
- [ ] 5.2 依 design D5 實作 `render`，讓 5.1 轉綠。target：`plugins/growth/skills/pr-retrospective/scripts/retro_handoff.py`
- [ ] 5.3 Red-first：撰寫 RETHND-DT-002、DT-003、ST-002、ST-003、EG-003、EG-004、EG-005，涵蓋「Non-private repositories need separate consent」「Resubmitting the same draft reuses the comment」「Failed or unclear posting is never reported as success」。
- [ ] 5.4 依 design D6 實作 `post`，讓 5.3 轉綠。

## 6. PR 2：接手與查重（US-003，P1）

- [ ] 6.1 Red-first：撰寫 RETHND-DT-004、ST-004、ST-005、EG-006，涵蓋「Untrusted or mismatched drafts are rejected」與「Local session adopts a valid draft after confirmation」的查找部分。
- [ ] 6.2 Red-first：撰寫 RETHND-DT-005、EG-007、SMK-003，使用真的 `mycelium` 與暫存資料庫，涵蓋「The same draft is stored only once」。
- [ ] 6.3 依 design D7、D8 實作 `find` 與 `stored`，讓 6.1 與 6.2 轉綠。

## 7. PR 2：流程文件

- [ ] 7.1 Red-first：撰寫 RETHND-DT-001、SMK-001、SMK-002、ST-001，再讓 `bootstrap.sh` 輸出 `RETRO_MODE`，cloud 模式不要求 `mycelium`，涵蓋「Cloud session stores nothing and says so」。
- [ ] 7.2 Red-first：撰寫 RETHND-VL-002 至 VL-007、ST-006，再修改 SKILL.md：新增「採用雲端定稿」與「貼出定稿（cloud 模式）」兩段，並在 Step 0、2、3、4 依 `RETRO_MODE` 與 `find` 的結果分流，涵蓋「No valid draft leaves the normal flow unchanged」「Adopted drafts omit local token usage」。
- [ ] 7.3 更新 `plugins/growth/commands/pr-retro.md` 的用法說明。
- [ ] 7.4 對第 5 至 7 節的測試做突變檢查，至少涵蓋：拿掉作者檢查、拿掉 id 重算、`internal` 當成私有、逾時後直接重送、標籤改成前綴比對、省略讀回。每個突變都要轉紅。

## 8. PR 2：收尾

- [ ] 8.1 執行 MV-001、MV-002、MV-004、MV-005。雲端以 PR 分支的檔案執行；公開 repo 的貼文要先取得使用者同意。
- [ ] 8.2 MV 全部通過後，把 `pr-retrospective` 移出 README 中英兩段的「不能用」名單，加入 `/pr-retro-hard`，並說明「雲端定稿後要回電腦再執行一次才算存檔」。
- [ ] 8.3 升 plugin 版號、更新 `CHANGELOG.md`。
- [ ] 8.4 `check_testplan_trace.py --strict --change support-retro-in-cloud-session` exit 0，`make ci` 通過後開 PR 2。
