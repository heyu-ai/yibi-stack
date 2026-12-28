## Context

`/pr-retro` 的流程引擎是 `plugins/growth/skills/pr-retrospective/SKILL.md`，`/pr-retro-hard` 也照它執行。
目前走 GraphQL 的地方有四處：`bootstrap.sh:90`（`gh repo view`）、`bootstrap.sh:97` 與 `detect-pr.sh:19`（`gh pr view`）、
SKILL.md Step 1 的四個 `gh pr` 指令。以 `GH_DEBUG=api` 實測，`gh repo view` 與 `gh pr view` 都送到 `/graphql`，
`gh api repos/...` 只送 REST（2026-12-28，本機）。

Step 5 提到的 `gh issue list` 與 `gh issue comment` 是給使用者手動執行的提示，agent 不執行，本 change 不改。

## Goals / Non-Goals

**Goals**：讀取 PR 時不送 GraphQL，本機得到的資料與現在相同。

**Non-Goals**：見 proposal.md。

## Decisions

### D1：本機與 cloud 共用同一條 REST 讀取路徑

新增 `pr_context.py`，以 `gh api` 取得所有 PR 資料，`bootstrap.sh`、`detect-pr.sh` 與 SKILL.md Step 1 都改用它。

- **否決：只在 cloud 用 REST，本機維持 `gh pr`**。兩條路徑的欄位語意會各自漂移，而 cloud 那條平常沒有人在跑，壞了不會被發現。
- **否決：直接在 SKILL.md 改寫成多個 `gh api` 指令**。狀態轉換、分頁與失敗處理要靠 agent 每次照做，測不到。

輸出一份 JSON，欄位名稱沿用現在的 `gh pr view --json`：`url`、`title`、`body`、`state`、`mergedAt`、`labels`、
`additions`、`deletions`、`commits`（標題清單）、`files`（路徑清單）、`reviewer_comments`。

| REST | 輸出的 `state` |
|---|---|
| `state=open` | `OPEN` |
| `state=closed` 且 `merged=true` | `MERGED` |
| `state=closed` 且 `merged=false` | `CLOSED` |

清單類資料一律分頁讀完。`reviewer_comments` 沿用現有的篩選（作者名稱含 `codex` 或 `claude`）。
任何一個 PR 資料的請求失敗就整體失敗，不輸出部分 JSON。查詢「目前目錄的 repo」失敗不在此限，處理方式見 D2。

PR 網址沿用現有檢查：必須是 `https://github.com/<owner>/<name>/pull/<n>`，且 `<n>` 等於要求的編號，否則停止。

### D2：目前目錄的 repo 由 git remote 解析，再以 REST 取得正式名稱

`gh repo view` 改成：有 `upstream` remote 就用它，否則用 `origin`；解析 SSH 與 HTTPS 兩種網址，
再用 `gh api repos/<owner>/<name>` 取得 `full_name`。改名過的 repo 會得到新名稱（實測 `howie/yibi-stack` 回傳 `heyu-ai/yibi-stack`）。
解析或查詢失敗時維持現有行為：`cwd repo=unknown`，要求使用者確認專案。`upstream` 優先的順序與
`pr-cycle-deep` 的 `setup-review-dir.sh` 相同。

### D3：依分支找 PR 時，無法判斷就停止

以 `GET repos/<repo>/pulls?state=all&head=<owner>:<branch>` 查詢：

| 結果 | 處理 |
|---|---|
| 恰好一個 open | 採用 |
| 沒有 open，恰好一個已關閉或合併 | 採用 |
| 其他（零個、多個 open、沒有 open 但有多個） | 停止，要求 `--pr <n>` |

**與現在的差異**：從 fork 開的 PR，`head` 的 owner 不是目標 repo。`owner` 是 `origin` 經 D2 同樣方式取得的正式擁有者（repo 轉移過擁有者時，網址裡的舊名稱查不到 PR），`repo` 取自 D2，
所以標準的 fork 設定（`origin` 是 fork、`upstream` 是目標）仍找得到；其他設定會停止並要求編號，不會猜錯。

## 介面

| 指令 | 輸出 | Exit code |
|---|---|---|
| `pr_context.py detect [--repo R]` | `PR_NUMBER=<n>` | 0 成功；1 找不到、無法判斷或查詢失敗（stderr 分別說明） |
| `pr_context.py cwd-repo` | `<owner>/<name>` | 0 成功；1 失敗 |
| `pr_context.py identity --pr N [--repo R]` | PR 的正式網址 | 0 成功；1 查詢失敗，或網址格式、編號不符 |
| `pr_context.py context --pr N --repo R` | D1 的 JSON | 0 成功；1 任一請求失敗，stdout 為空 |

所有診斷都寫到 stderr。

### 介面的補充約定

- `labels` 是名稱字串的清單；`commits` 是每個 commit 訊息的第一行；`files` 是路徑字串；`reviewer_comments` 是留言內文字串。
- `detect` 與 `identity` 沒給 `--repo` 時，先看環境變數 `GH_REPO`，再用 D2 的 remote 解析。`gh api` 的明確路徑不讀 `GH_REPO`，要由腳本自己處理。
- 查詢參數直接編進路徑，不用 `-f`／`-F`（`gh api` 帶參數時預設改成 POST）。
- GitHub 的 commit 清單最多 250 筆、檔案清單最多 3000 筆。超過時讀不完整，`context` 直接失敗。出處：<https://docs.github.com/en/rest/pulls/pulls>（「Lists a maximum of 250 commits for a pull request」「Responses include a maximum of 3000 files」，2026-12-28 查）。

## Risks / Trade-offs

- **會改到每次 retro 都用到的讀取**：對同一批 PR 比對新舊兩種讀法的輸出，並保留現有 bootstrap 測試的情境。
- **雲端只實測過其中一個端點**：見 problem-frame.md 的 W1。合併前在真的 cloud session 把四個子指令都跑過一次。

## 衝突偵測

- [x] `openspec/specs/` 沒有同名 capability
- [x] 進行中的 `integrate-retro-hindsight`、`add-retro-evidence-gate` 剩餘任務都不改讀取方式
