## Context

PR #693（merge commit 0051b300）讓 agy 在企業版後端被組織 admin policy 擋下 shell 時，改用無 shell 模式重跑一次。實作集中在三處：

- pr-cycle-deep 的 `agy_isolate.py`：負責偵測、重跑、預算計算與 exit code 對應。
- R1 Stage 1 與 R2 的 wrapper（`agy-r1-stage1.sh`、`agy-r2.sh`）：在 timeout 檢查之前先處理 exit 3。

`agy-sandbox-permission-contract` spec 目前只規範個人版的權限模型，三個 requirement 都沒提到 admin policy。PR #693 的 review 另外找出兩個已實證、但延到 merge 後處理的缺口，記在 issue #695：

1. wrapper「先處理 exit 3」的順序沒有測試。mutation W1、W2 存活。
2. 「剩餘預算不足、沒有重跑」時回的 124 沒寫進兩支 wrapper 的 header 和 mob-code-review-only SKILL.md。

這個 change 讓 spec 追上已上線的行為，並補齊這兩個缺口。

## Goals / Non-Goals

**Goals:**

- spec 新增兩個 requirement，對已上線的 helper 與 wrapper 行為逐條描述，scenario 對應到現有的測試名稱。
- 補上 wrapper exit 3 先於 timeout 的行為測試，讓順序回歸會讓測試轉紅。
- 補齊預算不足回 124 的說明文件。

**Non-Goals:**

- 不改 `agy_isolate.py` 的行為。spec 是描述既有行為，不是重新設計。
- 不改既有三個 requirement 的內容。admin policy 是新增情境，用 ADDED 而不是 MODIFIED。
- 不處理 `probe-bypass-full-access` 在企業版後端會失敗的問題。要改成 `[SKIP]` 還是保留 `[FAIL]`，需要人類裁決，另案處理。
- 不更新 spec 的 Purpose 段落。delta spec 不能改既有 capability 的 Purpose，要另外處理。
- Stage 2（`agy-r1-stage2.sh`）在企業版後端的行為不在範圍內：沒有實跑證據，額度要約 130 小時後才 reset。

## Decisions

### 預算不足時沿用 exit 124，不改成 exit 1

issue #695 第 2 項列了兩個修法：一是補文件說明 124 也可能代表「預算不足、沒有重跑」，二是改回一般失敗碼 1，讓 124 只代表逾時。

採用第一個：保留 124，補文件。理由：

- 預算不足的根本原因是 `AGY_PRINT_TIMEOUT_SECS` 設得太小。從操作者的角度看，這就是一種時間不夠，124 傳達的「時間不夠」是正確的。
- helper 的 `[FAIL]` 訊息已經寫明「調高 AGY_PRINT_TIMEOUT_SECS」，診斷資訊完整。
- 改成 1 會改變已上線的行為，連帶要改 pr-cycle-deep SKILL.md 中已寫好的說明和現有測試。這超出「spec 追上行為」的範圍。

被否決：改回 exit 1。代價是 124 不帶 `print timeout after` 標記時，wrapper 會走一般失敗分支、不隔離輸出。這個不一致會由新增的 header 說明明確交代。

### wrapper 順序測試用 stub 取代 helper，而不是用真的 agy stand-in 拉長耗時

測試要讓兩個條件同時成立：helper 回 3，而且 wrapper 量到的耗時超過預算。

採用：在 `test_agy_scripts.py` 的副本 runtime 裡，把 `agy_isolate.py` 換成一個 stub，先 sleep 超過預算再 exit 3，並設 `AGY_PRINT_TIMEOUT_SECS=1`。

被否決：用現有的 agy stand-in 走完整條 helper 路徑。helper 會用剩餘預算計算 rerun timeout，很難穩定地讓「總耗時超過預算」與「helper 最後回 3」同時發生。stub 只依賴 wrapper 與 helper 之間的 exit code 介面，正好就是這個測試要守的介面。

### 用 ADDED 新增 requirement，不 MODIFIED 既有的 permission contract

既有的「Permission contract is behaviorally test-pinned」描述的是個人版行為，在個人版後端仍然完全成立。admin policy 是外部條件改變後的另一個情境，用 ADDED 可以保留原文、不重寫既有 scenario，archive 時也不會有遺漏內容的風險。

## Implementation Contract

**Behavior（實作完成後可觀察到的狀態）：**

- `openspec/specs/agy-sandbox-permission-contract/spec.md` 在 archive 後多出兩個 requirement：
  - 「Organization admin policy denial degrades to a bounded no-shell rerun」
  - 「Wrappers report admin-policy exit 3 before the timeout check」
- `test_agy_scripts.py` 新增一個行為測試，對 R1 Stage 1 與 R2 各跑一次，涵蓋 scenario `wrapper-exit-3-wins-over-timeout`。
- 兩支 wrapper 的 header 中，`退出碼` 那行的 124 項目補上：「或組織 admin policy 擋下後剩餘預算不足以重跑（未逾時、不隔離輸出；請調高 AGY_PRINT_TIMEOUT_SECS）」。
- mob-code-review-only SKILL.md 中說明 agy exit code 的段落補上同一句。

**Interface：**

- wrapper 與 helper 之間只透過 exit code 溝通（0、3、124、其他非零）。
- 新測試的 stub 實作這個介面：sleep 超過 1 秒後 exit 3，不輸出 review。

**Failure modes：**

- 新測試必須在 wrapper 的 exit 3 檢查被移除或永遠不成立時轉紅。驗證方式是 mutation：把兩支 wrapper 的 exit 3 條件各自改成永遠不成立的條件，分別跑一次，兩次都要轉紅。

**Acceptance criteria：**

- `spectra validate agy-admin-policy-spec-sync` 通過。
- `make ci` 全綠，包含新測試。
- mutation W1（r1）與 W2（r2）都被 KILLED。
- 改動 `plugins/` 下的已發布檔案後，六個 plugin 的版號 lockstep 升一個 patch。
- issue #695 在 PR body 以 `Closes #695` 關閉。

**Scope boundaries：**

- In scope：spec delta、wrapper 順序測試、wrapper header 與 mob-code-review-only SKILL.md 的 124 說明、plugin 版號。
- Out of scope：`agy_isolate.py` 的程式碼、probe script 的企業版行為、Stage 2、spec Purpose。

## Risks / Trade-offs

- [Risk] spec 寫的是 agy 1.5.25 的 log 字串，agy 升級後字串可能改變，spec 與實際行為就會脫節 → spec 只規範 helper 對這兩個標記的反應，標記常數本身以 `agy_isolate.py` 的 `verified: probe` 註解為準；agy 升級後依 rule 11 的「verified annotation」規則重驗。
- [Risk] stub 測試不經過真的 helper，假如 helper 自己把 exit 3 改寫掉，這個測試不會發現 → helper 的 exit 3 已由 `test_admin_policy_still_blocking_exits_3_without_third_call` 守住；兩個測試合起來才是完整的 wrapper 加 helper 契約。
- [Trade-off] 保留 124 的雙重語意，讀 exit code 的人要再看 stderr 才分得出是真的逾時還是預算不足 → header 與 SKILL.md 明寫兩種情況，helper 的 `[FAIL]` 訊息也寫明調高預算。
