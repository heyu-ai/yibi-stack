# Test Plan: read-retro-pr-context-over-rest

Source: `specs/retro-pr-context-read/spec.md`（共 24 個 scenario）
Effort: high

trace: enforced

## Test Seams

> 已確認（使用者 2026-12-28 同意：只有 GitHub 用假的，其他用真的）

| Seam | Public interface | Why here |
|------|------------------|----------|
| `pr-context-cli` | `plugins/growth/skills/pr-retrospective/scripts/pr_context.py` 的子指令 `detect`、`cwd-repo`、`identity`、`context`（本次新增），以 subprocess 執行，PATH 上放 fake `gh`，搭配真實的暫存 git repo | GitHub 是外部邊界。fake `gh` 必須拒絕任何不是 `gh api` 加 REST 路徑的呼叫、檢查參數，並支援分頁 |
| `bootstrap-cli` | 既有的 `plugins/growth/skills/pr-retrospective/scripts/bootstrap.sh` 與 `detect-pr.sh`，以 `/bin/bash` 執行（macOS 為 bash 3.2） | SKILL.md 依賴的既有契約：stdout 上的 KEY=VALUE 行 |
| `retro-runbook` | `plugins/growth/skills/pr-retrospective/SKILL.md`：公布的 bash 指令，以及告訴 agent 該做什麼的段落文字 | agent 依這份檔案行動。測試只能證明規則有寫、公布的指令能執行，不能證明 agent 會遵守 |

### 測試環境約定

- **fake `gh`**：把每次呼叫的 argv 依序寫進記錄檔。只接受 `gh api` 加 REST 路徑；`gh pr`、`gh repo view`、`gh api graphql`、未登記的路徑、不認得的參數一律以非 0 結束，並在記錄檔標記違規。每個 TC 結束時都要斷言違規數為 0（RETCTX-EG-001 除外）。
- **共用測試資料**：PR 為 `https://github.com/acme/widget/pull/42`，目前登入者為 `octo-user`，另一位作者為 `someone-else`，分支為 `feat/x`。
- **隔離**：每個 TC 使用自己的 `HOME` 與 git repo。

### 字面值

下列字面值以 design.md「介面」的補充約定為準；stderr 原因的確切字串由實作決定：

- stderr 原因的確切字串（各 TC 只寫必須指出的原因類別）。
- SKILL.md 各段落的標題；找不到標題時，`[doc]` TC 必須失敗，不可略過。
- `PROJECT_CONFIRMATION_REQUIRED` 的「需要／不需要」值，沿用既有契約。

### `[doc]` TC 的限制

Test Purpose 標 `[doc]` 的 TC 只檢查 SKILL.md 的指定段落有寫某條規則，**不是 agent 行為的證明**。若 scenario 的重要部分只有 `[doc]` 證據，Coverage Analysis 標為 △ partial。

## Coverage Analysis

| Scenario slug | Covered | Technique | TC-ID(s) | Notes |
|--------------|---------|-----------|---------|-------|
| `context-read-rest-only` | ✓ | EP, RB | RETCTX-SMK-001, RETCTX-ST-001, RETCTX-EG-001, RETCTX-VL-003, MV-001 | MV-001 以真實 PR 比對新舊輸出 |
| `context-read-all-pages` | ✓ | BVA | RETCTX-ST-002 | 100、101、250 筆 |
| `reviewer-comments-filtered` | ✓ | DT | RETCTX-DT-001, RETCTX-DT-006 | 大小寫不同的作者名稱在 spec 未定義，未測 |
| `state-merged` | ✓ | DT | RETCTX-CV-001 | |
| `state-closed-unmerged` | ✓ | DT | RETCTX-CV-001 | |
| `state-open` | ✓ | DT | RETCTX-CV-001 | |
| `detect-single-candidate` | ✓ | DT | RETCTX-SMK-002, RETCTX-DT-002, RETCTX-CV-005 | |
| `detect-undecidable-stops` | ✓ | DT, BVA | RETCTX-DT-003, RETCTX-EG-007 | |
| `detect-fork-layout` | ✓ | EP | RETCTX-ST-003 | |
| `detect-renamed-owner` | ✓ | EP | RETCTX-ST-005 | |
| `cwd-repo-renamed` | ✓ | EP | RETCTX-ST-004, RETCTX-CV-002 | CV-002 補上 remote 網址格式與 upstream 優先 |
| `cwd-repo-unknown-or-different` | ✓ | DT | RETCTX-DT-004, RETCTX-DT-005, RETCTX-EG-004 | DT-005 鎖住既有 GH_REPO 行為 |
| `pr-url-invalid-stops` | ✓ | EP | RETCTX-VL-001, RETCTX-VL-002, RETCTX-EG-005 | VL-001 為既有的參數檢查 |
| `context-request-fails` | ✓ | RB | RETCTX-EG-002, RETCTX-VL-003 | 逐一讓每個請求失敗 |
| `detect-request-fails` | ✓ | RB | RETCTX-EG-003, RETCTX-EG-005, RETCTX-VL-003, RETCTX-EG-010 | 「不產生草稿」由結束碼與 `[doc]` 共同支持 |
| `context-commit-details` | ✓ | EP, BVA | RETCTX-CV-003 | |
| `context-output-segmentable` | △ partial | RB | RETCTX-CV-004, RETCTX-VL-005 | 「分段讀完」只有 `[doc]` 證據 |
| `detect-tracking-mismatch-stops` | ✓ | DT | RETCTX-DT-007 | |
| `detect-tracking-default-branch` | ✓ | DT | RETCTX-DT-008, RETCTX-DT-013 | |
| `detect-default-branch-history` | ✓ | DT | RETCTX-DT-009, RETCTX-EG-008 | |
| `cwd-repo-gh-default` | ✓ | DT | RETCTX-DT-010, RETCTX-DT-012, RETCTX-EG-009 | |
| `cwd-repo-gh-default-conflict` | ✓ | DT | RETCTX-DT-011 | |
| `remote-unrecognised-hint` | ✓ | EP | RETCTX-EG-006 | |
| `repo-name-invalid` | ✓ | EP | RETCTX-VL-004 | |

## TC Table

| TC-ID | Kind | Seam | Test Purpose | Technique | Risk | Precondition | Steps | Test Data | Expected Result |
|-------|------|------|-------------|-----------|------|-------------|-------|-----------|----------------|
| RETCTX-SMK-001 | auto | `pr-context-cli` | 出貨版 `context` 能執行 | EP | H | fake `gh` 有 PR 42 | 直接執行 repo 內的 `pr_context.py context` 讀 PR 42 | 1 個 commit、1 個檔案、0 則留言 | exit 0；stdout 可解析為 JSON，`title` 為 `Fix paging` |
| RETCTX-SMK-002 | auto | `bootstrap-cli` | 出貨版 `detect-pr.sh` 能在 `/bin/bash` 執行 | EP | H | 暫存 repo 位於 `feat/x`，origin 為 acme/widget | 以 `/bin/bash detect-pr.sh` 執行 | 1 個 open PR 42 | exit 0；stdout 含 `PR_NUMBER=42` |
| RETCTX-ST-001 | auto | `pr-context-cli` | 所有欄位都由 REST 取得 | EP, RB | H | fake `gh` 有 PR 42 | 1. 執行 `context` 2. 逐欄比對 3. 檢查呼叫記錄 | title=`Fix paging`、body=`說明`、open、labels=`bug`、additions=12、deletions=3、commits 2 筆、files 2 筆、codex 留言 1 則 | exit 0；url、title、body、state、mergedAt、labels、additions、deletions、commits、files、reviewer_comments 都存在且等於測試資料；mergedAt 為 null；每次呼叫都是 `gh api` 加 REST 路徑，違規數為 0 |
| RETCTX-ST-002 | auto | `pr-context-cli` | 超過一頁的資料不遺漏 | BVA | H | fake `gh` 每頁最多回 100 筆 | 分別讓 commits、files、留言達到指定筆數後執行 `context` | 3 種資料各測 100、101、250 筆；留言作者皆為 `claude[bot]`；每筆內容帶序號 | exit 0；該欄位筆數等於 100、101、250，首筆與末筆序號都在，沒有重複 |
| RETCTX-ST-003 | auto | `pr-context-cli` | fork 配置下向目標 repo 查 fork 擁有者的分支 | EP | H | origin=`git@github.com:octo-user/widget.git`、upstream=`https://github.com/acme/widget.git`、分支 `feat/x` | 執行 `detect` | acme/widget 有來自 `octo-user:feat/x` 的 open PR 42；octo-user/widget 沒有 PR | exit 0；stdout 含 `PR_NUMBER=42`；查詢路徑為 `repos/acme/widget/pulls`，head 解碼後為 `octo-user:feat/x` |
| RETCTX-ST-004 | auto | `pr-context-cli` | repo 改名後使用現在的名稱 | EP | M | origin=`https://github.com/acme/old-widget.git` | 執行 `cwd-repo` | `repos/acme/old-widget` 回傳 full_name=`acme/widget` | exit 0；stdout 含 `acme/widget`，不含 `old-widget` |
| RETCTX-ST-005 | auto | `pr-context-cli` | repo 轉移擁有者後，依分支仍找得到 PR | EP | M | origin=`https://github.com/old-owner/widget.git`、分支 `feat/x` | 執行 `detect` | `repos/old-owner/widget` 回傳 full_name=`acme/widget`；只有 `head=acme:feat/x` 查得到 open PR 42，`head=old-owner:feat/x` 回空清單 | exit 0；stdout 含 `PR_NUMBER=42`；請求記錄中的 head 為 `acme:feat/x` |
| RETCTX-DT-001 | auto | `pr-context-cli` | 只保留 AI reviewer 的留言 | DT | M | PR 42 有 4 則留言 | 執行 `context`，檢查 reviewer_comments | `chatgpt-codex-connector[bot]`：R1；`claude[bot]`：R2；`octo-user`：X1；`dependabot[bot]`：X2 | exit 0；只含 R1 與 R2 兩則；stdout 不含 X1、X2 |
| RETCTX-DT-002 | auto | `pr-context-cli` | 唯一候選時選定 PR | DT | H | 位於 `feat/x` | 逐案執行 `detect` | (a) open 42 (b) open 42 加 closed 40、merged 41 (c) 無 open、closed 42 (d) 無 open、merged 42 | 四案都是 exit 0，且 stdout 恰有一行 `PR_NUMBER=42` |
| RETCTX-DT-003 | auto | `pr-context-cli` | 無法決定時停止並要求指定 PR | DT, BVA | H | 位於 `feat/x` | 逐案執行 `detect` | (a) 0 個 PR (b) open 42、43 (c) 無 open、closed 40、41 (d) open 42、43 加 closed 40 | 四案都是 exit 1；stdout 沒有 `PR_NUMBER=`；stderr 要求使用 `--pr <n>` |
| RETCTX-DT-004 | auto | `bootstrap-cli` | PR repo 取自網址；cwd 不同或未知時要求確認專案 | DT | H | PR 42 的網址屬於 acme/widget | 以 `/bin/bash bootstrap.sh` 指定 PR 42 與 repo acme/widget，逐案換 cwd | (a) cwd 為 acme/widget (b) cwd 為 acme/other (c) cwd repo 沒有 remote (d) cwd repo 查詢回 404 | 四案都含 `PR_REPO=acme/widget`；(a) 的 PROJECT_CONFIRMATION_REQUIRED 為「不需要」，(b)(c)(d) 為「需要」；(c)(d) 的 stderr 含 `cwd repo=unknown`，有 `[WARN]` 與原因、沒有 `[FAIL]` |
| RETCTX-DT-005 | auto | `bootstrap-cli` | 既有 GH_REPO 行為不變 | DT | M | 改動前先以 commit `1d7e4bc5` 的腳本錄下 KEY=VALUE 輸出，作為 golden | 逐案設定環境後執行 `bootstrap.sh`，與 golden 比對 | GH_REPO 未設；GH_REPO=`acme/widget`；GH_REPO=`acme/other` | 三案的 PR_REPO、ORIG_PROJECT、REAL_WORKDIR、BRANCH、PROJECT_CONFIRMATION_REQUIRED 與 golden 相同，沒有多出其他行 |
| RETCTX-CV-001 | auto | `pr-context-cli` | merged 不會被報成 closed | DT | H | PR 42 存在 | 逐案執行 `context`，讀 state 與 mergedAt | (a) closed、merged=true、merged_at=`2026-12-01T00:00:00Z` (b) closed、merged=false (c) open、merged=false | (a) `MERGED` 且 mergedAt 為 `2026-12-01T00:00:00Z` (b) `CLOSED` 且 null (c) `OPEN` 且 null |
| RETCTX-CV-002 | auto | `pr-context-cli` | 解析各種 remote 網址，並以 upstream 優先 | EP | M | 暫存 git repo | 逐案設定 remote 後執行 `cwd-repo` | origin 為 `https://github.com/acme/widget.git`、`https://github.com/acme/widget`、`git@github.com:acme/widget.git`、`ssh://git@github.com/acme/widget.git`；另一案 origin 為 octo-user/widget、upstream 為 acme/widget | 五案都是 exit 0 且 stdout 含 `acme/widget`；最後一案不含 `octo-user` |
| RETCTX-VL-001 | auto | `bootstrap-cli` | 只給 `--repo` 而沒有 `--pr` 時拒絕 | EP | M | 位於 acme/widget | 以 `/bin/bash bootstrap.sh --repo acme/widget` 執行 | 無 `--pr` | 非 0 結束；stdout 沒有 `PR_REPO=`；stderr 指出需要 `--pr` |
| RETCTX-VL-002 | auto | `pr-context-cli` | PR 網址無效或不符時停止 | EP | H | 要求的 PR 為 42 | 逐案讓 fake `gh` 回傳指定網址後執行 `identity` | `http://github.com/acme/widget/pull/42`、`https://example.com/acme/widget/pull/42`、`https://github.com/acme/widget/issues/42`、`https://github.com/acme/widget/pull/42/files`、`https://github.com/acme/widget/pull/43`、空字串、null；另一案請求回 404 | 八案都是 exit 1；stdout 不含任何 repo；stderr 指出網址無效、PR 編號不符或查詢失敗 |
| RETCTX-VL-003 | auto | `retro-runbook` | [doc] 公布的讀取指令不用 GraphQL，讀取失敗就停止 | RB | M | SKILL.md 存在 | 1. 取出 PR 讀取段落 2. 檢查 bash 指令 3. 檢查失敗處理文字 | PR 讀取段落 | 找得到段落；指令不含 `gh pr`、`gh repo view`、`graphql`；文字要求 detect 或 context 失敗時停止且不產生草稿 |
| RETCTX-EG-001 | auto | `pr-context-cli` | 負向對照：fake `gh` 真的會擋下 GraphQL | RB | H | 只有 fake `gh` | 直接呼叫 fake `gh` | `gh pr view 42`、`gh repo view`、`gh api graphql`、`gh api rate_limit`、未登記的 REST 路徑、帶 `-f` 參數 | 六案都非 0 結束，且各留下一筆違規記錄；否則 ST-001 的「沒有 GraphQL」沒有意義 |
| RETCTX-EG-002 | auto | `pr-context-cli` | 任一請求失敗時沒有部分輸出 | RB | H | 先成功執行一次，記下全部請求 | 1. 斷言請求記錄涵蓋 PR、commits、files、留言 2. 每次只讓其中一個請求失敗並重跑 3. 另測 commits 第 2 頁失敗 | 每個請求各一案，以 HTTP 500 失敗；另一案回傳非 JSON 內容 | 每案都是 exit 1；stdout 為 0 bytes；stderr 指出失敗的是哪一項讀取 |
| RETCTX-EG-003 | auto | `pr-context-cli` | 分支查詢失敗不會被當成沒有 PR | RB | H | 位於 `feat/x` | 逐案執行 `detect` | PR 搜尋回 HTTP 502；PR 搜尋因連線錯誤失敗；讀 `default_branch` 回 HTTP 502 | 三案都是 exit 1；stdout 沒有 `PR_NUMBER=`；stderr 指出查詢失敗，而不是「找不到 PR」 |
| RETCTX-EG-004 | auto | `pr-context-cli` | 無法得知 cwd repo 時明確失敗 | EP | M | 無 | 逐案執行 `cwd-repo` | 非 git 目錄；沒有 remote 的 repo；remote 查詢回 404 | 三案都是 exit 1；stdout 不含 repo 名稱；stderr 有原因 |
| RETCTX-EG-005 | auto | `bootstrap-cli` | shell 層不會吞掉 Python 層的失敗 | RB | H | 位於 `feat/x` | 逐案以 `/bin/bash` 執行 | (a) `bootstrap.sh` 指定 PR 42，但 PR 查詢回 404 (b) 同上，但網址為 pull/43 (c) `detect-pr.sh` 的分支查詢回 502 | 三案都非 0 結束；(a)(b) 沒有 `PR_REPO=`；(c) 沒有 `PR_NUMBER=`；stderr 保留原因 |
| RETCTX-CV-003 | auto | `pr-context-cli` | commit 保留 SHA、內文與完整標題 | EP, BVA | H | PR 42 有 1 個 commit | 執行 `context` | 300 字以上的標題、CRLF、兩行內文 | `commits` 的物件含完整 sha、完整 headline、body、authoredDate、author；沒有 `\r`；stdout 不含 email |
| RETCTX-CV-004 | auto | `pr-context-cli` | 輸出分行，可分段讀 | BVA | M | PR 42 有 50 個檔案 | 執行 `context` | 50 個路徑 | exit 0；JSON 分行縮排，沒有超長的單行 |
| RETCTX-CV-005 | auto | `pr-context-cli` | 分支名中的 `&`、`#` 經 URL 編碼 | EP | M | 位於 `feat/a&b#1` | 執行 `detect` | open PR 42 的 head 為該分支 | exit 0；`PR_NUMBER=42` |
| RETCTX-DT-006 | auto | `pr-context-cli` | null 的 PR 內文、留言者與留言內文不會造成失敗 | DT | M | PR 42 的 body 為 null | 執行 `context` | 一則 user 為 null 的留言、一則 body 為 null 的 claude 留言 | exit 0；`body` 為空字串；`reviewer_comments` 只有一個空字串 |
| RETCTX-DT-007 | auto | `pr-context-cli` | 追蹤設定指向別處時停止 | DT | H | 位於 `review-work`，它與 `feat/x` 各有 open PR | 逐案設定後執行 `detect` | merge 為 origin 的 `feat/x`；remote 為 upstream；merge 為 `refs/pull/43/head`；pushRemote 為 fork（有無 merge 各一）；remote.pushDefault 為 fork；pushDefault=origin 而 pushRemote=fork；只設 remote=fork；只設 remote=upstream；merge=main 而 remote=fork | 十案都是 exit 1；stdout 為空；要求 `--pr <n>` |
| RETCTX-DT-008 | auto | `pr-context-cli` | 追蹤設定與本機分支一致時照常查詢 | DT | H | 位於 `review-work` | 逐案設定後執行 `detect` | 追蹤同名；追蹤 origin 或 upstream 的 main；預設分支為 `develop`；pushRemote 為 origin；pushRemote=origin 蓋過 pushDefault=fork 或 remote=fork；只設 remote=origin；merge=main 且 remote=`.` | 九案都輸出 `PR_NUMBER=42` |
| RETCTX-DT-009 | auto | `pr-context-cli` | 預設分支上只採用 open 的 PR | DT | H | 位於預設分支 `develop` | 逐案執行 `detect` | 唯一的 PR 為 closed；唯一的 PR 為 open | closed 案 exit 1 且要求 `--pr <n>`；open 案輸出 `PR_NUMBER=42` |
| RETCTX-DT-010 | auto | `pr-context-cli` | 尊重 `gh-resolved` | DT | H | fork 配置 | 逐案設定後執行 `cwd-repo` | origin=base；upstream=base；upstream=`acme/other`；含點的 remote 名稱；兩筆指向同一個 repo | 各案輸出設定指定的 repo |
| RETCTX-DT-011 | auto | `pr-context-cli` | `gh-resolved` 衝突時停止 | DT | H | fork 配置 | 兩個 remote 都設 base 後執行 `cwd-repo` | 指向兩個不同 repo | exit 1；stdout 為空；stderr 提到 `--repo` |
| RETCTX-DT-012 | auto | `bootstrap-cli` | fork 上的 set-default 不會讀到 upstream 的同號 PR | DT | H | origin 設 base，upstream 與 origin 都有 PR 5 | 執行 `bootstrap.sh --pr 5` | 兩個 repo | PR_REPO 為 origin 的 repo；不需要確認 |
| RETCTX-VL-004 | auto | `pr-context-cli` | `.`、`..` 片段與多段名稱被拒絕 | EP | M | 無 | 逐案執行 `context --repo` 與 `cwd-repo` | `../widget`、`acme/..`、`./widget`、`acme/.`、`a/b/c`、`acme`；full_name 為 `acme/..` | 全部 exit 1、stdout 為空 |
| RETCTX-VL-005 | auto | `retro-runbook` | [doc] 欄位說明、不可信欄位與分段讀取規則 | RB | M | SKILL.md 存在 | 檢查 Step 1 段落 | 欄位名稱清單 | 不可信欄位含 title、body、labels、commits、files、reviewer_comments；有 commit 欄位說明與分段讀完的要求 |
| RETCTX-EG-006 | auto | `pr-context-cli` | 無法辨識的 remote 網址會提示替代做法 | EP | M | origin 不是 github.com | 執行 `cwd-repo` | gitlab、`github.com.example.invalid`、SSH 別名 | exit 1；沒有送出請求；stderr 含 `--repo owner/name`、`--pr <n>`、`GH_REPO` |
| RETCTX-EG-007 | auto | `pr-context-cli` | detached HEAD 停止 | EP | M | detached HEAD | 執行 `detect` | 有一個 open PR | exit 1；stdout 為空；要求 `--pr <n>` |
| RETCTX-DT-013 | auto | `pr-context-cli` | 含斜線的分支追蹤同名遠端分支時照常查詢 | EP | M | 分支 `feat/x` | 執行 `detect` | remote=origin、merge=refs/heads/feat/x | exit 0；`PR_NUMBER=42` |
| RETCTX-EG-008 | auto | `pr-context-cli` | fork 預設分支上不採用歷史 PR | RB | H | origin 為 fork、預設 `master`；upstream 預設 `main` | 在 `master` 執行 `detect` | 只有已合併的 PR | exit 1；要求 `--pr <n>` |
| RETCTX-EG-009 | auto | `pr-context-cli` | gh-resolved 指向查不到的 repo 時停止 | EP | M | origin 設 gh-resolved=acme/missing | 執行 `cwd-repo` | 該 repo 回 404 | exit 1；stdout 為空；stderr 說明無法解析 |
| RETCTX-EG-010 | auto | `pr-context-cli` | git config 讀取失敗不當成沒設定 | RB | H | 假 `git` 只讓 `config` 失敗 | 逐案執行 `detect`、`cwd-repo` | config 回 exit 2 | exit 1；stderr 說明讀取失敗 |

## Manual Verification

以下項目需要真實環境或真實 agent，無法自動化。

- [x] MV-001 對至少 3 個真實 PR 比較新舊讀取方式的輸出（一個 merged、一個 closed 未合併、一個 commits 或 files 超過 100 筆）：url、title、body、state、mergedAt、labels、additions、deletions、commits、files、reviewer comments 一致，差異都能說明 (scenario: context-read-rest-only)
- [x] MV-002 在真的 cloud session（附掛 yibi-stack，checkout 本 PR 的分支）執行 `context`、`identity`、`cwd-repo`、`detect` 與 `bootstrap.sh`：全部 exit 0、沒有 403，`context` 的輸出與本機對同一個 PR 的輸出相同；其中至少一個 PR 的 files 或 commits 超過 100 筆，確認分頁在雲端也能用 (scenario: context-read-rest-only)

## Traceability Matrix

| AC | Scenario slugs | TC / MV |
|----|----------------|---------|
| AC-001-1 | `context-read-rest-only`, `context-read-all-pages`, `reviewer-comments-filtered`, `context-commit-details`, `context-output-segmentable` | RETCTX-DT-006, RETCTX-CV-003, RETCTX-CV-004, RETCTX-VL-005, RETCTX-SMK-001, RETCTX-ST-001, RETCTX-ST-002, RETCTX-DT-001, RETCTX-EG-001, RETCTX-VL-003, MV-001 |
| AC-001-2 | `state-merged`, `state-closed-unmerged`, `state-open` | RETCTX-CV-001 |
| AC-001-3 | `detect-single-candidate`, `detect-undecidable-stops`, `detect-fork-layout`, `detect-renamed-owner`, `detect-tracking-mismatch-stops`, `detect-tracking-default-branch`, `detect-default-branch-history` | RETCTX-SMK-002, RETCTX-DT-002, RETCTX-DT-003, RETCTX-ST-003, RETCTX-ST-005, RETCTX-CV-005, RETCTX-DT-007, RETCTX-DT-008, RETCTX-DT-009, RETCTX-EG-007, MV-002, RETCTX-DT-013, RETCTX-EG-008 |
| AC-001-4 | `cwd-repo-renamed`, `cwd-repo-unknown-or-different`, `pr-url-invalid-stops`, `cwd-repo-gh-default`, `cwd-repo-gh-default-conflict`, `remote-unrecognised-hint`, `repo-name-invalid` | RETCTX-DT-010, RETCTX-DT-011, RETCTX-DT-012, RETCTX-EG-006, RETCTX-VL-004, RETCTX-ST-004, RETCTX-CV-002, RETCTX-DT-004, RETCTX-DT-005, RETCTX-VL-001, RETCTX-VL-002, RETCTX-EG-004, RETCTX-EG-005, RETCTX-EG-009 |
| AC-001-5 | `context-request-fails`, `detect-request-fails` | RETCTX-EG-002, RETCTX-EG-003, RETCTX-EG-005, RETCTX-VL-003, RETCTX-EG-010 |
