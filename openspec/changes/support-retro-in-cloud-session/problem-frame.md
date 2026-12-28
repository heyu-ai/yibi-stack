# Problem Frame：support-retro-in-cloud-session

## Frame 型別

主導：Commanded Behaviour（使用者下 `/pr-retro` 命令，雲端與本機各做自己能做的部分）

組合：

- Transformation：PR 的 REST 資料轉成 retro 需要的 context；定稿轉成 PR 留言，再轉回同一份定稿。
- Simple Workpieces：PR 留言是工件，要維持「內容等於使用者確認過的定稿」。

## R — 需求（世界狀態）

- R1：使用者在 cloud session 確認過的回顧，回到自己的電腦後可以完整取回，不需要重想一次。
- R2：同一份定稿在本機的 mycelium 最多只有一筆 retro 記錄。
- R3：沒有經過使用者同意的回顧內容，不會出現在 PR 上；公開 repo 的內容只有在使用者知道它會公開之後才出現。
- R4：mycelium 裡的回顧都是使用者本人確認過的，不會混入別人寫的內容。
- R5：在本機直接做回顧的使用者，得到的結果與現在相同。

## S — 規格（機器在介面的可觀察行為）

- S1：讀取 PR 與 repo 身分時，只送出 REST 請求，不送 GraphQL 請求；本機與 cloud 走同一條路徑。
- S2：在 cloud session 不寫 mycelium、不寫 Hindsight，也不宣稱「沒有前例」。
- S3：取得同意後才建立一則 PR 留言；留言帶有可機器解析的定稿與由內容算出的 handoff id。
- S4：repo 不是 `private`（含查不到可見度）時，先顯示留言全文並說明會公開，取得針對貼文的明確同意才送出。
- S5：本機執行時尋找目前登入者自己貼的定稿，驗證 id 與 PR 身分相符，顯示內容並經使用者確認後才寫入。
- S6：寫入的 retro 記錄帶 `handoff-<id>` 標籤；已有同標籤的記錄時不再執行 `retro write`。
- S7：找不到有效定稿時，本機照現有流程推論草稿。

## W — 領域假設

| # | 假設內容 | 若不成立的影響 |
|---|----------|----------------|
| W1 | cloud session 的 `gh api` 可以對附掛的 repo 建立 PR 留言。官方文件寫內建 GitHub 工具可以留言，`gh api` 的寫入尚未實測。 | R1 不成立。PR 2 的第一個任務先驗證；失敗就停下來與使用者討論，不進入實作。 |
| W2 | 從 cloud 建立的留言，作者是使用者本人的 GitHub 帳號。官方文件寫 proxy 會換成使用者的真實憑證，尚未實測。 | S5 找不到定稿。若作者是 App 或 bot，要重新設計身分驗證，不能改成「任何人的留言都收」。cloud 若查不到登入者（`gh api user`），S3 的貼文查重也要改做法。 |
| W3 | `CLAUDE_CODE_REMOTE` 在 cloud session 是 `true`，在本機不會是 `true`（官方文件明載；2026-12-26 在 cloud session 實測為 `true`）。 | 本機會被誤判成 cloud 而不存檔，或 cloud 會寫進即將消失的資料庫。 |
| W4 | cloud 主機的 `~/.agents/` 不會帶回本機，也不會帶到下一個 session（README 已載明，PR #733）。 | 若會保留，就不需要交接，本 change 的第二部分可以取消。 |
| W5 | cloud proxy 對附掛的 repo 放行 REST，對 GraphQL 回 403（2026-12-27 實測 PR #733）。 | R1 的讀取部分不成立。 |
| W6 | 使用者在本機的 `gh` 登入帳號，與 cloud session 連結的 GitHub 帳號相同。 | S5 找不到定稿，本機會告知並改走現有流程；不會誤收別人的內容。 |
| W7 | GitHub 會原樣保存留言的 Markdown 原始文字，讀回時最多只有換行格式不同。 | id 驗證失敗，定稿不能自動採用。 |

## 正確性論證（S ∧ W ⟹ R）

- R1：W5 讓 S1 在 cloud 取得 PR 資料；使用者確認後，W1 讓 S3 的留言建立成功；W7 保證內容可還原；W2 與 W6 讓 S5 在本機認得這則留言。因此定稿可以完整取回。
- R2：S6 以內容算出的 id 查重。同一份內容的 id 相同，第二次執行會看到既有標籤而不再寫入。內容不同就是另一份定稿，不在 R2 的範圍。
- R3：S3 與 S4 都以同意為前提，沒有回覆就不送出。查不到可見度時當成公開處理，所以不會在不知情下公開。
- R4：S5 只接受目前登入者的留言，且寫入前仍要使用者確認。W2 不成立時，結果是找不到定稿，不是誤收。
- R5：W3 保證本機不會進入 cloud 分支；S7 保證沒有定稿時流程不變；S1 改的是資料來源，欄位語意不變（由對照測試把關）。

## Frame Concern 檢查表

- [x] 通用：R 只描述世界狀態
- [x] 通用：S 只描述介面上的可觀察行為
- [x] 通用：W 每條都標明不成立的影響
- [x] 通用：每條 R 都能由 S 與 W 推出
- [x] Commanded：列出不該執行的命令並說明如何拒絕——未同意的貼文、別人的留言、被改過的定稿、重複寫入
- [x] Commanded：誤操作與競態——同一份內容重複貼文會沿用既有留言；貼文結果不明時先查再決定
- [x] Workpieces：不變式——留言內容的 id 必須等於定稿內容算出的 id
- [x] Workpieces：非法編輯——貼文後被編輯的留言 id 不符，不自動採用
- [x] Transformation：完整性——PR 的 open／closed／merged 三種狀態都有對應輸出
- [x] Transformation：無多餘——留言不含使用者沒確認過的內容

## DBC 對應（文件化）

| 合約 | 來源 | 對應驗證／測試 |
|------|------|----------------|
| require | S4 同意 | `retro_handoff.py post` 沒有收到確認旗標就拒絕 |
| require | S5 身分 | `retro_handoff.py find` 比對作者、PR URL 與 id |
| ensure | S3 | 貼文後讀回，id 相同才算成功 |
| invariant | S6 | 同一個 `handoff-<id>` 標籤最多一筆 retro |
