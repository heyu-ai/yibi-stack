## Why

PR #693 讓 `agy_isolate.py` 在企業版後端被組織 admin policy 擋下 shell 時，改用無 shell 模式重跑一次，並定義了 exit 3 契約。但 `agy-sandbox-permission-contract` spec 仍只描述個人版的權限模型：spec 寫「R1／R2 使用 permission-bypass 旗標以允許 `command` 探索」，沒有說明 admin policy 可以覆寫這個旗標、helper 這時該怎麼做，也沒有規範 exit 3 與 124 的語意。spec 與已上線的行為不一致時，下一個改 helper 的人沒有契約可以對照，PR #693 review 留下的兩個缺口（issue #695）也正好落在這個契約的邊界上。

## What Changes

- 在 `agy-sandbox-permission-contract` 新增一個 requirement，規範企業版 admin policy 情境：
  - 只有 agy log 同時出現 admin policy 覆寫標記與 soft-deny 標記、且第一次呼叫非零退出時，才以「無 shell、只讀 snapshot 根目錄內檔案」的 guard 重跑恰好一次。
  - 重跑只用從 helper 啟動起算的剩餘預算（無條件進位並預留 margin）；剩餘不足時不重跑，回 124。
  - 重跑仍被 policy 擋下時回 exit 3，且沒有第三次呼叫；agy 原生的 exit 3 一律改報為 1，讓 exit 3 只有一個成因。
  - 只有 soft-deny、沒有 admin policy 證據時，不重跑也不宣稱是 policy 造成的。
  - 沒有 admin policy 簽章時（個人版），呼叫參數與流程不變。
- 同一個 requirement 規範 wrapper（`agy-r1-stage1.sh`、`agy-r2.sh`）收到 exit 3 時，必須在 timeout 檢查之前處理，直接標 unavailable，不隔離成 timeout-partial。補上「helper exit 3 且耗時超過預算」的行為測試，關閉 issue #695 第 1 項。
- 兩支 wrapper 的 header 與 mob-code-review-only SKILL.md 補上「admin policy 擋下後剩餘預算不足以重跑」也會回 124 的說明，關閉 issue #695 第 2 項。

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `agy-sandbox-permission-contract`: 新增企業版 admin policy 情境的 requirement（偵測條件、無 shell 重跑、預算、exit 3／124／1 的語意、wrapper 處理順序）。

## Impact

- Affected specs: `agy-sandbox-permission-contract`
- Affected code:
  - Modified: openspec/specs/agy-sandbox-permission-contract/spec.md（archive 時由 delta 合併）
  - Modified: plugins/dev-cycle/skills/pr-cycle-deep/scripts/agy-r1-stage1.sh
  - Modified: plugins/dev-cycle/skills/pr-cycle-deep/scripts/agy-r2.sh
  - Modified: plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_agy_scripts.py
  - Modified: plugins/dev-cycle/skills/mob-code-review-only/SKILL.md
  - Modified: 六個 plugin 的 package.json 與 .claude-plugin/plugin.json（版號 lockstep 升版）
