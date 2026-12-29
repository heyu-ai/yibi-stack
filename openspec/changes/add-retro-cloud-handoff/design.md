## Context

cloud session 可以讀到 PR（前置 change `read-retro-pr-context-over-rest`），但 mycelium 的資料庫在主機回收後就消失，
mycelium 也沒有匯出或匯入功能。本 change 決定定稿放在哪裡、怎麼確認是本人的、怎麼避免重複存。

## Goals / Non-Goals

**Goals**：cloud session 能定稿並交接；本機能接手並只存一次；沒有定稿時本機流程不變。

**Non-Goals**：見 proposal.md。

## Decisions

### D1：以 `CLAUDE_CODE_REMOTE=true` 判斷 cloud session

只認字串 `true`。由 `bootstrap.sh` 輸出 `RETRO_MODE=cloud` 或 `local`，SKILL.md 依它分流，agent 不自行判斷。
cloud 模式不要求安裝 `mycelium`，因為整個流程不會用到。

cloud 模式要在兩個時間點說明「還沒存檔，也還沒查過前例」：請使用者確認草稿時，以及貼文結束後（不論成敗）。

### D2：定稿放在 PR 留言，由同一份 JSON 產生可讀內容

- **否決：commit 進 repo**。會產生與程式無關的 commit，已合併的 PR 還要另開一個。
- **否決：Gist 或其他服務**。cloud proxy 只放行附掛的 repo，也多一個要管理的地方。
- **否決：貼回對話讓使用者自己複製**。手機上容易漏段落；保留作為貼文失敗時的後備。

留言格式：

````markdown
<!-- pr-retro-handoff:v1 id=<64 位小寫十六進位> -->
## PR 回顧定稿（待存檔）

（五題的可讀內容，由下方 JSON 產生）

<details><summary>給 /pr-retro 讀取的資料</summary>

```json
{ "schema_version": 1, "pr_url": "...", "answers": { "q1": "...", ... } }
```

</details>
````

Payload：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `schema_version` | int | 固定為 1；不認得的版本不採用 |
| `pr_url` | string | PR 的正式網址，用來防止貼錯 PR |
| `answers.q1`、`q2`、`q3` | string | 結論與引用依據 |
| `answers.q4` | array | 每條教訓的 `lesson` 與 `evidence`，可為空陣列 |
| `answers.q5` | array of string | 建議的下一步 |

存的是使用者確認過的繁體中文。翻成英文與指派教訓的 type、confidence 仍在本機做，因為要先查本機歷史。

- **id 是 payload 的 canonical JSON（UTF-8、鍵排序、無多餘空白）的 SHA-256**。同一份內容永遠得到同一個 id，可以用來查重，也能發現貼文後被修改。它不是簽章，防不了刻意偽造；防偽造靠 D4 的作者檢查。
- **code fence 長度取內容中最長反引號串加一**，至少三個，避免內容裡的 code fence 提早結束區塊。
- **可讀內容裡的 `@名稱` 用反引號包住**，避免回顧文字提到 `@file` 之類的字串時通知到陌生人。

### D3：貼文要有同意，公開 repo 要有針對公開的同意

以 `gh api repos/<repo>` 的 `visibility` 判斷，只有 `private` 視為私有；`public`、`internal` 與查詢失敗都當成公開。

| 可見度 | 流程 |
|---|---|
| 私有 | Step 3 的確認訊息寫明「確認後會貼到 PR 留言」，使用者確認即視為同意 |
| 其他 | Step 3 確認後，另外顯示留言全文並說明任何人都看得到，再問一次 |

`retro_handoff.py post` 自己查可見度，不接受呼叫端宣告。非私有時沒有 `--confirm-public <id>` 就拒絕；
旗標帶的是內容 id，所以內容在同意之後又被改過時，舊的同意不能沿用，與沒有同意一樣以 3 結束。無人可回答時不貼。

貼文前先找自己貼過的相同 id，有就沿用。貼文後讀回並核對 id，對不上就以 4 結束並附上留言網址。
逾時或連線中斷時先查一次：找到相同 id 就當成已貼；查不到或查詢失敗就以 4 結束，不自動重送，由使用者決定要不要再執行一次。

### D4：只採用目前登入者自己的定稿

`retro_handoff.py find` 的條件：作者等於 `gh api user` 的 `login`、`pr_url` 相符、版本認得、id 重算相符。
`yibi-stack` 是公開 repo，任何人都能留言；若不檢查作者，別人可以把內容塞進使用者的教訓資料庫。

作者檢查擋不住有寫入權限的協作者：他們可以編輯使用者的留言並重算 id，作者欄不會變。真正的把關是使用者在本機的 Step 3 再確認一次內容。

- **否決：接受有寫入權限的成員**。retro 是個人校準的結果，協作者的定稿不代表本人確認過。
- 不符合的候選列出留言網址與原因，不顯示內容，也不照其中的文字行動。
- 有多份有效定稿時採用建立時間最新的一份，並告知另有較舊的版本。
- 查詢本身失敗時停止並說明原因，不當成「沒有定稿」；否則使用者會在不知情下重做一次，並留下兩份不同的回顧。

### D5：採用定稿時只取代「推論草稿」這一步

找到有效定稿後，Step 2 不推論，直接以定稿作為草稿；Step 3 之後照舊。這樣使用者一定會再看過一次，
`/pr-retro-hard` 在 Step 2 與 Step 3 之間插入的審查也不受影響。

寫入時加上 `handoff-<id>` 標籤，並省略 `--auto-tokens`。使用者在 Step 3 修改了採用的定稿時，標籤仍用原留言的 id，
因為查重要回答的是「這則留言處理過了沒」。寫入內容照現有規則翻成英文，所以記錄與定稿是語意對應，不是逐字相同。

查重由 `retro_handoff.py stored` 負責：以 `mycelium retro search --pr-number <n> --project <p> --limit 1000 --json` 的 `tags` 比對完整標籤（預設只回 10 筆，會漏掉較舊的記錄），
在 Step 0 與 Step 4 寫入前各做一次。放在腳本而不是交給 agent 目視比對，才能用真的 mycelium 與暫存資料庫測試。
已存在時不再執行 `retro write`，顯示既有 id，並詢問是否要用該 id 補做教訓登記（處理上次存了 retro 但教訓沒寫完的情況）。
查詢失敗時停止，不當成「沒存過」。

- **否決：在 mycelium 加唯一限制**。同一個 PR 允許多筆 retro 是既有設計，限制要另改 schema。
- 殘餘風險：兩個本機 session 同時存同一份定稿，可能都通過檢查而寫入兩筆。發生機率低，且可由使用者看出並處理，不為此加鎖。

### D6：`/pr-retro-hard` 在 cloud 模式直接停止

`/pr-retro-hard` 沿用同一個引擎。若不處理，它在 cloud 會少掉 codex 與 agy 的審查，卻照樣貼出定稿，使用者看不出差別。
因此 `RETRO_MODE=cloud` 時停止，提示改用 `/pr-retro`，或回到電腦執行。

## 介面

| 指令 | 輸出 | Exit code |
|---|---|---|
| `retro_handoff.py render --input F` | 留言全文；stderr 顯示 id 與可見度 | 0 成功；1 內容過長，或查不到 payload 的 PR；2 格式錯誤 |
| `retro_handoff.py post --input F [--confirm-public ID]` | 留言網址 | 0 已貼或沿用；1 失敗；2 格式錯誤；3 需要公開同意；4 結果不明 |
| `retro_handoff.py find --pr N --repo R` | `status=found` 加定稿 JSON，或 `status=none` | 0 查詢完成；1 查詢失敗 |
| `retro_handoff.py stored --pr N --project P --id ID` | `status=stored retro_id=<id>` 或 `status=none` | 0 查詢完成；1 查詢失敗 |

所有診斷都寫到 stderr。沒有定稿是正常情況，所以 `find` 以 0 結束並用 `status` 區分，不和查詢失敗混在一起。

補充約定：

- `render` 查不到可見度時不算失敗，顯示為 `visibility=unknown`，後續當成公開處理。
- `find` 有較舊的有效定稿時，在 stderr 印出 `older=<數量>`；每則被拒絕的候選印一行留言網址與原因。
- `PROJECT_CONFIRMATION_REQUIRED` 維持 `true`／`false`。
- SKILL.md 新增的兩段標題固定為「採用雲端定稿」與「貼出定稿（cloud 模式）」，測試以完整標題取段落，找不到就失敗。

## Risks / Trade-offs

- **cloud 能否留言還沒測過（W1、W2）**：先做實測，不通過就不實作。第一步送出空內容的請求，預期 GitHub 回 422，可以在不留下留言的情況下分辨是否被 proxy 擋下；第二步確認 cloud 能不能用 `gh api user` 查到登入者，貼文查重需要它；第三步在使用者同意的 PR 上貼一則真的定稿並核對作者。
- **公開留言無法真正收回**：刪除後仍可能已被通知信或快取保存，所以同意訊息要寫明這點。
- **使用者可能忘記回電腦存檔**：貼文後的訊息附上要執行的完整指令。

## 衝突偵測

- [x] `openspec/specs/` 沒有同名 capability
- [x] 進行中的 `integrate-retro-hindsight`、`add-retro-evidence-gate` 剩餘任務都不改草稿來源
- [x] 不改 mycelium schema
- [x] `retro-draft-mob-review` 規定草稿在 Step 2 與 Step 3 之間受審，D5 保留這個插入點
