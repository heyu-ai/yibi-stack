# yibi-stack

[![CI](https://github.com/heyu-ai/yibi-stack/actions/workflows/ci.yml/badge.svg)](https://github.com/heyu-ai/yibi-stack/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/heyu-ai/yibi-stack)](https://github.com/heyu-ai/yibi-stack/releases)
[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

> [English](#english) | [繁體中文](#繁體中文)

---

## English

### What is yibi-stack?

yibi-stack is a Claude Code skill and plugin stack for engineering teams who use Claude as their primary development tool.
It transforms Claude Code from a capable-but-undisciplined assistant into a workflow-aware engineering partner with built-in guardrails.

The stack ships in two layers:

- **Plugins** (`plugins/`) — installable via `claude plugin install`, add hooks and skills that activate automatically in every session
- **Skills** (`skills/`) — SKILL.md runbooks that tell Claude *how* to approach specific tasks (TDD, PR review, spec writing, release workflow)

### Why yibi-stack?

Without guardrails, Claude Code tends to:

- Write bash commands that trigger Claude Code's internal confirmation dialogs (nested quotes, stateful `cd`, inline multi-language)
- Generate specs too shallow to build from
- Lose work context when conversations compress
- Skip test discipline under time pressure

yibi-stack layers three forms of enforcement on top of Claude Code:

1. **Automated hooks** — catch problems before execution, not after
2. **Methodology skills** — runbooks that embed spec-writing, test-design, and review discipline into Claude's workflow (test-first is enforced by the PR cycle's red-first gate, not a skill)
3. **Persistent tooling** — mycelium, scheduler, and port registry that survive across conversations

### Benefits

| Benefit | Mechanism |
|---------|-----------|
| Safer shell execution | `harness` plugin intercepts 3 anti-pattern categories (AP1: overcomplex single commands / AP2: unicode in shell strings / AP3: stateful `cd`) via PreToolUse hooks — before they cause silent failures |
| Spec-first development | `sdd` plugin + `spectra-amplifier` skill expands thin requirements into 5-layer specs (Context → Behavior → Data → Constraints → Acceptance Criteria), compatible with OpenSpec change management |
| Multi-model PR review | `pr-cycle-deep` orchestrates Claude + Codex + Gemini in parallel independent review → cross-model debate → aggregate, catching issues no single model would flag |
| Persistent work memory | `mycelium` skill auto-handovers before context compression and restores on next session start — no more losing track of multi-day work |
| Release discipline | `bump-version`, `protect-push`, and `ci-triage` skills codify release workflow so Claude doesn't push to main without explicit intent |
| Test methodology | `pr-cycle-deep` Step 1.7 red-first gate — when the repo provides `scripts/red-first-check.py` (otherwise reported as `unchecked` — not a pass, shown to the human; yibi-stack itself ships none), `feat`/`fix` tests must fail against the base production code and `refactor`/`perf` tests must still pass — plus `qa-test-design` (6 test design techniques) |

### Architecture

```text
plugins/          Claude Code plugin packs (installable via claude plugin install)
  harness/        Harness readiness eval + PreToolUse hook enforcement + anti-pattern guide
  sdd/            Spec-Driven Development: Spectra + OpenSpec methodology
  growth/         Knowledge extraction: mycelium, learn, PR retro/control log, CLAUDE.md prune
  dev-cycle/      Development flow: PR cycles, CI triage, setup/handover, local port manager, debug
  3rd-tools/      Third-party AI: Codex, Antigravity CLI (agy/Gemini), model verification
  methodology/    Portable event-storming, problem-frames, QA test design methodology

skills/           Agent execution layer -- SKILL.md runbooks (installed via make install)
  <skill-name>/   Each skill is a flat directory with a SKILL.md runbook (or a symlink)
                  scope:global  -- works in any repo (methodology, cross-project tools)
                  scope:project -- requires this repo's Python tasks

tasks/            Python implementation (CLI, service, models, SQLite DB)
commands/         Claude Code slash commands (symlinked to ~/.claude/commands/)
scripts/          CI and lint tooling
```

### Plugins vs Skills — what's the difference?

**Plugins** (`plugins/harness`, `plugins/sdd`, `plugins/growth`, `plugins/dev-cycle`, `plugins/3rd-tools`, `plugins/methodology`)
are proper Claude Code plugins with `package.json` manifests. They install hooks, rules, and bundled skills. Installable via `claude plugin install` without cloning.

**Skills** (`skills/*/SKILL.md`) are runbook files — not plugins. They're installed as symlinks into `~/.claude/skills/` via `make install`,
except skills that a plugin already provides (`skills/<name>` is a symlink into `plugins/`): those load through the plugin, so `make install` does not link them a second time.
To get those skipped skills, install the owning pack with `claude plugin install <pack>@yibi-stack`.
They tell Claude *how* to approach a workflow; no hooks are involved. A skill is not installable on its own via `claude plugin install`; it ships either through `make install` or inside its plugin pack.

### Install

The two user installation tracks are complementary: Track 1 installs the Claude Code layer, while Track 2 installs the Python CLIs required by tasks-backed skills.

#### Track 1 — Claude Code plugins

Use this track for the skills, commands, rules, and hooks bundled in each plugin. It is lightweight and does not require a clone.

```bash
claude plugin marketplace add heyu-ai/yibi-stack
claude plugin install harness@yibi-stack
claude plugin install sdd@yibi-stack
claude plugin install growth@yibi-stack
claude plugin install dev-cycle@yibi-stack
claude plugin install methodology@yibi-stack
```

#### Track 2 — tasks-backed CLI tools

Use this track to install the `mycelium`, `pr-orchestrator`, and `portman` console scripts consumed by tasks-backed skills:

```bash
uv tool install "yibi-stack @ git+https://github.com/heyu-ai/yibi-stack@v1.23.2"
```

Track 2 is required by these six skills, grouped by their plugin pack:

- `growth`: `pr-control-log`, `pr-retrospective`, `mycelium`, and `learn`
- `dev-cycle`: `pr-cycle-fast` and `local-port-manager`

These skills stop before doing any work if a required CLI is missing. The command above is the shared install.
`pr-cycle-fast` checks additional ship capabilities; if they are missing, stop and follow its Step 0 guidance rather than reinstalling the shared version.

Mycelium records agent identity from an explicit `--agent` (handover/retro) or `AGENT_TYPE`.
When neither identifies the caller, new records use `unknown`, not `claude`.
The old machine-wide `default_agent` setting is ignored; it cannot identify a session in a multi-agent setup.
For example, Codex callers should pass `--agent codex` or set `AGENT_TYPE=codex` for that invocation.
Existing records are not relabeled automatically; Claude-specific insight/recap hooks still record `claude`.

#### Cloud sessions (Claude Code on the web)

Plugins installed on your computer do not reach [cloud sessions](https://code.claude.com/docs/en/cloud-environments).
To get both tracks plus the `spectra` CLI ([OpenSpectra](https://github.com/heyu-ai/openspectra)) there,
open the environment settings at [claude.ai/code](https://claude.ai/code), paste this into **Setup script**, save, and start a new session:

```bash
#!/bin/bash
curl -fsSL --retry 2 --max-time 20 --retry-max-time 40 https://raw.githubusercontent.com/heyu-ai/yibi-stack/main/scripts/setup_cloud_session.sh -o /tmp/yibi-setup.sh \
    && bash /tmp/yibi-setup.sh || echo "[WARN] yibi-stack setup failed" >&2
```

The default **Limited** network access is enough, and the setup applies to every repository that uses the environment.
If an item fails, or is still running after 200 seconds, the setup gives up on it, prints `[WARN]` in the setup log, and still installs the other items.
Claude Code caches the result for about two days, so a new yibi-stack version reaches cloud sessions when that cache is rebuilt.
To check a new session, ask Claude to run `spectra --version` and `mycelium --help`, and whether it has skills starting with `sdd:` and `dev-cycle:`.
`claude plugin list` only shows what is on disk, not what the session loaded.

If something is missing, look for `[WARN]` in the setup log.
To install again, change the Setup script text (adding a comment is enough) and start a new session; otherwise the failed result can stay cached for about two days.
To fix only the current session, ask Claude to run the same command. The CLIs work right away, but plugins installed this way load only after Claude Code restarts.
If a new session still has no plugins, add the `heyu-ai/yibi-stack` marketplace at [claude.ai/customize/plugins](https://claude.ai/customize/plugins), add the five plugins from it, and start another session.

Two kinds of skills and commands load but do not work in cloud sessions yet. Run them on your own computer:

- Those built around `gh pr`, `gh issue` or `gh repo view`. The cloud GitHub proxy rejects GraphQL, so these return 403.
- Those that run scripts from `~/.agents/skills/`, `~/.agents/bin/` or `~/.claude/commands/scripts/`. Only `make install` creates these directories.

The known ones are `pr-cycle-deep`, `pr-cycle-fast`, `pr-review-cycle`, `mob-code-review-only`, `pr-autopilot`,
`issue-triage`, `pr-retrospective`, `pr-control-log`, `harness-eval`, `bash-hygiene-audit`, `protect-push`, `/handover`, `/handover-back`, `/newjob` and `/clean-wt`.
This list may not be complete.

Records written with `mycelium` stay in `~/.agents/` on that cloud machine.
They are not synced to your computer or carried into the next session, and they are lost if the machine is reclaimed while the session is idle.

`3rd-tools` is left out because the Codex and Antigravity CLIs are not in the cloud image.
Overrides (plugin list, versions) are documented at the top of [`scripts/setup_cloud_session.sh`](scripts/setup_cloud_session.sh).

#### Developer/contributor path — local checkout

Use a local checkout when developing or contributing to yibi-stack, or when installing repo-managed skills, hooks, and the scheduler.
This path is separate from the two user tracks above.
Tasks-backed harness skills still require the checkout setup below for their Python implementation.

```bash
# 1. Install plugins (pre-execution hooks + rules)
claude plugin marketplace add heyu-ai/yibi-stack
claude plugin install harness@yibi-stack sdd@yibi-stack growth@yibi-stack dev-cycle@yibi-stack methodology@yibi-stack

# 2. Clone and install skills + hooks + scheduler
git clone https://github.com/heyu-ai/yibi-stack
cd yibi-stack
make install-all
```

Verify install status (shows only this repo's skills, excludes gstack/external):

```bash
make status-own
```

### Key Skills

| Skill | What it does |
|-------|-------------|
| `spectra-amplifier` | 5-layer spec expansion via `sdd` plugin |
| `pr-review-cycle` | Full PR lifecycle: create -> parallel review (4 subagents) -> fix -> CI -> merge |
| `pr-cycle-fast` | Fast lifecycle orchestrator: Python state machine, 1 reviewer, resumable |
| `pr-cycle-deep` | Deep lifecycle: mob review (Claude + Codex + Gemini) + SDD amplifier-verifier |
| `bash-anti-patterns` | AP1/AP2/AP3 detection guide + shell quoting hygiene reference |
| `qa-test-design` | 6 test design techniques (equivalence, boundary, decision table...) |
| `mycelium` | Cross-session work handover and insight collection |
| `bump-version` | Version bump (Flutter/Python/Node/Go) + CHANGELOG + git tag |
| `protect-push` | Hook to prevent accidental pushes from worktree branches to main |
| `ci-triage` | CI failure triage funnel (Lint -> Type -> Security -> Tests) |
| `learn` | Browse, search, prune, and export lessons learned |
| `pr-retrospective` | 5-question PR retro, routes lessons to `.claude/rules/` or CLAUDE.md |
| `claude-md-prune` | Prune CLAUDE.md bloat: route gotchas to `.claude/rules/` files, stay under 200-line soft cap |
| `agy` | Antigravity CLI (Gemini) second opinion: lightweight single-model review / challenge mode |
| `harness-eval` | 11-dimension harness readiness assessment with PASS/WARN/FAIL checklist and priority TODO |

See [`skills/README.md`](skills/README.md) for the full index.

### Plugins

| Plugin | Install | Description |
|--------|---------|-------------|
| `harness` | `claude plugin install harness@yibi-stack` | Harness readiness evaluation, pre-execution bash anti-pattern detection, worktree push protection, and fleet usage burn-rate guarding. |
| `sdd` | `claude plugin install sdd@yibi-stack` | Spectra + OpenSpec spec-amplifier methodology |
| `growth` | `claude plugin install growth@yibi-stack` | Knowledge extraction and retention: mycelium, learn, PR retro/control log, CLAUDE.md prune |
| `dev-cycle` | `claude plugin install dev-cycle@yibi-stack` | Development workflow: PR cycles, CI triage, setup/handover, local port manager, debug |
| `3rd-tools` | `claude plugin install 3rd-tools@yibi-stack` | Codex, Antigravity CLI (agy/Gemini), model verification |
| `methodology` | `claude plugin install methodology@yibi-stack` | Portable methodology: event storming, problem frames, QA test design. |

---

## 繁體中文

### yibi-stack 是什麼？

yibi-stack 是一套專為以 Claude Code 作為主力開發工具的工程師設計的 skill 與 plugin 集。它讓 Claude Code 從一個能力強但缺乏紀律的助手，升級為有工作流程意識、有自我約束力的工程夥伴。

這個 stack 分兩層：

- **Plugins**（`plugins/`）— 透過 `claude plugin install` 安裝，每次 session 自動啟用 hook 與 skill
- **Skills**（`skills/`）— SKILL.md runbook，告訴 Claude 如何處理特定任務（TDD、PR review、規格撰寫、發版流程）

### 為什麼需要 yibi-stack？

沒有護欄的 Claude Code 容易出現這些問題：

- 寫出觸發 Claude Code 確認框的 bash 指令（巢狀引號、stateful `cd`、內嵌多語言）
- 產生粒度太粗、無法直接實作的規格
- 對話壓縮後遺失工作脈絡
- 在時間壓力下跳過測試紀律

yibi-stack 在 Claude Code 之上疊加三層約束：

1. **自動化 hook** — 在執行前攔截問題，而不是事後除錯
2. **方法論 skill** — 把規格撰寫、測試設計、PR 審閱的紀律嵌入 Claude 的工作流程（先寫測試由 PR 流程的 red-first gate 執行，不是靠 skill）
3. **持久化工具** — 跨對話的 session 記憶、定期排程器、port 登記表

### 主要好處

| 好處 | 機制 |
|------|------|
| 更安全的 shell 執行 | `harness` plugin 透過 PreToolUse hook，在執行前攔截三類反模式（AP1 過複雜單行 / AP2 bash 字串 Unicode / AP3 stateful cd），避免靜默失敗 |
| 規格先行的開發 | `sdd` plugin + `spectra-amplifier` skill 把薄需求展開為五層規格（情境→行為→資料→約束→驗收條件），兼容 OpenSpec 變更管理框架 |
| 多模型 PR 審閱 | `pr-cycle-deep` 讓 Claude + Codex + Gemini 並行獨立審閱再交叉辯論，捕捉單一模型漏掉的問題 |
| 持久化工作記憶 | `mycelium` skill 在對話壓縮前自動交班，下次 session 開啟時自動恢復工作上下文，多日開發不斷線 |
| 發版紀律 | `bump-version` + `protect-push` + `ci-triage` 讓 Claude 不會在沒有明確意圖的情況下推上 main |
| 測試方法論 | `pr-cycle-deep` Step 1.7 的 red-first gate：repo 有提供 `scripts/red-first-check.py` 時才執行（沒有就回報 `unchecked`：不是通過，交給人確認；yibi-stack 本身沒有附），`feat`／`fix` 的測試在 base 產品碼上必須失敗、`refactor`／`perf` 必須仍通過；另有 `qa-test-design`（六大測試設計技術） |

### 架構

```text
plugins/          Claude Code plugin packs（可透過 claude plugin install 安裝）
  harness/        Harness 就緒度評量 + PreToolUse hook 防線 + 反模式修法指南
  sdd/            Spec-Driven Development：Spectra + OpenSpec 方法論
  growth/         知識萃取與留存：mycelium、learn、PR 回顧／審計、CLAUDE.md 精簡
  dev-cycle/      開發流程：PR cycles、CI 診斷、工作區設定／交班、本機 port 管理、debug
  3rd-tools/      第三方 AI：Codex、Antigravity CLI（agy/Gemini）、模型驗證
  methodology/    可攜方法論：event-storming、problem-frames、qa-test-design

skills/           Agent 執行介面層（SKILL.md runbook，透過 make install 安裝）
  <skill-name>/   每個 skill 是一個目錄（或指向 plugins/ 的 symlink）
                  scope:global  -- 跨專案可用（方法論、通用工具）
                  scope:project -- 本 repo 限定（需要 tasks/ Python 實作）

tasks/            Python 實作（CLI、service、models、SQLite DB）
commands/         Claude Code slash commands（symlink 到 ~/.claude/commands/）
scripts/          CI 與 lint 工具腳本
```

### Plugin 與 Skill 的差別？

**Plugin**（`plugins/harness`、`plugins/sdd`、`plugins/growth`、`plugins/dev-cycle`、`plugins/3rd-tools`、`plugins/methodology`）
是有 `package.json` manifest 的正式 Claude Code plugin，會安裝 hook、rules 和隨附 skill，不需 clone 即可用 `claude plugin install` 安裝。

**Skill**（`skills/*/SKILL.md`）是 runbook 檔案，不是 plugin。透過 `make install` 以 symlink 安裝到 `~/.claude/skills/`，告訴 Claude 如何執行特定工作流程。
已由 plugin 提供的 skill（`skills/<name>` 是指向 `plugins/` 的 symlink）改由 plugin 載入，`make install` 不會重複連結。
**單一 skill 無法獨立透過 `claude plugin install` 安裝；它隨 `make install` 或所屬 plugin pack 一起提供。**

### 安裝

兩條使用者安裝軌彼此互補：Track 1 安裝 Claude Code 層，Track 2 安裝 tasks-backed skill 所需的 Python CLI。

#### Track 1 — Claude Code plugin

這條安裝軌提供各 plugin 隨附的 skill、command、rule 與 hook，輕量且不需 clone repo。

```bash
claude plugin marketplace add heyu-ai/yibi-stack
claude plugin install harness@yibi-stack
claude plugin install sdd@yibi-stack
claude plugin install growth@yibi-stack
claude plugin install dev-cycle@yibi-stack
claude plugin install methodology@yibi-stack
```

#### Track 2 — tasks-backed CLI 工具

這條安裝軌提供 tasks-backed skill 使用的 `mycelium`、`pr-orchestrator` 與 `portman` console script：

```bash
uv tool install "yibi-stack @ git+https://github.com/heyu-ai/yibi-stack@v1.23.2"
```

以下六個 skill 需要 Track 2，依所屬 plugin pack 分組如下：

- `growth`：`pr-control-log`、`pr-retrospective`、`mycelium`、`learn`
- `dev-cycle`：`pr-cycle-fast`、`local-port-manager`

缺少必要的 CLI 時，這些 skill 會先停止。共同安裝指令如上。
`pr-cycle-fast` 另會檢查合併所需的介面；若介面不足，請停下並依 Step 0 的指引處理，不要重裝共同版本。

#### Cloud session（Claude Code on the web）

裝在自己電腦上的 plugin 不會帶到 [cloud session](https://code.claude.com/docs/en/cloud-environments)。
要在 cloud session 使用上面兩條安裝軌與 `spectra` CLI（[OpenSpectra](https://github.com/heyu-ai/openspectra)），
請到 [claude.ai/code](https://claude.ai/code) 開啟環境設定，把以下內容貼進 **Setup script**，儲存後開新的 session：

```bash
#!/bin/bash
curl -fsSL --retry 2 --max-time 20 --retry-max-time 40 https://raw.githubusercontent.com/heyu-ai/yibi-stack/main/scripts/setup_cloud_session.sh -o /tmp/yibi-setup.sh \
    && bash /tmp/yibi-setup.sh || echo "[WARN] yibi-stack setup failed" >&2
```

網路權限用預設的 **Limited** 即可；設定對使用該環境的所有 repo 都有效。
單項安裝失敗，或超過 200 秒還沒完成時，會放棄該項目並在 setup log 印出 `[WARN]`，其他項目照裝。
Claude Code 會快取安裝結果約兩天，所以 yibi-stack 的新版本要等快取重建後才會出現在 cloud session。
要確認新 session 的安裝結果，請 Claude 執行 `spectra --version` 與 `mycelium --help`，並問它有沒有 `sdd:`、`dev-cycle:` 開頭的 skill。
`claude plugin list` 只顯示磁碟上裝了什麼，不代表 session 已載入。

如果少了東西，先看 setup log 有沒有 `[WARN]`。
要重新安裝，請修改 Setup script 的內容（加一行註解就夠）再開新的 session；不改的話，失敗的結果可能被快取約兩天。
只想補救目前的 session，可以請 Claude 執行同一段指令。CLI 馬上能用，但這樣裝的 plugin 要等 Claude Code 重新啟動才會載入。
如果新的 session 還是沒有 plugin，到 [claude.ai/customize/plugins](https://claude.ai/customize/plugins) 加入 `heyu-ai/yibi-stack` marketplace，加入其中五個 plugin，再開新的 session。

有兩類 skill 與指令會載入，但目前在 cloud session 還不能用，請在自己的電腦上跑：

- 主要靠 `gh pr`、`gh issue` 或 `gh repo view` 運作的。雲端的 GitHub proxy 不開放 GraphQL，這些指令會回 403。
- 要執行 `~/.agents/skills/`、`~/.agents/bin/` 或 `~/.claude/commands/scripts/` 裡的腳本的。這些目錄只有 `make install` 會建立。

已知的有 `pr-cycle-deep`、`pr-cycle-fast`、`pr-review-cycle`、`mob-code-review-only`、`pr-autopilot`、
`issue-triage`、`pr-retrospective`、`pr-control-log`、`harness-eval`、`bash-hygiene-audit`、`protect-push`、`/handover`、`/handover-back`、`/newjob`、`/clean-wt`。
這份清單不一定完整。

用 `mycelium` 寫入的記錄只存在那台雲端主機的 `~/.agents/`，不會同步到你的電腦，也不會帶到下一個 session；session 閒置期間主機被回收時也會遺失。

不含 `3rd-tools`，因為 cloud image 沒有 Codex 與 Antigravity CLI。
要改 plugin 清單或版本，見 [`scripts/setup_cloud_session.sh`](scripts/setup_cloud_session.sh) 開頭的說明。

#### 開發者／貢獻者路徑 — local checkout

開發或貢獻 yibi-stack，或需要安裝 repo 管理的 skill、hook 與 scheduler 時，請使用 local checkout。
這條路徑獨立於上方兩條使用者安裝軌。
Tasks-backed harness skills 的 Python 實作仍需要下方 checkout 設定。

```bash
# 1. 安裝 plugin（pre-execution hook + 規則）
claude plugin marketplace add heyu-ai/yibi-stack
claude plugin install harness@yibi-stack sdd@yibi-stack growth@yibi-stack dev-cycle@yibi-stack methodology@yibi-stack

# 2. Clone 並安裝 skill + hook + scheduler
git clone https://github.com/heyu-ai/yibi-stack
cd yibi-stack
make install-all
```

確認安裝狀態（只顯示本 repo 的 skill，排除 gstack / 外部安裝）：

```bash
make status-own
```

### 主要 Skills

| Skill | 功能 |
|-------|------|
| `spectra-amplifier` | 五層規格展開（透過 `sdd` plugin） |
| `pr-review-cycle` | 完整 PR 生命週期：建立 → 並行 review（4 subagent）→ 修正 → CI → merge |
| `pr-cycle-fast` | 快速 lifecycle orchestrator：Python state machine，可中斷 resume |
| `pr-cycle-deep` | 深度 lifecycle：mob review（Claude + Codex + Gemini）+ SDD amplifier-verifier |
| `bash-anti-patterns` | AP1/AP2/AP3 偵測指南 + shell 引號衛生參考 |
| `qa-test-design` | 六大測試設計技術（等價類別、邊界值、決策表……） |
| `mycelium` | 跨對話工作交班與洞察收集 |
| `bump-version` | 版本 bump（Flutter/Python/Node/Go）+ CHANGELOG + git tag |
| `protect-push` | 防止 worktree branch 意外推上 main 的 hook |
| `ci-triage` | CI 失敗快速診斷漏斗（Lint → Type → Security → Tests） |
| `learn` | 瀏覽、搜尋、修剪、匯出教訓記錄 |
| `pr-retrospective` | PR 收尾五問回顧，路由 lesson 到 `.claude/rules/` 或 CLAUDE.md |
| `claude-md-prune` | CLAUDE.md 精簡：把 gotcha 路由到 `.claude/rules/` 子檔，維持 200 行軟上限 |
| `agy` | Antigravity CLI（Gemini）第二意見：輕量單一模型 review / 對抗模式 |
| `harness-eval` | 11 維度 harness 就緒度評量，附 PASS/WARN/FAIL 清單與優先改善 TODO |

完整索引見 [`skills/README.md`](skills/README.md)。

### Plugins

| Plugin | 安裝指令 | 說明 |
|--------|---------|------|
| `harness` | `claude plugin install harness@yibi-stack` | Harness 就緒度評量（11 維度）+ 執行前 bash 反模式偵測與自動修法指引 + worktree push 保護。 |
| `sdd` | `claude plugin install sdd@yibi-stack` | Spectra + OpenSpec 規格展開 |
| `growth` | `claude plugin install growth@yibi-stack` | 知識萃取與留存：mycelium、learn、PR 回顧／審計、CLAUDE.md 精簡 |
| `dev-cycle` | `claude plugin install dev-cycle@yibi-stack` | 開發流程：PR cycles、CI 診斷、工作區設定／交班、本機 port 管理、debug |
| `3rd-tools` | `claude plugin install 3rd-tools@yibi-stack` | Codex、Antigravity CLI（agy/Gemini）、模型驗證 |
| `methodology` | `claude plugin install methodology@yibi-stack` | 可攜方法論：event storming、problem frames、QA test design。 |

---

## License

MIT
