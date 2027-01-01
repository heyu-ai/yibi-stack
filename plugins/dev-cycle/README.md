# dev-cycle

Claude Code plugin for the full development lifecycle: workspace setup, debugging, CI triage,
PR review, merge, and release hygiene.

## Prerequisites

`/newjob`, `/handover`, and `/handover-back` require the yibi-stack repository to be
cloned and `make install` to be run (`local_port_manager` and `tasks.mycelium` invoke
`python -m tasks.*`). Plugin install alone provides the runbooks and slash commands only.

```bash
git clone https://github.com/heyu-ai/yibi-stack && cd yibi-stack && make install
```

## Install

```bash
# Register marketplace (one-time)
claude plugin marketplace add heyu-ai/yibi-stack

# Install plugin
claude plugin install dev-cycle@yibi-stack
```

> **Upgrade note:** `pr-flow@yibi-stack` has been renamed to `dev-cycle@yibi-stack`. Run
> `claude plugin uninstall pr-flow@yibi-stack && claude plugin install dev-cycle@yibi-stack`.

## 合併前檢查

這項檢查是防手滑，不是防蓄意繞過。看得懂的寫法才比對版本；有合併跡象卻看不懂的一律請你確認。

Claude Code 的 Bash 工具執行 `gh pr merge` 或 `gh api` 的 REST 合併請求（含 `merge-async`）前，
dev-cycle 會用 `gh` 讀取 PR 留言與 review，找出最新可信的 `checkpoint-final`。
下列情況 hook 會請你確認：

- 審查版本之後有非文件變更（`CLAUDE.md`、`skills/`、`agents/`、`.github/` 等 agent 指令不算文件）。
- 審查版本之後的合併提交與自動合併結果不同，或本機缺少物件而無法比對（需要 git 2.38 以上）。
- 本機任一 worktree 的同一筆 PR 還沒到 Step 5c，或必修項目還沒通過複查。
- 同一個指令在合併前有 `git commit`、`git push`、`gh pr update-branch` 等動作。
- `--auto`、GraphQL 合併、分支合併 API，或指令內容無法判讀。
- 無法完成檢查。

pass 2 經 `human-review` 認證的版本不會再詢問。沒有可信紀錄且本機沒有未完成的審查時，只會提醒。
從基底分支帶入的提交不列入比對。

這項檢查需要 Python 3.9 以上和已登入的 `gh`。它只看 Bash 工具收到的指令，
**擋不到**寫進 script 檔再執行的合併（含 `bash x.sh` 這類包裝腳本）、別名、終端機或網頁上的操作，也不會鎖住 PR 版本。
可用 `--match-head-commit <SHA>` 指定確認過的版本。若自行維護 plugin，只要從
[`hooks/hooks.json`](hooks/hooks.json) 移除 `merge_gate_hook.py` 的註冊即可停用這項檢查。
若要停用整個 plugin，執行 `claude plugin disable dev-cycle@yibi-stack`。

## What you get

| Component | Description |
|-----------|-------------|
| `investigate` skill | 系統化除錯：先根因調查（五階段 + Iron Law）再修，然後交棒給 PR 生命週期。改寫自 garrytan/gstack（MIT），剝除 gstack 產品 plumbing。Scope Lock 階段可選用編輯範圍護欄（`freeze` scope-guard 為獨立 follow-up） |
| `ci-triage` skill | 快速定位 CI 失敗原因的通用診斷漏斗（Lint → Format → Type check → Tests），適用 Python、JavaScript、Go 等技術棧 |
| `pr-review-cycle` skill | 完整 PR 生命週期：PR 建立 → review → fix → CI → merge → archive |
| `pr-cycle-fast` skill | PR 生命週期快速版：Python state machine，1 reviewer，支援 resume |
| `pr-cycle-deep` skill | PR 生命週期深度版：mob review（Codex + Gemini）+ SDD amplifier-verifier |
| `pr-autopilot` skill | 可中斷、可恢復的 PR 全生命週期外層狀態機（13 個 phase）：狀態原子存檔，push／留言／建票／retro 恰好一次；merge、Terraform apply、DB migration、破壞性清理需人類核准；stdlib-only，可用於其他專案 |
| `mob-code-review-only` skill | Mob review 別人的 PR（只給建議、不修改）：共用 pr-cycle-deep 引擎，產出彙整建議貼回 PR，不改 code / 不 merge |
| `bump-version` skill | 語意化版本號遞增（semver），更新 CHANGELOG |
| `local-port-manager` skill | 本機 port 登記與衝突檢查，避免多服務 port 撞號 |
| `explain-to-pm` skill | 把技術決策、設計或 PR review 轉成 PM 看得懂的圖文 HTML，決策型附選項優缺點、推薦與取捨 |
| `verify-done` skill | 宣告完成前的端對端驗證：pre-commit、CI checks、Spectra amplifier、worktree 安全性 |
| `issue-triage` skill | GitHub Issue 定期盤點治理（唯讀優先）：逐 issue 研判 close / 前提已消失 / 更新範圍 / 整併 / 過期候選 / label / 優先排序，驗證前先固定 origin/main 基準 |
| `/newjob` command | 開始新工作前的 worktree-first 環境準備：偵測環境、建立隔離 worktree、push 安全驗證、複製 gitignored 開發檔案、透過 `local-port-manager` 預防多 worktree port 衝突、驗證環境就緒 |
| `/handover` command | 建立交班摘要，保存進度供下個 session 繼續 |
| `/handover-back` command | 從上次交班恢復工作狀態 |
| `/debug` command | 啟動結構化 debug session，引導逐步縮小問題範圍 |
| `/pr-review-cycle` command | 完整 PR 生命週期（含建立 PR → code review → merge） |
| `/pr-cycle-fast` command | PR 生命週期快速版（含 resume） |
| `/pr-cycle-deep` command | PR 生命週期深度版（mob review + SDD） |
| `/mob-code-review-only` command | Mob review 別人的 PR（只給建議、不修改） |
| `/clean-wt` command | 統一清理本地分支與 worktree（merged / gone / 無價值殘留）；預設只報告，`--apply` 才刪 |
| `/debug-to-pr` command | 從 debug session 結果產生 PR |
