# PR Autopilot 狀態機

> 狀態：設計＋實作（`tasks/pr_autopilot/`）。本文件記錄**現行手動流程**（pr-cycle-deep、
> pr-retrospective、clean-wt）如何對應到 13 個 phase，以及 autopilot 額外加上的不變式。
> 對應 file:line 取自 2026-11-29 的 `origin/main`；SKILL.md 行號會漂移，改動前請重新確認。

## 設計決定（使用者可推翻）

1. **新增 sibling module `tasks/pr_autopilot/`，不改 `tasks/pr_orchestrator/`。**
   `PRState` 與 `_TRANSITIONS`（`tasks/pr_orchestrator/service.py`）被 pr-cycle-fast 與其測試依賴；
   13 個 phase 的語意（CI_REGISTERED、FOLLOWUPS_FILED 等）與其 13 個 state 不同，硬改會破壞既有契約。
   沿用其 `tmp + os.replace` 持久化模式與 `GH_REPO`／`--repo-root` 處理慣例。
2. **Runner 不做 LLM 工作。** IMPLEMENT、reviewer、fix、retro 草稿都是 agent 工作，建模成
   「job」（`dispatched`／`done`／`failed`／`missing`／`usage_limit`）：runner 派發並等待，不呼叫。
3. **Runner 永不執行 `gh pr merge`。** `protect-push` 本來就擋它；runner 在 MERGE_APPROVAL 暫停，
   由人執行，再由 re-fetch 觀察到 MERGED。
4. **所有外部副作用走單一 `Gateway` 介面**（gh／git／job／clock），測試用 fake、dry-run 用唯讀
   recording adapter。Gateway 只暴露 `find_*` 與 `create_*` 兩個原語，**冪等由 runner 組合**
   （先 find 再 create），不是由 gateway 內建去重——否則 fault injection 測的是 fake 而非 runner。

## 現行流程對照（13 個 phase）

| Phase | 現行對應 | 既有 gate／exit code | 備註 |
|-------|----------|----------------------|------|
| PREFLIGHT | pr-cycle-deep Step 1／1.5／1.6／1.7（`SKILL.md:206-461`） | `review-label.sh` 0／10／其他；`pre_review_check.py` 0／1／2；`red-first.sh` 0／1／2／3 | autopilot 只做機械檢查（PR OPEN、分支一致）；Contract 確認屬人類 gate |
| IMPLEMENT | **無對應步驟**：pr-cycle-deep 審的是已寫好的 PR；初始 push 在 push gate 之外（`SKILL.md:222,1384`） | — | autopilot 建模為 job |
| PUSH | 初始 `git push -u origin HEAD`；之後修正 push 用 `preflight-pr-push.sh <pr> <expected-head>`（`SKILL.md:1380-1394`） | exit 0 OK；2 MERGED/CLOSED；3 head 移動／非 fast-forward；其餘一律擋 | 必須 explicit refspec（CLAUDE.md） |
| CI_REGISTERED | **無對應**：`configure-ci` 只記本地 CI 指令（`SKILL.md:1257-1260`） | 無腳本檢查 GitHub 是否已註冊 checks | 本 module 新增 |
| CI_GREEN | 本地：lead 重跑 `<ci_command>`（`SKILL.md:1423`）；遠端：Step 9 `gh pr checks --watch` ＋ `review_checkpoint.py ci`（`SKILL.md:1724-1740`） | pending／fail／missing／API error 都停在 Step 9 | 使用者指定順序為 CI 先於 review；現行 skill 是 review 後才 Step 9，兩者差異見下 |
| REVIEW_ROUND_N | Step 2→3（3.0 snapshot、3.3 voices gate）→3.4→4→5→5a→5b→5c | `preflight-review-snapshot.sh` 0／2／3／4；`review_checkpoint.py voices` 0／2／3；`check_review_counts.py` 0／1／2 | 上限 2 輪（`SKILL.md:1461-1500`） |
| FIXES_PUSHED | Step 6（`SKILL.md:1365-1459`） | 修完驗 `git status` 乾淨、`git log baseline..HEAD` 非空、headRefOid == local HEAD、lead 重跑 CI | |
| CONVERGED | Step 7＋8：blocking set 是唯一 LGTM gate（`SKILL.md:1544-1550`） | circuit breaker：第 2 輪仍有 blocking → 停（`SKILL.md:1552-1585`） | |
| MERGE_APPROVAL | Step 8「ship」＋Step 10 `preflight-pr-merge.sh`（`SKILL.md:1700-1800`） | exit 0／2／3 draft／4 DIRTY・BEHIND | exit 0 **不等於** merge-ready（BLOCKED／UNSTABLE 也回 0），CI 須另查 |
| MERGED | Step 10：`gh pr merge --squash --delete-branch`，驗 `mergeCommit` 非空（`SKILL.md:1742-1827`） | | |
| RETRO_WRITTEN | **不在 pr-cycle-deep**；僅 `SKILL.md:1933` 提示「建議跑 /pr-retro」。`pr-retrospective` 為獨立 skill，需人類校準草稿 | 冪等偵測：`mycelium retro search --pr-number N --project P`（`pr-retrospective/SKILL.md:107`） | skill 本身只把它當非阻擋 hint，不防重複寫入 |
| FOLLOWUPS_FILED | Step 10b：MERGED 且 `merge_commit_sha` 非空後，每 PR 最多 1 張 issue（`SKILL.md:1829-1852`）；5c 禁止合併前建票 | 失敗只 `[WARN]` | |
| CLEANED | **不在 skill**；對應 `clean-wt` command → `commands/scripts/clean_wt.sh` | 預設只報告；`--apply --only <br>`；`--apply` 不帶 `--only` 會刪全部 SAFE（issue #543） | autopilot 一律先報告，核准後帶 `--only` |

### 現行流程與 autopilot 的差異（刻意）

- **CI 與 review 的順序**：現行為 review 收斂後才在 Step 9 看 CI。使用者指定 CI_GREEN 先於 REVIEW_ROUND_N，
  autopilot 依指定順序，且**每次 push（含 FIXES_PUSHED）後都重回 CI_REGISTERED**；CONVERGED 時再驗一次
  「最終 head 的 CI 綠」。
- **現行流程的缺口（autopilot 補上）**：`start` 不是冪等的，resume 必須先 `resume`、無 state 才 `start`；
  `.pr-review/` 內的 `deferred-issue.md` 在 worktree 內，**CLEANED 前必須先 FOLLOWUPS_FILED**，否則 clean-wt
  會連 worktree 一起刪掉；Step 8 移除 review-in-progress label 早於 Step 9 CI，label 不能當 merge 安全依據。
- **人類 gate 仍保留**：Contract 確認、disputed 裁決、Step 8 ship、pass-2 `human-review`、版本 bump 選擇、
  draft→ready、retro 的專案確認。autopilot 只在這些點回報 `needs_human`，不代答。

## 狀態機

```text
PREFLIGHT -> IMPLEMENT -> PUSH -> CI_REGISTERED -> CI_GREEN -> REVIEW_ROUND_N
   REVIEW_ROUND_N --(無 blocking)--------------------------> CONVERGED
   REVIEW_ROUND_N --(blocking, n < 上限)--> FIXES_PUSHED --> CI_REGISTERED（round n+1）
   REVIEW_ROUND_N --(blocking, n = 上限)--> needs_human（circuit breaker）
   CI_GREEN --(check fail)--> FIXES_PUSHED --> CI_REGISTERED
CONVERGED -> MERGE_APPROVAL -> MERGED -> RETRO_WRITTEN -> FOLLOWUPS_FILED -> CLEANED
任一 phase 偵測到 PR 已 MERGED（merge 發生在審查途中）-> 見「mid-review merge」
```

`status`（正交於 phase）：`active`／`waiting`（等外部事件，可重試）／`needs_human`／`paused`（usage limit）／`done`。

## 不變式與強制位置

| # | 不變式 | 強制方式 |
|---|--------|----------|
| I1 | 任一 reviewer 未結束，不得摘要該輪 | REVIEW_ROUND 只在所有 reviewer 為 `done` 或被人類 `waive` 時才摘要；`missing`（逾時）→ `needs_human` |
| I2 | checks 尚未註冊前不得視為 CI 失敗 | 空清單、或只有舊 SHA 的 checks ＝「未註冊」＝ waiting；逾時 → `needs_human`，**不是** failed |
| I3 | 每次 push 與 merge 前重新 fetch PR | handler 先呼叫 `fetch_pr`；head 與已知不符 → `needs_human(stale_head)`，不 push |
| I4 | 審查途中 PR 被 merge | 不對已 merge 的 branch push；剩餘 blocking／未推送修正以**從最新 main 建立的新 PR**承接（`checkout <ref> -- <paths>`，不 cherry-pick），冪等 |
| I5 | 已知暫時性失敗以 backoff 重試 | `TransientError`（GitHub 502／503／504、逾時）指數 backoff；`PermanentError` 不重試 |
| I6 | usage limit → 暫停並寫 handover | `UsageLimitError` → `status=paused`、寫 handover 檔、persist、結束；resume 清除 |
| I7 | merge／terraform apply／db migration／破壞性 cleanup 需人類核准 | approval 綁定 head SHA（新 push 即失效）；runner 不執行 merge；`authorize_command()` 擋 `terraform apply`／`alembic upgrade` 等 |
| I8 | 可在任何時點被殺並安全 resume，不重複 push／留言／issue／retro | 副作用先記 intent（deterministic key）→ 執行 → 記 done；resume 時先對遠端 reconcile（remote head、hidden marker、retro 查詢） |

## State file

路徑：`.runtime/pr_autopilot/<repo>/<pr>.json`（原子寫入：tmp＋fsync＋`os.replace`；per-PR `flock`，
第二個 runner 直接拒絕）。主要欄位：`phase`、`round`、`status`、`head_sha`、`reviewers`（每輪每 voice 的
job 狀態）、`findings`、`ci_runs`（head SHA＋run IDs）、`evidence`（每 phase 的證據）、`effects`
（冪等 ledger）、`approvals`（含 head SHA）、`followup`、`pause`。損毀檔案一律報錯，不自動重置。
