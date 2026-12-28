# Test Plan: add-retro-cloud-handoff

Source: `specs/retro-cloud-handoff/spec.md`（共 29 個 scenario）
Effort: high

trace: enforced

## Test Seams

> 待人確認（尚未確認前不得依此寫測試）

| Seam | Public interface | Why here |
|------|------------------|----------|
| `handoff-cli` | `plugins/growth/skills/pr-retrospective/scripts/retro_handoff.py` 的子指令 `render`、`post`、`find`、`stored`（本次新增），以 subprocess 執行，使用同一個 fake `gh`；`stored` 對真實的 `mycelium` CLI 與暫存資料庫（`MYCELIUM_DB_OVERRIDE`）執行 | 使用者看得到的結果是 exit code、stdout、stderr 與實際送出的請求。除了讓查詢失敗的那一個 TC，不使用假的 mycelium |
| `bootstrap-cli` | 既有的 `plugins/growth/skills/pr-retrospective/scripts/bootstrap.sh` 與 `detect-pr.sh`，以 `/bin/bash` 執行（macOS 為 bash 3.2） | SKILL.md 依賴的既有契約：stdout 上的 KEY=VALUE 行 |
| `retro-runbook` | `plugins/growth/skills/pr-retrospective/SKILL.md`：公布的 bash 指令，以及告訴 agent 該做什麼的段落文字 | agent 依這份檔案行動。測試只能證明規則有寫、公布的指令能執行，不能證明 agent 會遵守 |

### 測試環境約定

- **fake `gh`**：把每次呼叫的 argv 依序寫進記錄檔。只接受 `gh api` 加 REST 路徑；`gh pr`、`gh repo view`、`gh api graphql`、未登記的路徑、不認得的參數一律以非 0 結束，並在記錄檔標記違規。每個 TC 結束時都要斷言違規數為 0（fake `gh` 沿用前置 change 的測試，已證明會擋下 GraphQL）。
- **「POST 次數」**：指記錄檔中建立留言的請求數。
- **共用測試資料**：PR 為 `https://github.com/acme/widget/pull/42`，目前登入者為 `octo-user`，另一位作者為 `someone-else`，分支為 `feat/x`。
- **草稿 D1**：q1=`分頁漏抓第 101 筆`、q2=`先寫失敗測試`、q3=`改用 REST`、q4=`[{"lesson":"查上限","evidence":"PR 42"}]`、q5=`["補分頁測試"]`。
- **id 的預期值**：不可用被測程式算出。手寫 canonical JSON 檔，以 `shasum -a 256` 算一次，把結果以 literal 寫進測試。
- **隔離**：每個 TC 使用自己的 `HOME`、git repo 與 `MYCELIUM_DB_OVERRIDE`，不得碰到真實資料庫。

### 字面值

下列字面值以 design.md「介面」的補充約定為準；stderr 原因的確切字串由實作決定：

- stderr 原因的確切字串（各 TC 只寫必須指出的原因類別）。
- SKILL.md 各段落的標題；找不到標題時，`[doc]` TC 必須失敗，不可略過。
- `PROJECT_CONFIRMATION_REQUIRED` 的「需要／不需要」值，沿用既有契約。
- `render` 結束碼 1 的「lookup failed」指哪一個查詢；RETHND-EG-002 假設是 PR 網址查詢。
- `find` 告知「還有較舊草稿」的輸出欄位名。

### `[doc]` TC 的限制

Test Purpose 標 `[doc]` 的 TC 只檢查 SKILL.md 的指定段落有寫某條規則，**不是 agent 行為的證明**。若 scenario 的重要部分只有 `[doc]` 證據，Coverage Analysis 標為 △ partial。

## Coverage Analysis

| Scenario slug | Covered | Technique | TC-ID(s) | Notes |
|--------------|---------|-----------|---------|-------|
| `exact-true-selects-cloud` | ✓ | EP | RETHND-DT-001, RETHND-ST-001 | |
| `other-values-select-local` | ✓ | EP | RETHND-SMK-001, RETHND-DT-001 | |
| `cloud-reports-not-stored` | △ partial | EP | RETHND-VL-006, MV-001 | 只有 `[doc]` 證據；agent 實際說法由 MV-001 確認 |
| `hard-variant-stops-in-cloud` | △ partial | EP | RETHND-VL-008 | 只有 `[doc]` 證據 |
| `comment-carries-readable-and-data` | ✓ | EP | RETHND-SMK-002, RETHND-CV-001, RETHND-VL-001 | |
| `code-fence-inside-answer` | ✓ | BVA, EP | RETHND-CV-002, RETHND-CV-003 | |
| `overlong-comment-refused` | △ partial | BVA | RETHND-EG-001, RETHND-VL-003 | 拒絕與不截斷已自動驗證；「顯示內容」只有 `[doc]` 證據 |
| `public-post-without-consent-refused` | △ partial | DT | RETHND-DT-002, RETHND-VL-002, MV-003 | 不發布已自動驗證；警告、詢問與拒絕後停止靠 `[doc]` 與 MV-003 |
| `stale-consent-not-reused` | ✓ | DT | RETHND-DT-003 | |
| `private-repo-single-confirmation` | △ partial | DT | RETHND-DT-002, RETHND-VL-002, MV-002 | 不需同意旗標已自動驗證；只問一次由 MV-002 確認 |
| `same-id-reuses-comment` | ✓ | ST | RETHND-ST-002 | |
| `unclear-outcome-looked-up-first` | ✓ | ST | RETHND-ST-003 | |
| `post-failure-shows-content` | △ partial | RB | RETHND-EG-004, RETHND-VL-003 | 失敗回報已自動驗證；「顯示完整內容」只有 `[doc]` 證據 |
| `unknown-outcome-shows-content` | △ partial | ST, RB | RETHND-EG-003, RETHND-VL-003 | 不重送已自動驗證；「顯示完整內容」只有 `[doc]` 證據 |
| `read-back-required-for-success` | ✓ | RB | RETHND-EG-005 | |
| `valid-draft-replaces-inference` | △ partial | ST | RETHND-SMK-002, RETHND-CV-002, RETHND-VL-004, MV-002 | 取回草稿已自動驗證；先確認再存由 MV-002 確認 |
| `newest-valid-draft-wins` | ✓ | EP | RETHND-ST-004 | |
| `other-author-draft-rejected` | ✓ | DT | RETHND-DT-004, RETHND-VL-004 | |
| `edited-draft-rejected` | ✓ | DT | RETHND-DT-004, RETHND-VL-004 | id 只涵蓋 payload；只改可讀文字不會被偵測，spec 未定義此情況，未測 |
| `wrong-pr-or-version-rejected` | ✓ | DT | RETHND-DT-004, RETHND-VL-004 | |
| `stored-draft-not-written-again` | △ partial | DT | RETHND-DT-005, RETHND-VL-005, MV-002 | 偵測已自動驗證；agent 不再寫入由 MV-002 確認 |
| `duplicate-lookup-failure-stops` | ✓ | RB | RETHND-EG-007, RETHND-VL-005 | |
| `resume-lessons-with-existing-id` | △ partial | EP | RETHND-DT-005, RETHND-VL-005, MV-002 | 取得既有 id 已自動驗證；詢問是否補登記由 MV-002 確認 |
| `no-handoff-normal-flow` | △ partial | EP | RETHND-SMK-003, RETHND-ST-005, RETHND-VL-007, MV-004 | `status=none` 已自動驗證；沒有多餘提問由 MV-004 確認 |
| `only-rejected-drafts-normal-flow` | ✓ | DT | RETHND-DT-004, RETHND-VL-007 | |
| `handoff-lookup-failure-stops` | ✓ | RB | RETHND-EG-006, RETHND-VL-004 | |
| `adopted-draft-omits-auto-tokens` | ✓ | EP | RETHND-ST-006, MV-002 | 實際執行 SKILL.md 公布的指令 |
| `edited-adoption-keeps-tag` | ✓ | EP | RETHND-ST-006 | 標籤取自留言 id，與內容是否修改無關 |
| `normal-flow-keeps-auto-tokens` | △ partial | EP | RETHND-VL-007, MV-004 | 只有 `[doc]` 證據；實際寫入由 MV-004 確認 |

## TC Table

| TC-ID | Kind | Seam | Test Purpose | Technique | Risk | Precondition | Steps | Test Data | Expected Result |
|-------|------|------|-------------|-----------|------|-------------|-------|-----------|----------------|
| RETHND-SMK-001 | auto | `bootstrap-cli` | 出貨版 `bootstrap.sh` 能在本機模式執行 | EP | H | CLAUDE_CODE_REMOTE 未設；位於 acme/widget | 以 `/bin/bash bootstrap.sh` 指定 PR 42 | PR 42 | exit 0；含 `RETRO_MODE=local`、`PR_REPO=acme/widget`，以及 ORIG_PROJECT、REAL_WORKDIR、BRANCH、PROJECT_CONFIRMATION_REQUIRED |
| RETHND-SMK-002 | auto | `handoff-cli` | 出貨版 render、post、find 能串起來 | EP | H | repo 為 private；PR 42 沒有留言 | 依序執行 `render`、`post`、`find` | D1 | 三步都是 exit 0；POST 次數為 1；`find` 輸出 `status=found` 且 q1 為 `分頁漏抓第 101 筆` |
| RETHND-SMK-003 | auto | `handoff-cli` | 出貨版 `stored` 能使用真實 mycelium | EP | H | 空的暫存資料庫 | 執行 `stored` 查 D1 的 id | D1 的 id | exit 0；stdout 為 `status=none` |
| RETHND-DT-001 | auto | `bootstrap-cli` | 只有完全等於 `true` 才是雲端模式 | EP | H | PATH 上沒有 mycelium（`true` 案） | 逐案設定 CLAUDE_CODE_REMOTE 後執行 `bootstrap.sh` 指定 PR 42 | `true`；未設、空字串、`TRUE`、`True`、`1`、`false`、前面多一個空白的 `true` | `true` 案 exit 0 且恰有一行 `RETRO_MODE=cloud`；其餘七案恰有一行 `RETRO_MODE=local` |
| RETHND-DT-002 | auto | `handoff-cli` | 依可見性決定是否需要公開同意 | DT | H | PR 42 沒有留言 | 逐案設定可見性，執行 `post` | private 且無旗標；public、internal、查詢失敗、回應缺少 visibility 欄位，各測無旗標與 `--confirm-public <目前 id>` | private：exit 0、POST 1 次。其他四種無旗標：exit 3、POST 0 次、stdout 沒有留言網址、stderr 指出可見性與需要同意。其他四種帶正確 id：exit 0、POST 1 次 |
| RETHND-DT-003 | auto | `handoff-cli` | 舊同意不能用在改過的草稿 | DT | H | PR 42 沒有留言 | 1. render D1 取得 id-A 2. 把 q1 改為 `改過的內容` 3. 以 `--confirm-public` 帶舊值執行 `post` | 旗標值為 id-A，或新 id 的前 63 字元；可見性為 public、internal、查詢失敗 | 六案都是 exit 3、POST 0 次；stdout 沒有留言網址；stderr 指出同意的 id 與目前草稿不符 |
| RETHND-DT-004 | auto | `handoff-cli` | 不合格的草稿被拒絕，且不印出內容 | DT | H | PR 42 只有一則待測 handoff 留言，q1 含 `CANARY-DO-NOT-PRINT` | 逐案執行 `find` | (a) 作者 `someone-else` (b) payload 的 q1 被改、id 未改 (c) pr_url 為 pull/43、id 自洽 (d) pr_url 為 acme/other、id 自洽 (e) schema_version 2、id 自洽 (f) JSON 少一個右大括號 (g) 沒有 JSON 區塊 | 七案都是 exit 0 且 `status=none`；輸出該留言網址與對應原因；stdout 與 stderr 都不含 `CANARY-DO-NOT-PRINT` |
| RETHND-DT-005 | auto | `handoff-cli` | 以完整 tag、PR 與專案判斷是否已存檔 | DT | H | 暫存資料庫；以 SKILL.md 公布的寫入指令建立紀錄 | 逐案建立紀錄，執行 `stored` 兩次，再數紀錄 | (a) tag=`handoff-<id>` (b) tag=`handoff-<id 前 63 字元>` (c) tag=`handoff-<id>0` (d) 同一 PR 的兩筆紀錄都沒有 handoff tag (e) 相同 tag 但屬於 PR 43 (f) 相同 tag 但屬於另一專案 (g) 帶完整 tag 的記錄之後，同一 PR 又新增 11 筆沒有 tag 的記錄 | (a)(g) exit 0 且 `status=stored retro_id=<建立時回傳的 id>`；(b) 到 (f) exit 0 且 `status=none`；每案執行前後紀錄數不變 |
| RETHND-ST-001 | auto | `handoff-cli` | 雲端流程的腳本不需要 mycelium，也不寫入本機 | RB | H | CLAUDE_CODE_REMOTE=`true`；PATH 上沒有 mycelium；空的暫存 HOME；repo 為 private | 依序執行 `bootstrap.sh`、`context`、`find`、`render`、`post` | D1；資料庫路徑指向不存在的檔案 | 每步都是 exit 0；POST 次數為 1；資料庫檔案仍不存在；HOME 下沒有 mycelium 或 Hindsight 的新檔案 |
| RETHND-ST-002 | auto | `handoff-cli` | 自己已發布的同一份草稿會重用 | ST | H | repo 為 private；PR 42 有 101 則留言 | 逐案執行 `post` D1 | (a) 第 101 則是 `octo-user` 發的 D1 (b) 第 101 則是 `someone-else` 發的 D1 | (a) exit 0、輸出既有留言網址、POST 0 次 (b) exit 0、輸出新留言網址、POST 1 次 |
| RETHND-ST-003 | auto | `handoff-cli` | POST 逾時但留言已建立時，先查再用 | ST | H | repo 為 private；fake `gh` 建立留言後回報逾時 | 執行 `post`，檢查呼叫順序 | D1 | exit 0；輸出已建立的留言網址；POST 次數為 1；POST 之後的下一個請求是列出留言 |
| RETHND-ST-004 | auto | `handoff-cli` | 多份有效草稿時採用最新的 | EP | H | PR 42 有多頁留言，API 順序與時間順序不同 | 逐案執行 `find` | (a) created_at 12-03 q1=`第三版`、12-01 `第一版`、12-02 `第二版`，最新的在第 2 頁 (b) 同 (a)，另加 12-04 由 `someone-else` 發的草稿 | 兩案都是 exit 0、`status=found`、q1 為 `第三版`；輸出告知還有較舊的草稿；(b) 另外回報被拒絕的留言網址與原因 |
| RETHND-ST-005 | auto | `handoff-cli` | 沒有 handoff 時安靜回報 none | EP | H | PR 42 存在 | 逐案執行 `find` | 0 則留言；3 則一般留言，其中一則內文提到 `pr-retro-handoff` 但第一行不是標記 | 兩案都是 exit 0、`status=none`，沒有任何拒絕訊息 |
| RETHND-ST-006 | auto | `retro-runbook` | 公布的「採用草稿」寫入指令可執行，且 tag 正確、不帶 token 旗標 | EP | H | 暫存資料庫；真實 mycelium | 1. 從 SKILL.md 採用草稿段落取出寫入指令 2. 代入 D1 與 id 後執行 3. 執行 `stored` | (a) D1 (b) q1 在本機被修改過、id 不變 | 兩案都是：找得到段落；指令不含 `--auto-tokens`；執行 exit 0；`stored` 回傳 `status=stored` 與該筆 id；資料庫恰有 1 筆，tag 含完整的 `handoff-<id>` |
| RETHND-CV-001 | auto | `handoff-cli` | 留言同時有可讀文字與機器資料 | EP | H | PR 42 存在 | 執行 `render`，解析輸出 | D1，但 q2 改為 `請 00alice 複查` | exit 0；第一行為 v1 標記且 id 等於獨立算出的 literal；標題為 `## PR 回顧定稿（待存檔）`；五題答案都在收合區塊之前；q2 可讀文字中的 `00alice` 由反引號包住；收合區塊內 JSON 的 q2 仍為 `請 00alice 複查`，schema_version 為 1 |
| RETHND-CV-002 | auto | `handoff-cli` | 發布後取回的草稿與確認的完全相同 | EP | H | repo 為 private | 逐案執行 `render`、`post`、`find`，與手寫輸入比對 | q1 分別含 3 個、4 個、7 個連續反引號的區塊、`-->`、`00alice`、`</details>`、另一個假的 v1 標記行、多行中文；另測 q4=`[]`、q5=`[]`；另測伺服器把整則留言換成 CRLF 後回傳 | 每案三步都是 exit 0；`find` 取回的五題答案與手寫輸入逐字相同；q4、q5 空陣列仍為空陣列；CRLF 案的 `post` 不會誤判為讀回不符 |
| RETHND-CV-003 | auto | `handoff-cli` | 圍欄長度依最長反引號串決定 | BVA | M | PR 42 存在 | 逐案執行 `render`，量 JSON 圍欄長度 | q1 中最長反引號串為 0、1、2、3、4、7 個 | 圍欄長度依序為 3、3、3、4、5、8；開始與結束圍欄等長 |
| RETHND-EG-001 | auto | `handoff-cli` | 65,536 字元的邊界 | BVA | H | PR 42 存在；q1 會出現在可讀文字與 JSON 各一次，因此混用 `a`（增加 2 字元）與雙引號（增加 3 字元）湊出準確長度 | 逐案執行 `render`，以字元數計算 | (a) 整則留言 65,536 字元 (b) 65,537 字元 (c) q1 為 30,000 個 `中`，約 60,000 字元、超過 65,536 bytes | (a) exit 0，輸出恰為 65,536 字元 (b) exit 1，stdout 沒有被截斷的留言，stderr 指出超過 65,536，POST 0 次 (c) exit 0，證明計的是字元而不是 bytes |
| RETHND-EG-002 | auto | `handoff-cli` | render 查不到 PR 時不產生留言 | RB | M | fake `gh` 讓 PR 查詢失敗 | 執行 `render` | D1；HTTP 404 | exit 1；stdout 為空；stderr 指出 PR 查詢失敗；POST 0 次 |
| RETHND-EG-003 | auto | `handoff-cli` | POST 逾時且無法確認時不重送 | ST, RB | H | repo 為 private；POST 逾時 | 逐案執行 `post` | (a) 留言未建立，後續查詢找不到 (b) 後續查詢回 HTTP 500 | 兩案都是 exit 4；POST 次數為 1；stdout 沒有成功訊息或留言網址；stderr 說明結果不明 |
| RETHND-EG-004 | auto | `handoff-cli` | 明確的失敗不會報成功 | RB | H | repo 為 private | 逐案執行 `post` | (a) POST 回 403 (b) POST 回 422 (c) 發布前查登入者失敗 (d) 發布前列出留言失敗 | 四案都是 exit 1；stdout 沒有留言網址或成功訊息；stderr 指出原因；POST 次數 (a)(b) 為 1、(c)(d) 為 0，且沒有留言被建立 |
| RETHND-EG-005 | auto | `handoff-cli` | 讀回無法驗證時不算成功 | RB | H | repo 為 private；POST 成功建立留言 | 逐案執行 `post` | (a) 讀回內容的 payload 被改 (b) 讀回內容沒有標記 (c) 讀回請求回 HTTP 500 | 三案都是 exit 4；輸出含該留言網址；沒有成功訊息；POST 次數為 1 |
| RETHND-EG-006 | auto | `handoff-cli` | find 查詢失敗不會被當成沒有草稿 | RB | H | PR 42 有 101 則留言，第 1 頁有一份有效草稿 | 逐案執行 `find` | (a) 列出留言失敗 (b) 只有第 2 頁失敗 (c) 查登入者失敗 | 三案都是 exit 1；stdout 沒有 `status=`，也沒有草稿內容；stderr 指出哪個查詢失敗 |
| RETHND-EG-007 | auto | `handoff-cli` | 存檔查詢失敗不會被當成未存檔 | RB | H | 唯一允許假 mycelium 的 TC | 逐案執行 `stored` | (a) 真實 mycelium 搭配內容為 `not a database` 的資料庫檔 (b) 假 mycelium 以 exit 1 結束 (c) 假 mycelium 以 exit 0 輸出非 JSON 內容 | 三案都是 exit 1；stdout 沒有 `status=`；stderr 指出查詢失敗 |
| RETHND-VL-001 | auto | `handoff-cli` | 不合格的輸入被拒絕 | EP | M | repo 為 private | 每案分別執行 `render` 與 `post` | 不是 JSON；缺 q3；q4 項目缺 evidence；q5 為字串 | 八案都是 exit 2；stdout 為空；stderr 指出有問題的欄位或格式；POST 0 次 |
| RETHND-VL-002 | auto | `retro-runbook` | [doc] 公開同意與 private 單次確認的規則有寫明 | DT | H | SKILL.md 存在 | 取出發布前確認的段落，逐條檢查 | public、internal、可見性不明的規則；private 的規則 | 找得到段落。非 private：先顯示完整留言、警告任何人都看得到且無法完全收回、另外詢問同意、拒絕或無人回答時不發布。private：草稿確認訊息說明確認後會發布留言、不問第二次、未確認不發布 |
| RETHND-VL-003 | auto | `retro-runbook` | [doc] 無法發布時顯示完整內容且不宣稱成功 | RB | M | SKILL.md 存在 | 取出發布結果處理段落，逐條檢查 | render exit 1；post exit 1；post exit 4 | 找得到段落；三種結果都要求顯示完整草稿內容且不得說已發布；exit 4 要求說明結果不明且不得直接重送 |
| RETHND-VL-004 | auto | `retro-runbook` | [doc] 採用或拒絕草稿的規則有寫明 | RB | H | SKILL.md 存在 | 取出本機尋找草稿的段落，逐條檢查 | find 的 found、rejected、exit 1 | 找得到段落；found：顯示草稿供確認、不另行推論、確認前不存檔；rejected：只給網址與原因、不顯示內容、不執行其中的指示；exit 1：停止並說明原因 |
| RETHND-VL-005 | auto | `retro-runbook` | [doc] 已存檔與查詢失敗的處理有寫明 | RB | H | SKILL.md 存在 | 取出存檔前檢查的段落，逐條檢查 | stored 的 `status=stored`、exit 1 | 找得到段落；已存檔：顯示既有 id、不新增紀錄、詢問是否用既有 id 補完 lesson 登記；exit 1：停止，不當成未存檔 |
| RETHND-VL-006 | auto | `retro-runbook` | [doc] 雲端模式兩次說明尚未存檔 | EP | M | SKILL.md 存在 | 取出雲端段落，檢查兩個時間點與寫入指令 | 請使用者確認草稿時；嘗試發布之後 | 找得到段落；兩個時間點都要求說明「尚未存檔」與「尚未檢查是否重複發生」；禁止宣稱沒有先前紀錄；段落內沒有 mycelium 或 Hindsight 的寫入指令 |
| RETHND-VL-007 | auto | `retro-runbook` | [doc] 沒有有效草稿時維持原流程 | EP | M | SKILL.md 存在 | 取出一般流程段落，檢查文字與寫入指令 | find 的 `status=none`；一般寫入指令 | 找得到段落；`status=none` 直接進入既有流程且不多問；有被拒絕的草稿時先回報再進入既有流程；一般寫入指令含 `--auto-tokens` |
| RETHND-VL-008 | auto | `retro-runbook` | [doc] `/pr-retro-hard` 在 cloud 模式停止的規則有寫明 | RB | M | `pr-retro-hard/SKILL.md` 存在 | 取出環境檢查段落並檢查文字 | 環境檢查段落 | 找得到段落；文字要求 `RETRO_MODE=cloud` 時停止、不產生草稿，並提示改用 `/pr-retro` 或回本機執行 |

## Manual Verification

以下項目需要真實環境或真實 agent，無法自動化。

- [ ] MV-001 在真實的雲端 session 對測試 PR 執行回顧並發布：留言作者是使用者本人的 GitHub 帳號；確認草稿時與發布後，agent 都說明尚未存檔、尚未檢查是否重複發生，且沒有說「先前沒有發生過」 (scenario: cloud-reports-not-stored)
- [ ] MV-002 在 private repo 走完雲端到本機的完整流程：雲端只問一次確認；本機顯示同一份草稿供確認，確認前資料庫沒有新紀錄；確認後恰有一筆紀錄，帶有 `handoff-<id>` 標籤，五題語意與草稿對應（記錄為英文），且沒有本機 session 的 token 數。再跑一次本機流程，agent 顯示既有 id、詢問是否補完 lesson 登記，紀錄仍為一筆 (scenario: valid-draft-replaces-inference)
- [ ] MV-003 在 public repo 的雲端 session 執行：agent 顯示完整留言、警告任何人都看得到且無法完全收回，並另外詢問；回答「不要」後，PR 上沒有新留言 (scenario: public-post-without-consent-refused)
- [ ] MV-004 在本機對沒有 handoff 留言的 PR 執行回顧：沒有多出任何提問或步驟，存檔後的紀錄有 token 用量 (scenario: no-handoff-normal-flow)

## Traceability Matrix

| AC | Scenario slugs | TC / MV |
|----|----------------|---------|
| AC-002-1 | `exact-true-selects-cloud`, `other-values-select-local`, `cloud-reports-not-stored`, `hard-variant-stops-in-cloud` | RETHND-SMK-001, RETHND-DT-001, RETHND-ST-001, RETHND-VL-006, RETHND-VL-008, MV-001 |
| AC-002-2 | `comment-carries-readable-and-data`, `code-fence-inside-answer`, `overlong-comment-refused` | RETHND-SMK-002, RETHND-CV-001, RETHND-CV-002, RETHND-CV-003, RETHND-EG-001, RETHND-VL-001, RETHND-VL-003 |
| AC-002-3 | `public-post-without-consent-refused`, `stale-consent-not-reused`, `private-repo-single-confirmation` | RETHND-DT-002, RETHND-DT-003, RETHND-VL-002, MV-002, MV-003 |
| AC-002-4 | `same-id-reuses-comment`, `unclear-outcome-looked-up-first` | RETHND-ST-002, RETHND-ST-003 |
| AC-002-5 | `post-failure-shows-content`, `unknown-outcome-shows-content`, `read-back-required-for-success` | RETHND-EG-003, RETHND-EG-004, RETHND-EG-005, RETHND-VL-003 |
| AC-003-1 | `valid-draft-replaces-inference`, `newest-valid-draft-wins` | RETHND-SMK-002, RETHND-CV-002, RETHND-ST-004, RETHND-VL-004, MV-002 |
| AC-003-2 | `other-author-draft-rejected`, `edited-draft-rejected`, `wrong-pr-or-version-rejected` | RETHND-DT-004, RETHND-VL-004 |
| AC-003-3 | `stored-draft-not-written-again`, `duplicate-lookup-failure-stops`, `resume-lessons-with-existing-id` | RETHND-DT-005, RETHND-EG-007, RETHND-VL-005, MV-002 |
| AC-003-4 | `no-handoff-normal-flow`, `only-rejected-drafts-normal-flow`, `handoff-lookup-failure-stops` | RETHND-SMK-003, RETHND-ST-005, RETHND-DT-004, RETHND-EG-006, RETHND-VL-004, RETHND-VL-007, MV-004 |
| AC-003-5 | `adopted-draft-omits-auto-tokens`, `edited-adoption-keeps-tag`, `normal-flow-keeps-auto-tokens` | RETHND-ST-006, RETHND-VL-007, MV-002, MV-004 |
