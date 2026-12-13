---
name: pr-autopilot
type: exec
scope: global
description: >
  可中斷、可恢復的 PR 全生命週期 autopilot（外層狀態機）：PREFLIGHT → 實作 → push → CI → 多輪
  mob review → 修復 → 人類核准 merge → retro → follow-up issue → 清理。狀態原子存檔，行程被殺掉後
  安全接續，push／開 PR／留言／建票／retro 恰好一次；merge、Terraform apply、DB migration、
  破壞性清理一律要人類核准。要把整條 PR 生命週期「可中斷續跑、不重複動作」地推進時使用。
  小型 PR 或 agent 照 runbook 驅動的快速 lifecycle 請改用 `/pr-cycle-fast`；只要由 lead 逐步
  驅動 mob review 請改用 `/pr-cycle-deep`；只想 review 別人的 PR 請改用 `/mob-code-review-only`；
  merge 後單純寫回顧請改用 `/pr-retro`；只清理分支與 worktree 請改用 `/clean-wt`。
  觸發情境：「PR autopilot」「autopilot run」「PR 流程被中斷要接續」「PR 狀態機 resume」
  「PR 全流程不要重複 push／留言／建票」「撞到額度後接著跑 PR 流程」
---

# PR Autopilot — 可中斷、可恢復的 PR 外層狀態機

把 `pr-cycle-deep`（review）、`pr-retrospective`（retro）、`clean-wt`（清理）串成**一個**可恢復的
流程：13 個 phase，狀態存在 git common dir，每個外部副作用 write-ahead 並對遠端 probe。

> 完整的狀態機、轉移表、invariant 與「與現行流程的差異」見
> [references/state-machine.md](references/state-machine.md)。跨專案使用與 plugin 依賴見
> [references/portability.md](references/portability.md)。

## 它不是什麼

| 元件 | 關係 |
| --- | --- |
| `pr-cycle-deep` 的 `review_checkpoint.py` | **內層**：管單一 PR 的 mob review 步驟。autopilot 不寫它的 state，只在外層決定「現在該做哪個 phase」 |
| `/pr-cycle-fast`（`tasks/pr_orchestrator`） | agent 照 runbook 驅動的 ledger，**不執行副作用**；autopilot 是會自己執行副作用的決定性 runner，兩者並存，互不共用程式碼 |

## 設計不變式（每條都有測試守著）

1. 還有 reviewer 未回報（含「回報成功但結果檔不存在」）時，**不彙整、不貼 summary**；逾時不自動降級，改等人類。
2. checks 尚未註冊前**不判 CI 失敗**；且 check 名稱集合要穩定一段時間才算綠（防止晚到的 workflow 被漏掉）。CI 結論一律綁 head SHA。
3. 每次 push 與 merge 前 re-fetch PR：head 被動過就停（`stale_head`），不採信新 head。
4. review 期間 PR 被 merge：不推任何東西；未推送的修復從**剛 fetch 的 `origin/<base>`** 另開新 PR（只搬修復差異）。
5. GitHub 暫時性錯誤（502／503／504 等）指數退避；**非冪等寫入重試前先 probe**（504 時寫入可能已落地）。
6. 撞到額度上限：暫停並寫 handover，不重試、不丟狀態。
7. merge 與破壞性清理由 runner 請求人類核准；核准綁 kind＋head SHA＋payload，head 變動即失效。
   PR 觸及 Terraform 或 DB migration 檔案時，merge 核准之前另需 `terraform_apply`／`db_migration`
   核准；這兩類動作 **autopilot 自己不執行**（見「核准種類」）。

## 前置

```bash
python3 --version
```

需要 `python3`（3.11+）、`git`、`gh`（已登入）。retro 查詢需要 PATH 中的 `mycelium`。套件只用標準函式庫。

以**本次實際載入的 skill 目錄**定位腳本：`${CLAUDE_SKILL_DIR}`。若執行器沒有展開，從載入訊息的
Skill directory 取得絕對路徑，直接代入下面每個命令；取不到就 `[FAIL]` 並重新載入 skill。

## 執行

在要處理的 PR 分支（通常是 worktree）內執行；每次呼叫都是「接續」，不需要記得上次做到哪：

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/autopilot.py" run --branch "$BRANCH" --reviewer-cmd "claude=<指令>" --reviewer-cmd "codex=<指令>"
```

stdout 最後一行是一個 JSON object（`phase`、`status`、`pause`、`state_file`…），依退出碼處理：

| 退出碼 | status | 意義 | 你要做什麼 |
| ---: | --- | --- | --- |
| `0` | `done` | 整條流程完成 | 回報結果 |
| `10` | `waiting_human` | 需要人類（核准、裁決、手動 merge） | 把 `pause.detail` 與 `pause.request` 原樣呈現給人類，**等人類明確回覆**；見下節 |
| `11` | `waiting_agent` | 需要 LLM 判斷的工作（實作、修復、彙整、retro） | 讀 `<state_dir>/agent-work/` 下對應的 `.md`，完成後寫 `.result.json`，再執行一次 `run` |
| `12` | `waiting_external` | 在等 CI、reviewer，或 `--merge-mode auto` 送出後等 PR 變成 `MERGED`（輪詢預算用完） | 稍後再執行 `run`（可搭配 `/loop`） |
| `13` | `blocked` | 需要排除的問題（`pause.reason`） | 回報原因，不要自行繞過；見 FAQ |
| `14` | `abandoned` | 已認領的 PR 被關閉，或人類裁決 redesign | 停止 |
| `75` | `paused_usage_limit` | 撞到額度上限，handover 已寫 | 額度恢復後再執行 `run` |
| `2` | — | 參數、鎖、狀態檔損毀或非預期錯誤（stdout 仍是一行 JSON，traceback 在 stderr） | 回報 `error`，**不得**刪除或改寫狀態檔 |

`run` 不會在行程裡干等：輪詢預算（`--poll-budget`，預設 90 秒）用完就回傳 `12`。預設刻意低於 Bash 工具
預設 120 秒的 timeout；調高預算時要同時調高工具的 timeout，否則會被工具砍掉、拿不到 JSON 與退出碼。

第一次 `run` 給的設定（`--reviewer-cmd`、`--pr-body-file`、`--pr-title`、`--voices`、`--merge-mode`、
`--base`、`--required-check`、`--deferred-label`）會存進狀態檔，**之後只要 `run --branch <分支> --repo <owner/name>`
就能接續**（handover 印的就是這條）。這次明確給的旗標會覆蓋已存的值；`--pr-body-file` 改變會讓
`review_contract` 的核准失效（綁的是 body 的雜湊），這是刻意的。`--poll-*`、`--clean-wt-script` 屬於執行環境，不存。

### 無人值守時

`run` 沒有唯讀模式：它依目前 phase 執行寫入（push、開 PR、貼留言與 label、建 issue、建 follow-up
分支與 PR；有對應核准時 `--merge-mode auto` 會 merge、清理會刪分支與 worktree）。只有任務明確要求
推進這條流程時，排程或背景工作才可呼叫 `run`；只想看現況用唯讀的 `status`（只讀狀態檔）或
`dry-run`（唯讀查詢）。遇到 `10` 一律停下回報（runner 只在撞到額度時寫 handover），
不得自行產生任何核准。

## 人類的決定（不可 allow-list）

下列指令是「人類說了算」的入口。**不要把它們加進 allow-list**，讓每次呼叫都經過人類確認；
`--statement` 必須是人類的原話，不是你的摘要。

| 情境（`pause.reason`／`kind`） | 指令 |
| --- | --- |
| `approval_required`／任一 kind | `autopilot.py approve --branch "$BRANCH" --kind <kind> --statement "<人類原話>"` |
| merge 核准 | 同上，另加 `--extra version_bump=none\|patch\|minor\|major`（必填，沿用 pre-merge version bump 確認）。先在 PR checkout 跑 `python3 ~/.agents/skills/pr-cycle-deep/scripts/detect_version_mode.py --rev <merge 核准綁定的 head SHA>`（`pause.request` 裡的 head）。只有 exit 0、stdout 為 `skip`（版號檔全是 `0.0.0`、部署時推導）且 stderr 第一行 `evaluated:` 等於該 head 時，才可不另外詢問升版：先確認 PR 標題的 conventional type 正確（部署時依它推導版號），並告知人類 `version bump skipped` 與偵測器 stderr 的每一行，再填 `none`。印出 `ask`、任何非 0 exit（附上完整 stderr）或 SHA 不符時，照舊請人類決定 |
| `awaiting_manual_merge` | 人類在**主 repo 目錄**執行 `pause.detail` 印出的 `! gh pr merge …`，之後再 `run`（autopilot 只觀察，不執行 merge） |
| `stale_head` | 人類看過遠端新 commit 並整合後：`autopilot.py accept-head --branch "$BRANCH" --statement "<原話>"`。本輪已審過時不會重派 reviewer，改要求 `human_review`；等手動 merge 時發生的也會退回重驗 CI |
| `reviewer_outstanding` | `autopilot.py mark-unavailable --branch "$BRANCH" --voice <v> --round <n> --reason "<原因>"`，原因會揭露在 review summary。只接受 `pause.request` 列出的聲部與輪次，其他一律回錯誤 |
| `circuit_breaker` | `autopilot.py rule --branch "$BRANCH" --choice false_positive\|continue_fixing\|redesign --statement "<原話>"`。只有停在這個狀態時接受；裁決綁定當時的 head 與 findings，任一改變就要重新裁決 |

`approve` 只接受「runner 此刻請求的那個 kind」，並且只核准它請求的 payload；請求之外的核准會被拒絕。

## 核准種類

| kind | 何時請求 | 綁定 |
| --- | --- | --- |
| `review_contract` | PUSH 之前（含既有 PR） | PR body 的 sha256 |
| `human_review` | 第二輪之後的修正 head（沒有第三輪可審），或 `accept-head` 之後本輪已審過 | head＋`reviewed_head..head`；沒有可沿用的已審 head 時為 `origin/<base>..head` |
| `merge` | MERGE_APPROVAL | head＋CI run id＋基礎設施改動清單 |
| `terraform_apply`／`db_migration` | MERGE_APPROVAL 時 PR 觸及 Terraform（`.tf`、`.tfvars`、`.tf.json`、`.tfvars.json`）／migration 檔案；在 `merge` 之前逐一請求。核准的意義是「知道 merge 後需要這個動作並同意」，autopilot 不執行它 | head＋基礎設施改動清單 |
| `destructive_cleanup` | CLEANED，只請求「此 PR 的分支」 | head＋分支名、清理會移除的 worktree 路徑與其中每一個 ignored 檔案；清單改變就要重新核准，讀不到清單則停在 blocked |

`guard.GuardedShell` 是供「要執行任意指令的呼叫端」使用的守衛函式庫（認得 Terraform、migration、
強制推送、推到 base 分支等並拒絕）。**目前沒有任何呼叫端接線**，它只是備好的元件，不是已生效的防線。

## 與子流程的銜接

- **mob review**：reviewer 以 `--reviewer-cmd VOICE=COMMAND` 注入；指令從環境變數讀脈絡
  （`PR_AUTOPILOT_RESULT`／`_VOICE`／`_ROUND`／`_HEAD`），exit 0 且結果檔非空才算有結果。
  pr-cycle-deep 的 Step 1.5–1.7（前置檢查、事實掃描、red-first）與 prompt 準備**仍由 lead 在
  派出 reviewer 之前完成**；autopilot 不重新實作它們。
- **review 阻擋 check**：名稱剛好是 `Review Gate` 的 CI check 不參與 autopilot 的 CI 判定（紅燈不派修、pending 不等待），擋 merge 交給 branch protection。名稱固定，CLI 無法調整；其他名稱的阻擋 check 仍會被當成一般 check。
- **review label**：PUSH 時貼 `review-in-progress`；merge 核准通過、印出 merge 指令（或自動 merge）之前
  撤掉，之後偵測到 head 變動就貼回。autopilot 只貼撤這一個 label。
- **retro**：先 `mycelium retro search --pr-number`，已存在就不重寫；否則交 agent 走 `/pr-retro`
  （需要人類校準），完成後讀回確認。`lessons add` 無條件 INSERT、`--park` 不可重試，所以 retro
  **不會被自動重做**。
- **清理**：只走 `clean_wt.sh`，並一律 `--apply --only <核准名單>`；呼叫端所在分支與被 lock 的
  worktree 是 KEEP，會以「請從主 repo 目錄執行 /clean-wt」收尾，不會重試。
- **不納入**：Spectra archive 與 Jira sync（pr-cycle-deep Step 11）。

### 驗證狀態（請如實看待）

- 已驗證：引擎、狀態持久化、崩潰接續、adapter 對真實 gh／git 輸出的解析、production 路徑的 resume，以及
  對一個真實 merged PR 的唯讀 dry-run（見 `docs/research/2026-11-29-pr-autopilot-dry-run-pr-678.md`）。
- **尚未驗證**：沒有任何一行程式碼呼叫 pr-cycle-deep 的腳本或 `review_checkpoint.py`，reviewer 完全靠
  `--reviewer-cmd` 自備；**從未對一個活的 PR 端到端跑過**。usage limit 與 GitHub 暫時性錯誤的偵測字串
  屬假設（見 `references/state-machine.md` §7）。

## dry-run：用真實歷史驗證規劃

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/autopilot.py" dry-run --pr 678 --repo heyu-ai/yibi-stack
```

只用唯讀指令（allow-list 強制，任何寫入都會被拒絕）重播一個**已 merge**的 PR，輸出規劃路徑與
「與實際歷史的差異」。核准一律是 `[assumed]`，不是真實核准；模擬用的狀態檔只寫在 `--work-dir`（預設是新的系統暫存目錄），
不碰正式的狀態目錄。

## FAQ

| 問題 | 處理 |
| --- | --- |
| `blocked: wrong_branch` | 目前 checkout 不是這個流程的分支（或在 base 分支上）。切到該分支（follow-up 子 PR 要切到 `followup/pr-<N>-fixes`）後再 `run`；merge 之後的 phase 不受限 |
| `blocked: stale_head` | 有人在 review／修復期間推了新 commit。把它整合進本地並看過後，才 `accept-head`；不要重新綁定 head 來繞過。`pause.detail` 若寫 review label 貼回失敗，PR 可能沒有被擋住 merge：之後的 `run` 會再試，期間可手動貼上 |
| `blocked: ci_never_registered` | 超過期限都沒有任何 check（這不是 CI 失敗）。確認 workflow 有被觸發；不要派人去「修 CI」 |
| `blocked: retries_exhausted` | 暫時性錯誤重試用盡。確認 GitHub 狀態後再 `run`，已落地的寫入會被 probe 認出，不會重複 |
| `blocked: followup_conflict` | merge 之後 base 分支又改到同一處，修復差異無法乾淨套用，或本機已有不是本次產生的同名 `followup/` 分支；需要人類手動整合或改名 |
| `blocked: followup_source_unverified` | PR 已 merge、修復回報完成，但本機 PR 分支上找不到修復 commit。（修復回報完成、本機分支是已推送 head 的後代、且包含在被 merge 的 head 裡，視為已併入，不會停在這裡。rebase 後才 merge 時分支已不是後代，runner 分不出修復在不在裡面，仍會停下：請人類確認，已併入的修復在下述 `ok: false` 路徑仍會列進 issue，需手動勾銷。）用 `git branch -f <分支> <sha>`（查 reflog）指回後再 `run`；確實沒有修復就把該 fix 結果檔改為 `ok: false` 後再 `run`（findings 併入 follow-up issue，即使部分 commit 已併入也一樣；分支上若有未推送的 commit 也不搬，SHA 記在 evidence 的 `abandoned_commit`） |
| `blocked: invalid_data` | agent 結果檔格式不符（非 UTF-8、非合法 JSON，或 `blocking`／`deferred` 不是字串陣列）。修正結果檔後再 `run` |
| `blocked: fatal_error` | 指令或環境錯誤（gh／git 失敗、gh 輸出格式不符、detached HEAD、檔案讀寫失敗等），看 `pause.detail`；排除後再 `run` |
| `blocked: ci_fix_limit` | CI 自動派修已達上限（`max_ci_fixes`，固定預設 3，CLI 目前無法調整）。人類修好並推送後，先 `run` 一次（會回 `stale_head`），再 `accept-head`，然後 `run` |
| `waiting_human: no_successful_voice` | 所有聲部都失敗或不可用。排除原因（看 `<state_dir>/jobs/<job>/stdout.log`，重派時會覆寫）後再 `run`，失敗的聲部會重派；人類以 `mark-unavailable` 宣告的聲部不重派 |
| `blocked: cleanup_failed` | `pause.detail` 是 `clean_wt.sh` 的錯誤。排除原因後再 `run` 會重新執行清理；清理清單若已改變，需要重新核准 |
| `blocked: retro_unavailable` | 查不到 retro 是否存在（例如 `mycelium` 不在 PATH）；**不可**當作「沒有 retro」 |
| 狀態檔在哪 | `<git-common-dir>/pr-autopilot/<owner>__<repo>/`。沒帶 `--pr` 建立的是 `branch-<slug>.json`（PR 建立後沿用原檔名）；帶 `--pr` 建立的與 follow-up 子 PR 是 `pr-<N>.json`。清理 worktree 不會刪到它 |
| 想從頭來過 | 不要刪狀態檔；用 `status` 看現況。確實要重置請讓人類手動處理 |
| 為什麼 merge 預設只印指令 | runner 的 subprocess 不經過 PreToolUse hook，由它 merge 會繞過 `protect-push`。`--merge-mode auto` 才會用 `gh pr merge --match-head-commit`，且仍需 merge 核准 |
