# 讓其他專案使用 PR Autopilot

結論：**可以**。引擎本身不依賴本 repo；要注意的是它**編排**的元件來自兩個 plugin 與本 repo 的
`commands/`，以及哪些 adapter 是本 repo 專屬。

## 為什麼引擎可以直接搬

- 純標準函式庫（Python 3.11+）；不 import `tasks/`、不依賴 pydantic、click 或任何第三方套件。
  這正是不擴充 `tasks/pr_orchestrator` 的原因：`tasks/` 不隨 plugin 出貨。
- 套件放在 `skills/pr-autopilot/scripts/pr_autopilot/`，入口 `scripts/autopilot.py` 以
  `realpath` 自我定位，不論從哪個目錄或 symlink 呼叫都能 import 同目錄的套件。
- 狀態檔放在目標專案的 git common dir，不污染專案工作樹，也不需要 `.gitignore`。

## 跨 plugin 依賴

| autopilot 編排的對象 | 所在 plugin | 其他專案要怎麼取得 |
| --- | --- | --- |
| `pr-cycle-deep`（mob review 的 lead 步驟與 `review_checkpoint.py`） | `dev-cycle` | 與 autopilot 同一個 plugin，自動具備 |
| `clean-wt`（`commands/scripts/clean_wt.sh`） | yibi-stack repo 根目錄的 `commands/` | **不隨 plugin 出貨**：在 yibi-stack 執行 `make install` 後位於預設路徑 `~/.claude/commands/scripts/clean_wt.sh`，或以 `--clean-wt-script` 指定；腳本不存在時 `CLEANED` 停在 `blocked: fatal_error` |
| `pr-retrospective`（retro 的 agent 工作） | **`growth`** | 另外安裝 `growth@yibi-stack`；沒有時 retro 這個 phase 會停在 `waiting_agent`／`retro_unavailable` |
| `mycelium` CLI（retro 查詢與 handover） | 本 repo `tasks/mycelium` 的安裝版 | 需要在 PATH；沒有就 `retro_unavailable`（**不會**當作「沒有 retro」），handover 退回只寫檔 |

決定：autopilot 放在 `dev-cycle`（與 pr-cycle-deep、clean-wt 同處），而不是獨立 plugin。
若將來要獨立發行：把 `skills/pr-autopilot/` 整個搬出去、在 `plugin.json` 加上對 `dev-cycle`
與 `growth` 的相依說明即可，不需要改程式。

## 本 repo 專屬、其他專案需要自備或替換的 adapter

| adapter | 專屬在哪裡 | 其他專案怎麼辦 |
| --- | --- | --- |
| `MyceliumRetroStore`、`FileHandover` 的 mycelium 通道 | 依賴 mycelium | 換成自己的 retro 儲存（實作 `RetroStore.find`），handover 本來就先寫檔 |
| `CleanWtCleaner` | 依賴 `clean_wt.sh` 的輸出格式 | 輸出格式變動時 `report()` 會因找不到 SAFE 區段而 `CleanupError`，不會悄悄回傳空報告 |
| `CommandReviewers` | 沒有內建任何 reviewer 指令 | `--reviewer-cmd VOICE=COMMAND` 自備；pr-cycle-deep 的 codex／agy 腳本需要 lead 先備妥 `$REVIEW_DIR` 輸入 |
| 核准流程（`approve` 不可 allow-list） | 靠使用者的權限設定 | 每個專案要自己確認 `approve` 沒被加進 allow-list |
| `ManualMerger` 預設 | 對應 `protect-push` hook | 沒有這類 hook 的專案可用 `--merge-mode auto`，仍需 merge 核准 |

## 已知限制

- POSIX 專用：鎖用 `fcntl.flock`，reviewer 子行程用 `start_new_session`。
- `GuardedShell` 是「認得的危險形態擋下」，不是沙箱；它擋不住刻意的 `eval`／alias 混淆。
- 核准的防線是流程（不可 allow-list、附人類原話、只核准被請求的 payload），不是密碼學：
  能呼叫 CLI 的 agent 在技術上仍能寫入核准。
