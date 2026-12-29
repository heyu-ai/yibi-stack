# Tasks：add-retro-cloud-handoff

> [PRIORITY-REVIEW] 優先序由系統自動推導（US-002、US-003 皆為 P1：缺一就無法交接），請確認後移除此行。

前置條件：`read-retro-pr-context-over-rest` 已合併。
每節先寫會失敗的測試，確認是因為缺少功能而失敗，再實作。
TC 與 MV 的內容見 [testplan.md](testplan.md)，介面與 exit code 見 [design.md](design.md)。

## 1. 先驗證雲端能不能留言（擋住後面所有任務）

- [ ] 1.1 在真的 cloud session 依序確認：空內容的留言請求回 422 而不是 403；`gh api user` 查得到登入者；在使用者同意的 PR 上貼一則留言，作者是使用者本人。結果寫回 problem-frame.md 的 W1、W2。
- [ ] 1.2 任一項不成立就停止，向使用者回報並重新討論交接方式，不進入第 2 節。

## 2. 定稿與貼文（US-002）

- [ ] 2.1 Red-first：撰寫 RETHND-CV-001、RETHND-CV-002、RETHND-CV-003、RETHND-EG-001、RETHND-EG-002、RETHND-VL-001，涵蓋「Confirmed draft is kept on the PR as a comment」。id 的預期值以 `shasum` 另外算出，不用被測程式產生。target：`scripts/tests/test_retro_handoff.py`
- [ ] 2.2 依設計決策「D2：定稿放在 PR 留言，由同一份 JSON 產生可讀內容」實作 `render`，讓 2.1 轉綠。target：`plugins/growth/skills/pr-retrospective/scripts/retro_handoff.py`
- [ ] 2.3 Red-first：撰寫 RETHND-DT-002、RETHND-DT-003、RETHND-ST-002、RETHND-ST-003、RETHND-EG-003、RETHND-EG-004、RETHND-EG-005，涵蓋「Non-private repositories need separate consent」「Resubmitting the same draft reuses the comment」「Failed or unclear posting is never reported as success」。
- [ ] 2.4 依設計決策「D3：貼文要有同意，公開 repo 要有針對公開的同意」實作 `post`，讓 2.3 轉綠。

## 3. 接手與查重（US-003）

- [ ] 3.1 Red-first：撰寫 RETHND-DT-004、RETHND-ST-004、RETHND-ST-005、RETHND-EG-006，涵蓋「Untrusted or mismatched drafts are rejected」與「Local session adopts a valid draft after confirmation」的查找部分。
- [ ] 3.2 Red-first：撰寫 RETHND-DT-005、RETHND-EG-007、RETHND-SMK-003，使用真的 `mycelium` 與暫存資料庫，涵蓋「The same draft is stored only once」。
- [ ] 3.3 依設計決策「D4：只採用目前登入者自己的定稿」實作 `find` 與 `stored`，讓 3.1 與 3.2 轉綠。

## 4. 流程文件

- [ ] 4.1 Red-first：撰寫 RETHND-DT-001、RETHND-SMK-001、RETHND-SMK-002、RETHND-ST-001，再依設計決策「D1：以 `CLAUDE_CODE_REMOTE=true` 判斷 cloud session」讓 `bootstrap.sh` 輸出 `RETRO_MODE`，cloud 模式不要求 `mycelium`，涵蓋「Cloud session stores nothing and says so」。
- [ ] 4.2 Red-first：撰寫 RETHND-VL-002、RETHND-VL-003、RETHND-VL-004、RETHND-VL-005、RETHND-VL-006、RETHND-VL-007、RETHND-ST-006，再依設計決策「D5：採用定稿時只取代「推論草稿」這一步」修改 SKILL.md：新增「採用雲端定稿」與「貼出定稿（cloud 模式）」兩段，並在 Step 0、2、3、4 依 `RETRO_MODE` 與 `find` 的結果分流，涵蓋「No valid draft leaves the normal flow unchanged」「Adopted drafts omit local token usage」。
- [ ] 4.3 Red-first：撰寫 RETHND-VL-008，再依設計決策「D6：`/pr-retro-hard` 在 cloud 模式直接停止」修改 `plugins/growth/skills/pr-retro-hard/SKILL.md`。
- [ ] 4.4 更新 `plugins/growth/commands/pr-retro.md` 的用法說明。
- [ ] 4.5 對第 2 至 4 節的測試做突變檢查，至少涵蓋：拿掉作者檢查、拿掉 id 重算、`internal` 當成私有、逾時後直接重送、標籤改成前綴比對、查詢筆數改回預設值、省略讀回。每個突變都要轉紅。

## 5. 真實環境與收尾

- [ ] 5.1 執行 MV-001、MV-002、MV-003、MV-004。雲端以 PR 分支的檔案執行；公開 repo 的貼文要先取得使用者同意。
- [ ] 5.2 MV 全部通過後，把 `pr-retrospective` 移出 README 中英兩段的「不能用」名單，加入 `/pr-retro-hard`，並說明「雲端定稿後要回電腦再執行一次才算存檔」。
- [ ] 5.3 升 plugin 版號、更新 `CHANGELOG.md`。
- [ ] 5.4 `check_testplan_trace.py --strict --change add-retro-cloud-handoff` exit 0，`make ci` 通過。
