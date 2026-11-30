# pr_autopilot — Developer Reference

## Module Purpose

可中斷、可 resume 的 PR 生命週期 runner：把 pr-cycle-deep、pr-retrospective、clean-wt 串成
13 個 phase 的狀態機（PREFLIGHT → … → CLEANED）。狀態機、現行流程對照與不變式見
[`docs/pr-autopilot-state-machine.md`](../../docs/pr-autopilot-state-machine.md)。

與 `tasks/pr_orchestrator/`（pr-cycle-fast 使用）是 sibling，互不依賴；刻意不改它的 `PRState`。

## Entry Point

```bash
uv run python -m tasks.pr_autopilot <command> [options]
```

| Command | 說明 |
|---------|------|
| `start --pr N [--adopt] [--voices a,b]` | 建立 state；`--adopt` 略過 IMPLEMENT；`--voices` 是 detect_voices 的結果 |
| `run --pr N` / `resume --pr N` | 推進到下一個等待點（重跑安全） |
| `status --pr N` | 顯示 state |
| `approve --pr N --gate G` | 人類核准（merge／terraform_apply／db_migration／cleanup），綁 head SHA |
| `waive-reviewer --pr N --voice V` | 人類放棄等待遺失結果的 reviewer |
| `accept-head --pr N` | `stale_head` 後人類接受遠端新 head |
| `authorize --pr N --command C` | 指令 gate（terraform apply／DB migration），exit 3 = 需核准 |
| `report-job --key K --status done` | agent 完成 job 後回報 |
| `dry-run --pr N` | 唯讀：用已 merge PR 的歷史重播並比對 |

`run` exit code：0 完成、10 等待外部事件、11 需要人類、75 usage limit 暫停（已寫 handover）、1 錯誤。

## 架構

- `runner.py`：`Autopilot.step` 每次重讀外部世界、至多推進一個 phase、persist。
- `gateway.py`：所有外部副作用的 Protocol；只有 `find_*`／`create_*` 原語，**冪等由 runner 組合**。
- `gh_gateway.py`：真實實作（gh／git／檔案型 job）。`create_followup` 的 `gh pr create` 未對真實 GitHub 演練。
- `replay.py`：dry-run 用的唯讀 Gateway ＋ 與歷史的比對。
- `store.py`：原子寫入（tmp＋fsync＋`os.replace`）、per-PR `flock`、損毀即報錯不重置。
- `guard.py`：指令分級（含 `env`／`sudo`／`bash -c` wrapper）。

## Job 模型

LLM 工作（IMPLEMENT、reviewer、fix、retro）不是 runner 呼叫的，而是檔案型 job：
`dispatch_job` 寫 `spec.json` 與 `INSTRUCTIONS.md`；agent 完成後 `report-job` 寫 `result.json`。

## Test IDs

`PAUTO-ST-NNN`（情境／不變式）、`PAUTO-FI-NNN`（fault injection）、`PAUTO-VL-NNN`（分類／驗證）。
fake 與 helper 在 `tests/fakes.py`、`tests/helpers.py`（專案規範不用 conftest）。

## 已知限制

- 核准的「人類本人」只靠 TTY／`--yes` 約定，agent 在技術上仍能執行 `approve --yes`；規範上不得代按
  （rule 15）。若需硬性防護，需另掛 PreToolUse hook。
- `authorize` 的指令分級是偏保守的啟發式，不是 shell 解析器（引號／反斜線／變數展開／brace 一律
  fail closed，會有少量誤判）；heredoc 內容、經 `xargs` 或檔案餵入的指令不在涵蓋範圍。硬性防線
  需靠 PreToolUse hook 或 allow-list。
- check 只讀 check-runs，不含 legacy commit status。
- `find_issue` 掃最近 200 張 issue 的 body marker，超過會漏判。
