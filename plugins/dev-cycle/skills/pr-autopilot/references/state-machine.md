# PR Autopilot 狀態機

本文件把 **現行** 的 `pr-cycle-deep`（dev-cycle）、`pr-retrospective`（growth）與 `clean-wt`
（dev-cycle command）三個流程，對映成 13 個 phase 的外層狀態機，並記錄實作時必須遵守的 invariant。

> 讀者：未來不在場、要維護或擴充 autopilot 的工程師。所有「現行行為」都標出處
> （`檔案:行號`，行號為 2026-11-29、base `cd8a3697`）；**實測** 與 **推論** 分開標示。

## 0. 先決定位：它不是什麼

| 既有元件 | 性質 | 與 autopilot 的邊界 |
| --- | --- | --- |
| `pr-cycle-deep` 的 `review_checkpoint.py` | **內層** 狀態機，管單一 PR 的 mob review（Step 1.5–11，`.pr-review/state.md`，`review_checkpoint.py:36-53`） | autopilot 是 **外層**：目前不呼叫它的任何指令（含唯讀 gate），也不讀寫它的 state。內層仍由 pr-cycle-deep 的 lead 驅動 |
| `tasks/pr_orchestrator`（`pr-cycle-fast` 背後） | agent 照 runbook 驅動的 **ledger**：`transition()` 只驗證 `(from, to)` 合法並記錄，不執行任何副作用（`tasks/pr_orchestrator/service.py:41-69`）；依賴 pydantic，位於 `tasks/`，**不隨 plugin 出貨**（推論：plugin 目錄只含 `commands/`、`skills/`；`pr-retrospective` SKILL.md:79 明文要求「不從 checkout import tasks」） | autopilot 是 **決定性 runner**：自己執行（或委派）副作用，並保證恰好一次。**不共用程式碼**，原因見 §8 |
| `clean-wt`（`commands/scripts/clean_wt.sh`） | 報告優先、`--apply --only <核准名單>` 才刪 | CLEANED 只走這條路，且刪除屬 destructive 核准 |

## 1. 十三個 phase 與現行步驟的對映

| Phase | 現行對應 | 進入條件 | 副作用（皆須冪等） | 離開條件（證據） |
| --- | --- | --- | --- | --- |
| `PREFLIGHT` | pr-cycle-deep Step 0（`detect_voices.py`、`mob-detection-cache`，SKILL.md:65-180）、`git branch --show-current`（global CLAUDE.md）、`setup-review-dir.sh` 的 fresh fetch | runner 啟動 | 取得 per-PR 鎖、`git fetch`、讀 PR／分支現況、分類 diff 是否碰 Terraform／migration | 目前 checkout 就是流程分支且不是 base／`main`／`master`、工作樹乾淨；evidence 記 `branch`、`head`、`pr`、`commits_ahead`、`infra`。查到已 merge 的 PR 時直接進 `MERGED` |
| `IMPLEMENT` | **現行流程沒有此步**（pr-cycle-deep 從已存在的分支開始）；pr-cycle-fast 同樣假設有 PR | 分支相對 base 沒有 commit 且沒有 PR | `AgentWork` handoff（LLM 實作） | 工作樹乾淨、相對 base 有 ≥1 commit |
| `PUSH` | Step 1：commit、`git push -u origin HEAD`、`gh pr create --body-file`、`review-label.sh add`（SKILL.md:206-331） | 有 commit、PR 尚未存在或本地領先遠端 | 先查 PR 是否已存在（by head 分支）→ `git push origin <branch>:<branch>` → `gh pr create` → 加 `review-in-progress` label | 遠端 head SHA == 本地 HEAD；PR 為 OPEN |
| `CI_REGISTERED` | Step 1.5 只把 CI 當資訊（`pre_review_check.py`，SKILL.md:385）；Step 9 才真正等 CI（SKILL.md:1741-1755） | PUSH 完成或 FIXES_PUSHED | 只讀：輪詢 checks | 針對 **此 head SHA** 至少註冊 1 個 check（狀態不拘）即進 `CI_GREEN`；超過期限仍沒有任何 check 則 `ci_never_registered`。名稱集合穩定與否在 `CI_GREEN` 判定 |
| `CI_GREEN` | Step 9 `gh pr checks --watch`＋`review_checkpoint.py ci` | CI_REGISTERED 完成 | 只讀 | 針對 **此 head SHA** 的 check 全部通過且名稱集合穩定（連續 `stable_polls` 次、至少 `ci_settle_s` 秒）；任一失敗 → 交 `AgentWork`（CI 修復）→ `FIXES_PUSHED` |
| `REVIEW_ROUND_N` | Step 1.5/1.7 前置 gate → Step 3 R1 → 3.4 gate → Step 4 R2 → Step 5/5a/5b/5c（SKILL.md:527-1378）；N ∈ {1,2}（Step 7，SKILL.md:1476-1490） | CI_GREEN | 派 reviewer job、收結果、`final.md` 彙整（AgentWork）、貼 summary 留言（標記冪等） | **所有 reviewer job 皆終態** → 彙整 → summary 已貼；blocking set 為空 → `CONVERGED`，否則第一輪 → 修復、第二輪停在 `circuit_breaker`。全部聲部失敗時停下，再 `run` 重派失敗的聲部 |
| `FIXES_PUSHED` | Step 6：fix subagent＋`preflight-pr-push.sh && git push`＋live recheck＋`review_checkpoint.py post-fix`（SKILL.md:1380-1472） | blocking set 非空，或 CI 失敗 | `AgentWork`（修復）→ preflight（re-fetch PR）→ `git push origin <branch>:<branch>` | 遠端 head == 新本地 HEAD；舊 SHA 的 CI／review 證據全數作廢（round 在下一次 CI 綠燈時才 +1，上限 2） |
| `CONVERGED` | Step 7 Convergence condition（SKILL.md:1559-1565）＋Step 8 人類 quick pass（SKILL.md:1642-1724） | blocking set 為空、人類裁決 `false_positive`，或沒有下一輪可審且 CI 綠 | 無（只讀 state） | `reviewed_head` 不等於目前 head（第二輪之後的修正，或 `accept-head` 之後）→ 需 `human_review` 核准；否則直接進 `MERGE_APPROVAL` |
| `MERGE_APPROVAL` | Step 8 `ship`（`--ship-approved`，SKILL.md:1736-1737）＋pre-merge version bump 確認（pr-cycle-deep SKILL.md「Pre-merge check: version bump」，先跑 detect_version_mode.py）＋`preflight-pr-merge.sh`（SKILL.md:1761-1780） | CONVERGED | 即時重查 PR（OPEN、非 draft、非 DIRTY／BEHIND）與 CI | 一筆 `merge` 核准，綁定 `head_sha`＋version bump 決定＋人類原話 |
| `MERGED` | Step 10（SKILL.md:1759-1844） | 核准成立 | 先撤 `review-in-progress` label（否則有 Review Gate 的 repo 會互等；之後 head 變動會貼回）。**預設不執行 merge**：印出人類要執行的指令，之後的 `run` 觀察 live 狀態直到 `MERGED` 並取得 `mergeCommit.oid` | live `state == MERGED` 且 merge commit SHA 非空 |
| `RETRO_WRITTEN` | `/pr-retro`（pr-retrospective Step 0–6，SKILL.md:59-298、822-831） | MERGED | 先 `mycelium retro search --pr-number`；沒有才交 `AgentWork`（需人類校準 Step 3） | `retro search` 讀回的紀錄 id／project 與 PR 相符 |
| `FOLLOWUPS_FILED` | Step 10b（SKILL.md:1846-1867）：每個 PR 至多一張 issue，首段 `來源：PR #N（merge commit SHA）` | RETRO_WRITTEN | 先以 list endpoint 找首段標記；沒有才 `gh issue create` | 彙整的 `deferred` 加上 `carryover` 為空 → 記 `issue: null`；否則 evidence 記建立（或 probe 認出）的 issue 號碼 |
| `CLEANED` | `/clean-wt`（`commands/clean-wt.md:23-38`） | FOLLOWUPS_FILED | 報告模式 → 列出 worktree 與 ignored 檔案 → 取得綁定該清單的 `destructive_cleanup` 核准 → `--apply --only <核准名單>` | 核准名單內的分支皆已消失；呼叫端分支與被 lock 的 worktree 為 KEEP（明確終止，不重試） |

`REVIEW_ROUND_N` 的 N 是 **bounded re-review pass**（1／2），不是 R1／R2 debate（SKILL.md:1481-1483）。
不存在 Round 3（SKILL.md:1489）。

## 2. 轉移表

```text
PREFLIGHT       -> IMPLEMENT | PUSH
IMPLEMENT       -> PUSH
PUSH            -> CI_REGISTERED
CI_REGISTERED   -> CI_GREEN
CI_GREEN        -> REVIEW_ROUND_N | FIXES_PUSHED(CI 失敗，交 agent 修復)
                   | CONVERGED(第二輪之後的修正沒有第三輪可審：CI 綠後直接收斂，需 human_review)
REVIEW_ROUND_N  -> CONVERGED | FIXES_PUSHED
FIXES_PUSHED    -> CI_REGISTERED          (新 head；round 不變，CI 綠後 round+1)
CONVERGED       -> MERGE_APPROVAL
MERGE_APPROVAL  -> MERGED
MERGED          -> RETRO_WRITTEN
RETRO_WRITTEN   -> FOLLOWUPS_FILED
FOLLOWUPS_FILED -> CLEANED
PREFLIGHT 查到 PR 已 merge -> MERGED（merged_mid_review=false）
任何 PUSH..MERGE_APPROVAL 之間偵測到 live MERGED -> MERGED（merged_mid_review=true）
```

上表是 runner 實際走的路徑。`phases.TRANSITIONS` 另外允許 `CI_REGISTERED -> FIXES_PUSHED`，
但 runner 不走這條：CI 失敗一律在 `CI_GREEN` 判定。

`status`（與 phase 正交）：`running`｜`waiting_human`｜`waiting_agent`｜`waiting_external`｜`paused_usage_limit`｜
`blocked`｜`abandoned`｜`done`。phase 回答「做到哪」，status 回答「現在為什麼停」。

## 3. 持久化契約

- 每個 PR 一個 JSON，路徑 `<git-common-dir>/pr-autopilot/<owner>__<repo>/pr-<N>.json`
  （沒帶 `--pr` 建立時檔名是 `branch-<slug>.json`，PR 建立後沿用原檔名；以 `--pr` 或 `--branch` 都能
  定位到同一個檔）。
  放在 **git common dir** 而非工作樹：CLEANED 會刪 worktree，放在裡面狀態會跟著消失
  （`clean_wt.sh` 對 gitignored 內容一律視為可丟棄，`commands/clean-wt.md:155-175`）。
- 損毀一律拒絕載入。定位狀態檔時，找不到且存在**可能就是它**的損毀檔（檔名為本次的 PR 或分支；
  沒給 `--pr` 時任何損毀的 `pr-<N>.json`）同樣報錯，不另建新狀態。因此一個損毀的舊 `pr-<N>.json`
  會擋住同 repo 還沒有狀態檔的分支，需由人類處理該檔。
- 原子寫入：同目錄寫暫存檔 → `fsync` → `os.replace` → `fsync` 目錄。永遠不就地改寫。
- 每個外部副作用 **write-ahead**：先持久化 `effects[key] = {status: "intent"}`，執行，再寫 `done`。
  resume 時遇到 `intent` 但沒有 `done`，**先對遠端 probe**，確認沒落地才重做。
- 欄位：`schema_version`、`repo`、`pr`、`branch`、`base`、`head_sha`、`phase`、`status`、`round`、
  `reviewers`（job 狀態）、`findings`、`ci`（run id、check 名稱集合、每個 SHA 的結論）、
  `approvals`、`effects`、`evidence`（每個 phase 一筆）、`history`、`pause`，以及 `run_config`
  （第一次 `run` 的設定，讓之後只帶 `--branch --repo` 就能接續）。

## 4. Invariant（皆需有測試守著）

1. **未收齊所有 reviewer 結果，不得彙整或貼 summary。** `pending`／`running`／「回報完成但結果檔缺失」
   都算 outstanding。逾時不會自動降級為 unavailable，而是暫停等人類（對應 Step 3.3 exit 3，SKILL.md:896-905）。
2. **checks 尚未註冊前，不得判 CI 失敗。** `gh pr checks` 在無 check 時的輸出與工具錯誤不同；
   「0 個 check」是 `not_registered`。late registration：註冊集合必須穩定後才可判綠。
3. **每次 push 與 merge 前 re-fetch PR。** 遠端 head ≠ 預期 head → 不推（對應 `preflight-pr-push.sh` exit 3）。
4. **review 期間 PR 已 merge → 剩餘修復改開新 PR**，從 **剛 fetch 的 `origin/<base>`**（PR 的 base 分支）建分支，
   只搬「修復差異」（已推送的 head..本地修復 head 的 patch，以 3-way 套到最新的 base）。
   **不用** `checkout <舊 ref> -- <paths>`：squash 之後整檔還原會蓋掉 base 之後的新改動；
   套不上就 `followup_conflict` 交人類，不留下半成品（global CLAUDE.md：squash 後不 cherry-pick）。
   修復來源讀 **PR 分支的 ref**，不讀目前 checkout 的 HEAD（人類 merge 後 checkout 通常已切走）；
   修復回報完成卻找不到來源時停在 `followup_source_unverified`，不可只列成 issue 就結束。
   分支 tip 是已推送 head 的後代，且等於被 merge 的 head，或（修復已回報完成時）是它的祖先時，
   視為修復已併入，不建 follow-up；
   本機缺少被 merge 的 head 物件時判不了祖先關係，不算已併入。分支不是已推送 head 的後代
   （含 rebase 後才 merge）一律不算：ref 上分不出改寫後的歷史有沒有帶著修復。
   fix 結果是 `ok: false` 時，即使 commit 已併入，findings 仍進 `carryover`，併入 follow-up issue。
   follow-up 分支在 commit 完成後才建立（暫時 worktree 全程 detached、用完即移除，不占住分支），probe 另驗證它領先 base 且含本次搬移標記。
5. **已知暫時性錯誤（GitHub 502／503／504 等）指數退避重試；非冪等寫入重試前先 probe**
   ——504 時寫入可能已落地。分類只看 gh／git 失敗時的 stderr；例外訊息裡的分支名與檔名、
   以及「輸出格式不符」（`GhDataError`）一律不重試。
6. **撞 usage limit → 暫停並寫 handover**，不重試、不丟狀態。
7. **人類核准** 才可 merge、destructive cleanup（runner 請求）。核准綁 `kind`＋`head_sha`＋payload，
   head 變動即失效，記錄人類原話，agent 不得自簽（dry-run 亦同）。
   PR 觸及 Terraform（`.tf`、`.tfvars`、`.tf.json`、`.tfvars.json`）／migration 檔案時，merge 核准之前另需 `terraform_apply`／`db_migration` 核准。
   這兩類動作 **autopilot 自己不執行**；`guard.GuardedShell` 備好了「認得並拒絕這類指令」的元件，
   但目前沒有任何呼叫端接線。
8. **`accept-head` 不沿用舊 review。** reviewer job 與彙整以輪次為 key；本輪已彙整時，接受新 head
   後跳過 review 並要求 `human_review`，不得把未審過的 head 記成 `reviewed_head`。
9. **CI 自動派修有上限**（`max_ci_fixes`，預設 3），超過停在 `ci_fix_limit`。
10. **circuit breaker 裁決只涵蓋人類看過的東西。** `rule` 只在停在 `circuit_breaker` 時接受，裁決綁定
    `head_sha` 與 blocking findings；任一不同，runner 重新請人類裁決。

## 5. 現行行為與指定 phase 順序的差異（實作照指定順序，差異在此留檔）

| # | 現行 | 指定順序 | 處理 |
| --- | --- | --- | --- |
| D1 | mob review **先於** CI；CI 在 Step 9（SKILL.md:1741）才是 gate，Step 1.5 只當資訊（SKILL.md:385） | `CI_GREEN` 在 `REVIEW_ROUND_N` 之前 | 照指定順序。MERGE_APPROVAL 前 **再即時重查 CI**（修復 push 會改 head） |
| D2 | follow-up issue 在 Step 10b，merge 確認後立刻建立，早於 `/pr-retro` | `RETRO_WRITTEN` → `FOLLOWUPS_FILED` | 照指定順序。兩者互不依賴（issue 只需 merge commit SHA），順序可互換 |
| D3 | `gh pr merge` 被 `protect-push` 擋，人類以 `! gh pr merge` 執行 | MERGE_APPROVAL → MERGED | runner 的 subprocess **不會經過 PreToolUse hook**，若由它執行 merge 會繞過 `protect-push`。預設 `ManualMerger`：只印指令並觀察 |
| D4 | 人類 `ship` 在 Step 8，**早於** CI（Step 9）與 version bump 確認 | 單一 `MERGE_APPROVAL` | 合併成一筆核准，payload 必含 version bump 決定；`ship` 的 head 綁定語意保留 |
| D5 | Review Contract 建 PR 前需人類確認（pr-cycle-deep SKILL.md Step 1） | 核准清單未列 | 保留為第五種核准 `review_contract`（綁 PR body 的 sha256） |
| D6 | pass 2 之後的修正 head 需 `human-review` 人類看過 diff（SKILL.md:1603-1624） | 未列 | 保留為核准 `human_review`（綁 `reviewed_head..head`） |
| D7 | Step 11 Spectra archive／Jira sync（SKILL.md:1871-1953）為選用 | 不在 13 phase | **不納入**；FOLLOWUPS_FILED 之後由 pr-cycle-deep lead 自行處理 |
| D8 | Step 1.5（pre-review check）、1.6（事實掃描）、1.7（red-first）是 lead 在派出 reviewer 前的步驟 | `REVIEW_ROUND_N` 內沒有對應 | **不重新實作**：它們依賴 repo 提供的 checker 與 LLM 判斷。由 lead 在派出 reviewer 之前完成；`--reviewer-cmd` 注入的指令只負責產出結果檔 |
| D9 | merge 時 review 已彙整、修復尚未開始 | 「剩餘修復改開新 PR」 | 沒有 code 可搬，建 PR 沒有意義：blocking findings 進 `carryover`，併入 FOLLOWUPS_FILED 的 issue（首段來源標記不變） |

## 6. 外部副作用的冪等做法

| 副作用 | idempotency key | probe（resume 時先查，不信本地記錄） |
| --- | --- | --- |
| `git push` | `push:<branch>:<head_sha>` | 遠端 branch SHA == 預期 SHA |
| `gh pr create` | `pr-create:<branch>` | `gh pr list --head <branch> --state all` |
| review summary 留言 | `comment:round-<n>:<head_sha>` | list comments，找首行 `<!-- pr-autopilot:... -->` 標記 |
| `gh issue create` | `issue:pr-<N>` | list issues（**不用 `--search`**，索引延遲會誤判不存在），找首段 `來源：PR #N（merge commit …）` |
| retro 寫入 | `retro:pr-<N>` | `mycelium retro search --pr-number <N> --project <P>`；`lessons add` 無條件 INSERT、`--park` 不可重試，故不自動重做 |
| cleanup | `cleanup:<branch>` | 分支 ref 是否仍存在；`clean_wt.sh` 本身用 compare-and-swap 刪除 |

## 7. 假設與未驗證處

- **usage limit 偵測字串**：repo 內沒有既有的偵測實作可沿用（只有 `test_review_checkpoint.py:408` 把
  `"usage limit"` 當 reason 文字）。pattern 寫死在 `retry.py`（沒有設定項），屬 **假設**，需在真實撞限時校正。
- **GitHub 暫時性錯誤字串**：採 `gh` 的 `HTTP <code>:` 輸出格式（推論，未在本機人為製造 504 驗證）。

### 已實測的外部行為（2026-11-29，gh 2.105.0／git 2.56.1，樣本內嵌於測試）

- `gh pr checks <n> --json` 的欄位只有 `bucket, completedAt, description, event, link, name,
  startedAt, state, workflow`：**沒有 run id、也沒有 head SHA**。因此 CI 結論綁 head SHA 的做法是：
  前後各 `gh pr view` 一次比對 `headRefOid`，run id 另用 `gh run list --commit <sha>`
  （欄位 `databaseId, headSha, …`）取得。用不存在的欄位（如 `databaseId`）會靜默回空值。
- **尚無任何 check** 與 **PR 不存在** 都是 exit 1、stdout 為空，只有 stderr 不同：
  `no checks reported on the '<branch>' branch` 對 `GraphQL: Could not resolve to a PullRequest …`。
  adapter 因此以 stderr 區分：前者是「尚未註冊」，後者是錯誤；把後者當成前者會永遠等一個不存在的 PR。
  有 JSON 時（exit 0／1／8）一律以 JSON 為準。
- `clean_wt.sh` 報告以 `══ SAFE／KEEP／BLOCKED／REVIEW` 分區，刪除成功行是 `[OK] 分支已刪除：<b>`；
  `--apply` 部分失敗時 exit 1 但仍會印出已刪除的分支，adapter 兩者都讀。
  在 worktree 內呼叫時，呼叫端所在分支是 KEEP（`(呼叫端所在分支)`）。
- `mycelium retro search --pr-number N --json` 無結果時印 `[]`；不加 `--json` 時印
  `(無符合記錄)`（不是 JSON，不可當成「沒有」）。retro 資料庫是跨 project 共用的，所以要同時帶
  `--project` 並自行比對 `pr_number`。
- CI 判定忽略名稱剛好是 `Review Gate` 的 check（`Config.review_gate_check`）：只剩它時視為尚未註冊
- 「repo 沒有 `review-in-progress` label」沿用 `review-label.sh` 的偵測：`gh label list --search`
  找不到精確名稱，視為「沒有阻擋機制」（不是失敗），並在 PUSH 的 evidence 揭露。撤除前先回讀 PR 的
  labels，不在 PR 上就不呼叫 `gh pr edit`（`gh` 對此情況的實際回應未實測，此做法不依賴它）。

## 9. 驗證紀錄

- 測試先行：紅燈（13 個測試檔收集階段即失敗）先於實作 commit。
- fault injection（`test_fault_injection.py`，共 485 個測試）：happy path 與 mid-review merge 兩種
  情境各自在**每一個**持久化與副作用邊界殺掉 runner 並以全新 Runner 接續；另有 13 個「剛進入某個
  phase 就被殺」的案例，以及一個涵蓋 40 組連續兩次中斷的案例。每種情境重啟後 push／開 PR／留言／
  建票／retro／清理皆須與不中斷的基準完全相同（恰好一次）。**這組 sweep 抓到一個真實 bug**：fix push 已落地但 `done` 尚未記錄
  就被殺掉，resume 時把「自己剛推的 head」誤判為 stale head。
- mutation 驗證（30 個，每個只改一處、先 `compile()`、從備份逐位元還原）：第一輪 25 個被殺、
  1 個預期存活、**4 個非預期存活，每一個都是真實的測試缺口**（`stable_polls` 被 settle 視窗遮蔽、
  彙整前的 live 檢查沒被斷言、`MERGED` 階段自己的 head 檢查沒被單獨測、follow-up 測試資料離得太遠
  所以沒證明 `--3way` 必要）。補測試後全部被殺；唯一預期存活的是 `_guard_live` 的 head 比對，
  因為 push／merge 前還有第二道檢查（`_push_checked`／`_merge_open`），屬刻意的 defense in depth。

## 8. 架構分岔（待人類裁決）

autopilot 另建於 `plugins/dev-cycle/skills/pr-autopilot/`，**不擴充** `tasks/pr_orchestrator`。

| 選項 | 優點 | 缺點 |
| --- | --- | --- |
| A（本次採用）：另建 stdlib-only 套件，放進 plugin | 隨 plugin 出貨，其他專案可用；不依賴 repo 的 `tasks/`、pydantic；不動 pr-cycle-fast 既有行為 | 兩套狀態機並存、語彙相近，需要靠 SKILL.md description 的互相導向避免誤觸發 |
| B：擴充 `tasks/pr_orchestrator` | 單一狀態機、單一測試面 | 不隨 plugin 出貨（其他專案無法用）；pr-cycle-fast 的 ledger 語意（不執行副作用）會被改變；需要 pydantic |
| C：把 pr-cycle-fast 也遷到新引擎 | 長期最乾淨 | 範圍遠超本任務，且會改動現役 skill |

此決定屬架構裁決，已在最終報告列為待人類確認；若選 B 或 C，本套件的 `state`／`runner` 可原樣遷入。

## 10. 安全審視後的加固（push 後的自動審視，三項皆成立並已修）

| 問題 | 為什麼成立 | 修正 |
| --- | --- | --- |
| manual merge 指令沒有綁 head | 核准綁了 head，但人類照貼的指令沒綁，最後一哩路沒有擋 | 指令加 `--match-head-commit <核准的 head>`；merge 之後若實際被 merge 的 head 與核准不同，在 MERGED 的 evidence 記 `head_matches_approval: false` 並寫入 history 警告（merge 已無法撤銷，不阻擋後續 phase，但不可靜默） |
| `gh pr list --head` 只比對分支名 | fork 的同名分支 PR 會被當成我們的 PR | `GhCli` 以 `headRepositoryOwner`（等於 origin 的 owner）與 `baseRefName` 過濾；head repo 被刪、owner 未知時也不採信。讀不到 origin 的 owner 時停在 blocked，不認領任何 PR。CLOSED 的 PR 一律不認領：同分支只剩已關閉的 PR 時視為沒有 PR，推送前仍要 `review_contract` 核准 |
| probe 以內容比對判斷自己的寫入已落地 | 公開 repo 任何人都能貼含標記的留言／issue，讓 autopilot 以為 summary 或 follow-up issue 已存在而略過 | probe 另外驗證作者等於目前登入的 gh 帳號（`viewer_login`，讀不到就報錯，不當成「不驗證」） |

三項都先寫測試，並以 mutation 驗證（5 個 mutation 全被殺）。
