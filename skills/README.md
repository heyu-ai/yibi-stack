# Skills 索引

此目錄為 agent 執行介面層。每個 skill 對應一個日常工作任務或方法論，包含完整的 SKILL.md runbook。

## Scope 說明

每個 skill 的 SKILL.md frontmatter 有 `scope` 欄位：

| scope | 意義 | 安裝方式 |
|-------|------|---------|
| `global` | 跨專案可用（方法論 / 通用工具）| `make install`（預設） |
| `project` | 本 repo 限定（需要 `tasks/` Python 實作）| `make install-project` |

`make install-all` = `build-tools` + `install` + `install-project` + `install-handover-hooks` + `install-scheduler` + `patch-pr-review-agents`（新環境一次到位）。

## Plugin Pack 安裝

Global skill 已依主題分組為 plugin pack，可透過 Claude Code marketplace 選擇性安裝：

```bash
claude plugin marketplace add heyu-ai/yibi-stack  # 一次性註冊

claude plugin install growth@yibi-stack          # mycelium + learn + PR 回顧/審計 + CLAUDE.md 精簡
claude plugin install dev-cycle@yibi-stack       # PR 全流程 + newjob/handover + port/debug + ci-triage + explain-to-pm
claude plugin install sdd@yibi-stack             # spectra-amplifier + figma-design-sync + /sdd:setup
claude plugin install harness@yibi-stack        # harness-eval + harness-weekly-review + bash hygiene + protect-push + fleet-usage-guard + plugin maintenance
claude plugin install 3rd-tools@yibi-stack       # codex-review + codex-consult + codex-cli + agy-review + agy-consult + verify-gemini-models
claude plugin install methodology@yibi-stack     # event-storming + problem-frames + qa-test-design
```

---

## 可用 Skills

### 全域 Skill（`scope: global`，任何專案可用）

#### 可執行 / 工具型

| Skill | 類型 | 住址 | 描述 | SKILL.md |
|-------|------|------|------|----------|
| `protect-push` | tool | [plugins/harness/](../plugins/harness/README.md) | 安裝 Claude Code PreToolUse hook，防止 worktree branch 的 git push 直推 origin/main | [protect-push/SKILL.md](protect-push/SKILL.md) |
| `plugin-migration-check` | exec | [plugins/harness/](../plugins/harness/README.md) | 偵測本機已安裝的 yibi-stack plugin 中，有哪些 pack 已改名／合併／拆分／移除但尚未跟著遷移，印出精確的 uninstall/install 修復指令；也會提示 pack 內被刪除的 skill 與替代做法，並找出指向已刪除 skill 的殘留 symlink | [plugin-migration-check/SKILL.md](plugin-migration-check/SKILL.md) |
| `plugin-cache-prune` | exec | [plugins/harness/](../plugins/harness/README.md) | 掃描 `~/.claude/plugins/cache/` 下所有 marketplace，找出未被 `installed_plugins.json` 參照的舊版本目錄並回報可回收空間，經確認後可實際刪除 | [plugin-cache-prune/SKILL.md](plugin-cache-prune/SKILL.md) |
| `fleet-usage-guard` | exec | [plugins/harness/](../plugins/harness/README.md) | 依 `(message.id, requestId)` 去重本機 transcript，以 API list price 估算 fleet 的 USD/hour；超過使用者設定閾值或額度接近上限時廣播原因明確的停手訊息 | [fleet-usage-guard/SKILL.md](fleet-usage-guard/SKILL.md) |
| `harness-weekly-review` | exec | [plugins/harness/](../plugins/harness/README.md) | 每週 harness 盤點與復盤：以 hook-events 紀錄、transcript、CI failed step 與 rules 必載字元量測 rule／hook／gate 的觸發率、錯誤率與耗時，列出可改成機械 gate 的 rule、該退役或修正的 hook／gate，與上週快照比對形成閉環；可選擇寫入 Mycelium 與 Hindsight | [harness-weekly-review/SKILL.md](harness-weekly-review/SKILL.md) |
| `bash-hygiene-audit` | exec | [tasks/bash_hygiene_audit/](../tasks/bash_hygiene_audit/) | bash-hygiene hook audit log 管理：啟用/停用記錄、查看近期 hook 攔截事件、統計違規比例與熱點 pattern | [bash-hygiene-audit/SKILL.md](bash-hygiene-audit/SKILL.md) |
| `harness-eval` | exec | [plugins/harness/](../plugins/harness/README.md) | Claude Code harness 就緒度評量：11 維度（D1–D11）滿分 123，PASS/WARN/FAIL 清單，優先改善 TODO。涵蓋 CLAUDE.md / hooks / settings / skills / testing / git / rules / security / subagents / codebase-navigation / token-economy | [harness-eval/SKILL.md](harness-eval/SKILL.md) |
| `explain-to-pm` | tool | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | 把技術決策、設計或 PR review 轉成 PM 看得懂的圖文 HTML：白話用語、生活類比、使用者情境與 SVG 圖解；需要決策時列出 2–4 個選項的優缺點、成本、風險，並寫出推薦與取捨。發布前先確認不含憑證、內部網址等敏感內容 | [explain-to-pm/SKILL.md](explain-to-pm/SKILL.md) |
| `investigate` | tool | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | 系統化除錯：先根因調查（五階段 + Iron Law：沒找到根因不准修）再修，然後交棒給 PR 生命週期。改寫自 garrytan/gstack（MIT），剝除 gstack 產品 plumbing；Scope Lock 呼叫 `freeze` 鎖範圍 | [investigate/SKILL.md](investigate/SKILL.md) |
| `claude-md-prune` | tool | [plugins/growth/](../plugins/growth/README.md) | 審查並精簡 CLAUDE.md：把累積的 gotcha 路由到對應的 `.claude/rules/` 子檔，刪除過期或重複內容，維持 CLAUDE.md 在 Anthropic 建議的 200 行軟上限內 | [claude-md-prune/SKILL.md](claude-md-prune/SKILL.md) |
| `codex-review` | tool | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | OpenAI Codex CLI 對當前 branch diff 做 code review（含 `[P1]` pass/fail gate）或 challenge 對抗模式找 bug；改用 `codex exec` + stdin packet，含 hijack 偵測 | [codex-review/SKILL.md](codex-review/SKILL.md) |
| `codex-consult` | tool | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | OpenAI Codex CLI 第二意見：詢問 codebase 任何技術問題，由 Codex 閱讀程式碼後回答；不需要有待 review 的 diff | [codex-consult/SKILL.md](codex-consult/SKILL.md) |
| `codex-cli` | tool | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | 委託 Codex 實作：Claude 規劃並打包 repo 規範 → Codex 以 `-s workspace-write` 寫 code → Claude 查 diff、跑全量 CI、回饋 finding 讓 Codex 修（最多 2 輪） | [codex-cli/SKILL.md](codex-cli/SKILL.md) |
| `agy-review` | tool | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | Antigravity CLI（agy）對 diff 做 code review（PASS/FAIL gate）或 challenge（對抗模式找 bug/security）；不啟動 mob 流程的輕量單一 reviewer，全程 `--sandbox`。預設模型 `gemini-3.8-flash-high`；計為跨廠商聲音前仍先讀 `[INFO] agy 模型` | [agy-review/SKILL.md](agy-review/SKILL.md) |
| `agy-consult` | tool | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | Antigravity CLI（agy）第二意見：讓 agy 讀 repo 回答任意技術問題，不需要有待 review 的 diff。預設模型 `gemini-4-carbon-high`；要 OpenAI 家的第二意見請用 `codex-consult` | [agy-consult/SKILL.md](agy-consult/SKILL.md) |
| `verify-gemini-models` | exec | [plugins/3rd-tools/](../plugins/3rd-tools/README.md) | 驗證 Gemini 模型在 Google AI Studio 與 Vertex AI 上的實際可用性（LLM / TTS / Live），支援 Gemini 3.x global 端點 | [verify-gemini-models/SKILL.md](verify-gemini-models/SKILL.md) |

#### 知識型（方法論）

| Skill | 住址 | 描述 | SKILL.md |
|-------|------|------|----------|
| `bump-version` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | Project-level 版本 bump（Flutter/Python/Node.js/Go）+ CHANGELOG 生成 + git tag 發布，附帶 commit-msg hook 安裝 | [bump-version/SKILL.md](bump-version/SKILL.md) |
| `harness-eval-focus` | [plugins/harness/](../plugins/harness/README.md) | 單維度深度稽核：配合 /harness-eval 使用，發現 WARN/FAIL 後針對 D1~D11 某維度精準挖掘具體修法。含 hook lifecycle 覆蓋、permission 4 層模型、CLAUDE.md signal-to-noise 等深度 rubric | [harness-eval-focus/SKILL.md](harness-eval-focus/SKILL.md) |
| `event-storming` | [plugins/methodology/](../plugins/methodology/README.md) | 領域發現前置 skill（draft）；amplifier Step 0 的 handoff 來源；產出 Domain Events / Bounded Contexts / Aggregate Roots | [event-storming/SKILL.md](event-storming/SKILL.md) |
| `problem-frames` | [plugins/methodology/](../plugins/methodology/README.md) | Jackson Problem Frames 方法論；於 event-storming 之後、amplifier 展開規格之前執行，產出 `problem-frame.md` 供 amplifier Step 0.5 沿用；把需求拆成 R/S/W 並證明 S∧W⟹R，將領域假設前置顯式化 | [problem-frames/SKILL.md](problem-frames/SKILL.md) |
| `qa-test-design` | [plugins/methodology/](../plugins/methodology/README.md) | 六大測試設計技術（等價類別、邊界值、決策表、狀態轉移、Pairwise、風險導向） | [qa-test-design/SKILL.md](qa-test-design/SKILL.md) |
| `verify-done` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | 宣告完成前端對端驗證：make ci / pre-commit、gh pr checks（含 PENDING/TOOL ERROR 狀態）、Spectra artifact 完整性、worktree merge 安全性 | [verify-done/SKILL.md](verify-done/SKILL.md) |
| `pr-review-cycle` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | 完整 PR 生命週期：建立 PR → /code-review 缺陷偵測 → parallel review（Claude pr-review-toolkit 4 subagent）→ fix → re-review → CI → merge → spectra archive + Jira sync。適用小型 feature / 快速合併 | [pr-review-cycle/SKILL.md](pr-review-cycle/SKILL.md) |
| `pr-cycle-deep` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | 多模型 PR review：R1 獨立＋條件式 R2，fix／bounded re-review／CI／merge。Step 1.5 起可安全 resume，保留 red-first 原始證據；外部聲部全失效需人類裁決，所有報告顯示實際模式；draft 須明確同意轉 ready 並讀回。中大型 PR 或 SDD 專案首選 | [pr-cycle-deep/SKILL.md](pr-cycle-deep/SKILL.md) |
| `mob-code-review-only` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | Mob review 別人的 PR，只給建議、不改 code／merge／archive。共用 R1／R2／aggregation，外部聲部全失效需人類裁決並揭露實際模式；不建立 lifecycle checkpoint，red-first 明示 unchecked、不視為通過 | [mob-code-review-only/SKILL.md](mob-code-review-only/SKILL.md) |
| `issue-triage` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | GitHub **Issue**（非 PR）定期盤點治理，預設唯讀產報告：逐 issue 研判 CLOSE / OBSOLETE / UPDATE-SCOPE / MERGE / STALE-CANDIDATE / RELABEL / KEEP 並給優先排序。三原則：逐症狀對照現有程式碼（不看「PR 有沒有合併」）、綁 openspec change 以 tasks.md checkbox 為準、尊重留言的 keep-open 意圖。驗證前先確認基準是剛 fetch 的 origin/main；久未更新的 issue 依天數分層加重檢視前提是否已消失，絕不僅憑天數關閉。寫入需 `--apply` 逐項確認 | [issue-triage/SKILL.md](issue-triage/SKILL.md) |
| `bash-anti-patterns` | [plugins/harness/](../plugins/harness/README.md) | Claude Code agent 下 bash 指令三層防線：AP1 過度複雜單行 / AP2 bash 字串 Unicode / AP3 stateful cd；Rule 14 shell 引號衛生；Rule 15 不可逆操作邊界；含判斷標準、對策決策樹與可選裝 PreToolUse hook | [bash-anti-patterns/SKILL.md](bash-anti-patterns/SKILL.md) |
| `ci-triage` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md) | CI 失敗快速診斷漏斗（Lint → Type → Security → Tests），含 Python / JS / Go 工具範例 | [ci-triage/SKILL.md](ci-triage/SKILL.md) |

---

### Plugin-only Skill（僅經 `claude plugin install` 取得）

這類 skill 不在 repo-root `skills/` 建立全域 symlink，只在裝了對應 plugin 的專案可用（見 Plugin Pack 安裝）。其中會 dispatch 同 repo plugin subagent 的 skill 必須與 agents 同管道分發；依賴 Python CLI 的 skill 則另按 root README 的 two-track 指引安裝 CLI。
詳見 `.claude/rules/11-skill-authoring.md` 的「Skill scope 與 plugin agent 依賴一致性」。

| Skill | 住址 | 描述 | SKILL.md |
|-------|------|------|----------|
| `mycelium` | [plugins/growth/](../plugins/growth/README.md)（`claude plugin install growth@yibi-stack`）| 跨對話工作記憶中樞：跨 Agent / 跨帳號 / 跨機器的統一 handover 交班與 insight 收集系統，所有產出收斂至 `~/.agents/` | [../plugins/growth/skills/mycelium/SKILL.md](../plugins/growth/skills/mycelium/SKILL.md) |
| `learn` | [plugins/growth/](../plugins/growth/README.md)（`claude plugin install growth@yibi-stack`）| 統一教訓管理 — 整合 handover 交班教訓、insight 洞察，支援瀏覽、搜尋、修剪、匯出 | [../plugins/growth/skills/learn/SKILL.md](../plugins/growth/skills/learn/SKILL.md) |
| `local-port-manager` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md)（`claude plugin install dev-cycle@yibi-stack`）| 機器層 port 分配登錄，管理多專案服務 port 避免衝突。支援 suggest（查不寫）+ reserve（確認後登記）兩步驟工作流 | [../plugins/dev-cycle/skills/local-port-manager/SKILL.md](../plugins/dev-cycle/skills/local-port-manager/SKILL.md) |
| `pr-autopilot` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md)（`claude plugin install dev-cycle@yibi-stack`）| 可中斷、可恢復的 PR 全生命週期外層狀態機：PREFLIGHT → 實作 → push → CI → 多輪 review → 修復 → 人類核准 merge → retro → follow-up issue → 清理。狀態原子存檔、每個外部副作用 write-ahead 並對遠端 probe（push／開 PR／留言／建票／retro 恰好一次）；merge、Terraform apply、DB migration、破壞性清理需人類核准；預設不替人 merge（避免繞過 protect-push）。與 pr-cycle-fast（agent 照 runbook 驅動的 ledger）並存、不共用程式碼 | [../plugins/dev-cycle/skills/pr-autopilot/SKILL.md](../plugins/dev-cycle/skills/pr-autopilot/SKILL.md) |
| `pr-cycle-fast` | [plugins/dev-cycle/](../plugins/dev-cycle/README.md)（`claude plugin install dev-cycle@yibi-stack`）| PR 生命週期自動化 orchestrator（快速版）：偵測 open PR → 並行 code review + CI monitor + conflict detect → auto-fix markdownlint/CI（≤3 次）→ merge → /pr-retro 寫 mycelium → /clean-wt。State machine 可中斷 resume；直接貼腳本產生的 `.pr-review/red-first.md` 到 PR，保留原始 HEAD／PR 與 unchecked 語意，補充證據另列。小型 PR 首選；大型 PR 或 SDD 請改用 pr-cycle-deep | [../plugins/dev-cycle/skills/pr-cycle-fast/SKILL.md](../plugins/dev-cycle/skills/pr-cycle-fast/SKILL.md) |
| `pr-retrospective` | [plugins/growth/](../plugins/growth/README.md)（`claude plugin install growth@yibi-stack`）| PR 收尾五問回顧（agent 推論草稿、使用者校準），按 PR repo 寫入 mycelium；跨 repo 先確認 project、寫後讀回，保留真實 session cwd 供 token 定位；Hindsight 以單次 canonical readback 核對完整 receipt，不設應用層識別碼上限。依 Lesson Classifier 路由 lessons 到 `.claude/rules/` 或 CLAUDE.md，再觸發 hookify、writing-skills 等下游 skill | [../plugins/growth/skills/pr-retrospective/SKILL.md](../plugins/growth/skills/pr-retrospective/SKILL.md) |
| `pr-retro-hard` | [plugins/growth/](../plugins/growth/README.md)（`claude plugin install growth@yibi-stack`）| `pr-retrospective` 的加強版：Q1-Q5 草稿交給人判斷前、規則草稿被建議寫檔前各插入一輪跨家 mob review（codex / agy 條件式 + 無條件的 Claude 對抗式 subagent）。草稿逐字保留、異議只加註，彙整由 `aggregate_review.py` 決定；一致永不抬升評分，只有附已執行 settling check 的異議能降 | [../plugins/growth/skills/pr-retro-hard/SKILL.md](../plugins/growth/skills/pr-retro-hard/SKILL.md) |
| `pr-control-log` | [plugins/growth/](../plugins/growth/README.md)（`claude plugin install growth@yibi-stack`）| PR 完成後的 AI 行為審計：從 git log / PR diff / PR body 推論 7 類 entries（autonomous_decision / assumption / spec_deviation 等），使用者 3 輪校準後寫入 mycelium DB，產生 .runtime/control-logs/pr-N.md artifact，並依閾值輸出 CLAUDE.md / hook 補充建議 | [../plugins/growth/skills/pr-control-log/SKILL.md](../plugins/growth/skills/pr-control-log/SKILL.md) |
| `spectra-amplifier` | [plugins/sdd/](../plugins/sdd/README.md)（`claude plugin install sdd@yibi-stack`）| Wave D Plugin Edition：Step 0-5 規格展開（BDD Gherkin + qa-test-design dispatch + ADR-0008 docstring trace + SMK smoke tests）| [../plugins/sdd/skills/spectra-amplifier/SKILL.md](../plugins/sdd/skills/spectra-amplifier/SKILL.md) |
| `figma-design-sync` | [plugins/sdd/](../plugins/sdd/README.md)（`claude plugin install sdd@yibi-stack`）| Figma 設計擷取（extract）與增量同步（sync）：設計上下文落地到 `openspec/changes/<name>/design/`（文字進 git、截圖留本地不入 git），供 amplifier Step 1a 引用（不 dispatch agent；plugin-only 原因是與 spectra-amplifier/openspec 生態耦合）| [../plugins/sdd/skills/figma-design-sync/SKILL.md](../plugins/sdd/skills/figma-design-sync/SKILL.md) |

---

### 本 Repo 限定 Skill（`scope: project`，需 `make install-project`）

#### 可執行 Skill

| Skill | 類型 | 描述 | SKILL.md | 相依工具 |
|-------|------|------|----------|---------|
| `scheduler` | exec | 管理 Skill Scheduler — 設定定期自動執行的排程、查看執行狀態、手動觸發 job | [scheduler/SKILL.md](scheduler/SKILL.md) | `uv`, MiniShell ACP Gateway |
| `new-task-module` | exec | 根據本 repo 的 module 結構規範自動建立新 task module 骨架（7 個檔案）並更新索引 | [new-task-module/SKILL.md](new-task-module/SKILL.md) | -- |
| `nightly-agent` | exec | 夜間自我改善 Agent — 讀取 24h transcript、聚類 friction events、草擬 hookify rule 或 CLAUDE.md gotcha、驗證 failing→passing test、開 PR | [nightly-agent/SKILL.md](nightly-agent/SKILL.md) | `uv`, `gh`, `ANTHROPIC_API_KEY` |
| `skill-trigger-eval` | exec | skill 觸發準確度評測（B2）：載入 skill 旁 trigger_eval.json 的 direct/indirect/negative prompt，派 subagent 判斷是否正確觸發，算 pass rate 並與 baseline 比對偵測 over-trigger 回歸 | [skill-trigger-eval/SKILL.md](skill-trigger-eval/SKILL.md) | `uv` |

---

### 外來安裝技能（透過 `skills-lock.json` 管理，內容在 `~/.agents/skills/`）

| Skill | 描述 | 來源 |
|-------|------|------|
| `steve-jobs-perspective` | Steve Jobs 思維框架：6 個心智模型、8 條決策啟發式、完整角色扮演規則 | `alchaincyf/steve-jobs-skill` |

> 外來技能由 `skills-lock.json` 追蹤版本與 hash，透過 `.claude/skills/<name>` symlink 掛載，**不在 `skills/` 目錄下維護內容**。更新指令：`npx skills upgrade <name>`

---

## 執行方式

1. 選擇對應的 skill
2. 開啟 `SKILL.md`
3. 照步驟依序執行

## 新增 Skill

參考 [`_template/SKILL.md.tpl`](_template/SKILL.md.tpl) 取得標準格式。

知識型 skill 只需建立 `skills/<skill-name>/SKILL.md`；可執行 skill 需同時在 `tasks/<task_name>/` 建立 Python 實作。

## Skill 生命週期

```text
ideas/    → 構想筆記（純 .md）
drafts/   → 開發中（有目錄結構但尚未發佈）
skills/   → 正式發佈（透過 make install 安裝 symlink）
```

升級指令：`make promote SKILL=<name>`
