# PR autopilot dry-run：以 PR #678 對照實際歷史

日期：2026-11-29　對象：`heyu-ai/yibi-stack` PR #678（merged 2026-11-27）

## 為什麼選 PR #678

要驗證的是「autopilot 規劃的行為」與「實際發生的事」差在哪裡，所以對象必須真的走過 pr-cycle-deep：

- 有兩則 `checkpoint-final` review 留言，標記 `review_round` 1 與 2，各自綁定被 review 的 head
  （`602f6879`、`bb37ef21`）——兩個不同的 head，且正好落在有界迴圈的兩輪之內。
- 6 個 commit；PR 建立後約 7 小時 50 分才由人類（`howie`）merge。
- merge 之後 43 秒建立了 follow-up issue #680。

## 做法

```bash
python3 plugins/dev-cycle/skills/pr-autopilot/scripts/autopilot.py dry-run --pr 678 --repo heyu-ai/yibi-stack
```

只用唯讀指令（`ReadOnlyShell` allow-list，任何寫入都會被拒絕）取得 PR 歷史，再讓**真正的 Runner**
在記憶體世界裡重走一遍：不 push、不留言、不建票、不寫 retro、不清理，也不會留下任何狀態檔。
為了讓流程往下走，核准一律是 `[assumed]`，報告中明寫不是真實核准。

## 第一次輸出是誤報（模型太粗，不是 PR 的問題）

第一版把「commit 數」當成「push 數」，所以 6 個 commit 被推論成「5 次修復 push」，報出：

- `bounded_rounds`：「第二輪仍有 blocking：停在 circuit breaker 等人類裁決」
- `push_count`：規劃 2 次 vs 實際 6 個 head

這兩條都不成立。真實證據（`checkpoint-final` 標記）顯示 review 只在 2 個 head 上跑過，完全在有界迴圈之內；
前 4 個 commit 是 review 之前的開發。修正方式是改用 review 證據推論，而不是調整 runner 讓報告好看：

- `parse_reviewed_heads` 從留言的 `checkpoint-final` 標記取出每一輪實際被 review 的 head；
  有證據就用它推論修復 push，沒有才退回 commit 數（並標為 `inferred`）。
- `review_vs_ci_order` 改成逐個「被 review 的 head」比對它自己的 CI 完成時間，而不是拿全部 CI 的最早時間。
- 每一條改動都先寫測試（`test_dry_run_evidence.py`、`test_dry_run_iteration.py`），並有成對的負樣本
  （沒有證據、head 被 force-push 洗掉時一律不報）。

## 最終結果

| 項目 | 規劃 | 實際 | 依據 |
| --- | --- | --- | --- |
| 路徑 | PREFLIGHT → PUSH → CI → REVIEW 1 → FIXES → CI → REVIEW 2 → CONVERGED → … → CLEANED | 兩輪 review，一次修復（`bb37ef21`），人類 merge | measured |
| push／留言 | 2 次 push、2 則 review summary | 2 則 summary 留言（與規劃相符）；push 次數無法得知 | measured／inferred |
| review 與 CI 的先後 | CI 先、review 後 | **一致**：兩輪的 CI 都在 review 留言之前跑完（`602f6879`：07:53 vs 08:17；`bb37ef21`：08:51 vs 09:15） | measured |
| merge | 人類核准後由人類執行，autopilot 只觀察 | 由人類 `howie` merge | measured |
| follow-up issue | 至多一張，首行 `來源：PR #N（merge commit SHA）` | #680，首行**逐字符合**這個格式，且 merge 後 43 秒建立 | measured |

### 與實際歷史不同的地方

| 差異 | 實際 | autopilot 會怎麼做 | 建議 |
| --- | --- | --- | --- |
| `retro` | PATH 上的 `mycelium retro search --pr-number 678 --json`，帶與不帶 `--project yibi-stack` 都回 `[]`（exit 0）：merge 後沒有寫 retro。查詢失敗時 dry-run 會改報 `retro_unverified`，不會把「查不到」當成「沒有」 | 卡在 `RETRO_WRITTEN` 直到 retro 存在 | **需要人類裁決**：autopilot 比現行流程嚴格。若 retro 該是選用，要加 `--skip-retro`；目前依指定的 phase 順序一律要求 |
| `pre_review_iteration` | PR 04:06 建立，第一輪 review 的 head 是 07:46 的第 4 個 commit：建 PR 之後、review 之前又推了 3 個 commit | PUSH 之後立刻進入 CI 與 review，不會等「建 PR 後還在改」 | 這類開發要在建 PR 之前（IMPLEMENT）做完，或由人類決定何時啟動 autopilot；這是使用方式的差異，不是 bug |
| `cleanup` | 本地分支 `fix/675-checkpoint-human-review` 仍在（`clean_wt.sh` 報告把它列為 SAFE，僅本地） | 在 CLEANED 請求 `destructive_cleanup` 核准後只刪這個分支 | 從 worktree 內呼叫時它是 KEEP（呼叫端所在分支），要從主 repo 目錄清理 |

### 無法驗證的部分

- `approvals_unverifiable`：PR 資料看不出人類是否在 merge 前確認過 Review Contract，也看不出 `ship` 的原話；
  dry-run 只能假設核准。
- push 次數：commit 不等於 push，只能近似。
- follow-up issue 的內容：dry-run 無法預測 deferred findings，所以規劃的 issue 數是 0；
  能驗證的只有「實際 issue 的首行格式能被 autopilot 的 probe 認出」。

## 這次 dry-run 沒有發現什麼

沒有發現 autopilot 的規劃會做出與歷史**相反**的事（例如替人 merge、在 head 已變動時推送、或在
reviewer 未回報時彙整）。報告中的差異都是「autopilot 更嚴格」或「使用方式不同」。
