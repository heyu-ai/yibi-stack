# Problem Frame：read-retro-pr-context-over-rest

## Frame 型別

主導：Transformation（PR 的 REST 資料轉成 retro 需要的 context）

組合：Commanded Behaviour（使用者下 `/pr-retro` 命令）

## R — 需求（世界狀態）

- R1：不論在本機或 cloud session，回顧所依據的 PR 資料都完整且正確。
- R2：在本機做回顧的使用者，得到的結果與現在相同。
- R3：回顧不會建立在錯的 PR、錯的專案或殘缺的資料上。

## S — 規格（機器在介面的可觀察行為）

- S1：讀取 PR 與 repo 身分時，只送出 REST 請求，本機與 cloud 走同一條路徑。
- S2：REST 的 `closed` 依 `merged` 分成 `MERGED` 與 `CLOSED`；清單一律讀完所有分頁。
- S3：分支對應不到唯一的 PR、PR 網址不符、或任一 PR 資料讀取失敗時停止，不輸出部分結果。
- S4：PR 所屬 repo 由 PR 網址決定；目前目錄的 repo 不同或未知時要求使用者確認專案。

## W — 領域假設

| # | 假設內容 | 若不成立的影響 |
|---|----------|----------------|
| W1 | cloud proxy 對附掛的 repo 放行本 change 用到的所有 REST 端點。**2026-12-28 在雲端實測成立**（commit `bdf56e3`）：`context`（PR 740、351，後者檔案清單分兩頁，輸出 SHA-256 與本機相同）、`identity`、`cwd-repo`、`detect`、`bootstrap.sh` 全部成功、沒有 403；cloud 的 origin 是 `https://github.com/heyu-ai/yibi-stack`。超過一頁的 commit 清單只在 fake `gh` 測過。 | R1 在雲端不成立。個別端點不通時要換端點或調整欄位。 |
| W2 | REST 與 GraphQL 對同一個 PR 回報相同的事實，只有欄位名稱與狀態值不同。 | R2 不成立。以 MV-001 對真實 PR 比對。 |
| W3 | 以舊名稱查改名或轉移過的 `repos/<repo>`，會得到新的 `full_name`（2026-12-28 本機實測 `howie/yibi-stack`）。 | 舊 remote 網址查不到 PR，會停止並要求 `--pr <n>`，不會猜錯。 |

## 正確性論證（S ∧ W ⟹ R）

- R1：W1 讓 S1 在兩種環境都取得資料；S2 保證狀態正確、清單沒有遺漏。
- R2：W2 保證來源換成 REST 後事實相同；S1 只有一條路徑，不會有本機與雲端各自漂移的問題。
- R3：S3 在無法確定或資料不完整時停止；S4 讓專案歸屬以 PR 為準，有疑問就問使用者。W3 不成立時走 S3 的停止路徑。

## Frame Concern 檢查表

- [x] 通用：R 只描述世界狀態
- [x] 通用：S 只描述介面上的可觀察行為
- [x] 通用：W 每條都標明不成立的影響
- [x] 通用：每條 R 都能由 S 與 W 推出
- [x] Transformation：完整性——open、closed、merged 三種狀態都有對應輸出
- [x] Transformation：無多餘——輸出欄位與現有流程使用的欄位相同
- [x] Commanded：無法安全執行的命令（找不到、無法判斷、讀取失敗）都會停止並說明原因
- [x] Commanded：誤操作——指定 `--repo` 卻沒有 `--pr` 時拒絕
