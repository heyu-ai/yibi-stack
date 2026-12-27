# sdd

Claude Code plugin for Spec-Driven Development: Spectra amplifier methodology,
figma-design-sync (Figma design context extraction + incremental sync), and OpenSpec
change-management workflow.

> **This plugin does NOT bundle the spectra CLI. Install OpenSpectra separately (see Prerequisites).**
> **v0.2 Upgrade note:** PR review skills (`pr-review-cycle`, `pr-cycle-fast`, `pr-cycle-deep`) have moved to `dev-cycle@yibi-stack`. If upgrading from `yibi-spectra`, run:
> `claude plugin uninstall yibi-spectra@yibi-stack && claude plugin install sdd@yibi-stack dev-cycle@yibi-stack`

## Prerequisites

The `archive`, `validate` and `analyze` sub-flows call a `spectra` command. Two projects provide one:

| Project | Platforms | License |
|---------|-----------|---------|
| [OpenSpectra](https://github.com/heyu-ai/openspectra) (recommended) | macOS and Linux, x86_64 and arm64 | MIT |
| [Spectra.app](https://github.com/kaochenlong/spectra-app) | macOS and Windows (x64), desktop app included | Proprietary |

**OpenSpectra (recommended):**

```bash
cargo install spectra-cli
```

Without a Rust toolchain, install a prebuilt binary. Set `VERSION` to the newest tag on the
[releases page](https://github.com/heyu-ai/openspectra/releases) and `TARGET` to your platform:
`aarch64-apple-darwin`, `x86_64-apple-darwin`, `aarch64-unknown-linux-musl` or `x86_64-unknown-linux-musl`.

```bash
VERSION=vX.Y.Z
TARGET=aarch64-apple-darwin
NAME="spectra-${VERSION}-${TARGET}"
URL="https://github.com/heyu-ai/openspectra/releases/download/${VERSION}/${NAME}.tar.gz"
curl -fLO "$URL" && curl -fLO "$URL.sha256" &&
  { sha256sum -c "${NAME}.tar.gz.sha256" || shasum -a 256 -c "${NAME}.tar.gz.sha256"; } &&
  tar xzf "${NAME}.tar.gz" &&
  sudo mkdir -p /usr/local/bin &&
  sudo install -m 0755 "${NAME}/spectra" /usr/local/bin/spectra
```

**Spectra.app:** on macOS, `brew install --cask spectra-app`. On Windows, use the installer from its
[releases page](https://github.com/kaochenlong/spectra-app/releases). The npm package from the same
project, `@kaochenlong/spxa`, installs a command named `spxa`, which this plugin does not detect.

OpenSpectra publishes no Windows binary. On Windows, use Spectra.app or OpenSpectra's Linux build inside WSL.

If both are installed, `PATH` order decides which one `spectra` runs. `/sdd:setup` reports which it is.

**Without the CLI:** the amplifier methodology and all openspec templates still work; only the three
sub-flows above are unavailable.

`spectra-amplifier` dispatches `problem-frames`, `event-storming`, and `qa-test-design` by skill
name at runtime. Projects that use those steps need `methodology@yibi-stack` installed alongside
`sdd@yibi-stack`.

## Install

```bash
# Register marketplace (one-time)
claude plugin marketplace add heyu-ai/yibi-stack

# Install plugin
claude plugin install sdd@yibi-stack
```

## What you get

| Component | Description |
|-----------|-------------|
| `spectra-amplifier` skill | Wave D Plugin Edition：Step 0-5 規格展開，含 BDD Gherkin scenarios（多 capability 平行展開）、qa-test-design dispatch、docstring trace |
| `figma-design-sync` skill | Figma 設計擷取（extract）與增量同步（sync）：把設計上下文落地到 `openspec/changes/<name>/design/`（文字進 git、截圖留本地），供 amplifier Step 1a 引用；schema 與模板詳見 `skills/figma-design-sync/manifest-schema.md`、`skills/figma-design-sync/design-context-template.md` |
| `qa-test-designer` agent | Step 2a 自動 subagent：由 spectra-amplifier dispatch，model: opus，直接寫出 testplan.md（`trace: enforced`、Kind 欄、Manual Verification），只回傳摘要 |
| `gherkin-scenario-writer` agent | Step 1c 平行 subagent：為單一 capability 撰寫 Gherkin scenarios（RFC 2119 GIVEN/WHEN/THEN）；多 capability 時由 spectra-amplifier 平行 dispatch |
| `scripts/check_spec_coverage.py` | BDD Spec-Test Traceability Scanner（ADR-0008）；`--specs-dir`/`--tests-dir` 參數化 |
| SessionStart hook | Detects whether `spectra` CLI is in PATH; injects a nudge when absent (silent when present) |
| `/sdd:setup` command | Diagnose CLI installation status, report which implementation is on PATH, and print setup instructions |
| `references/` | 7 個 openspec 範本（新增 testplan-template.md） |

## openspec 目錄範例

`<spec-root>` 依目標 repo 的 `.spectra.yaml` `spec_dir` 解析；未設定時使用支援的預設佈局，
規則見 `references/openspec-layout.md`，不要把下列骨架固定建立在 `docs/openspec`。

```text
<spec-root>/changes/<feature-name>/
├── proposal.md    (Step 1b US+AC + Step 4 假設 + Step 5 DoD + Traceability Matrix)
├── specs/
│   └── <name>.md  (Step 1c Gherkin scenarios，#### Scenario: <slug> -- <title>)
├── testplan.md    (Step 2 TC 表格 + Coverage Analysis, NEW in v1.3)
├── design.md      (Step 3 data model + API schema, 按需)
└── tasks.md       (Phase 結構任務拆解, 每個 US 以 red-first 測試開頭, trace checker 驗收)
```

參見 `references/openspec-layout.md` 取得完整格式說明與 CLI 指令對照。

## Templates (references/)

| 檔案 | 用途 |
|------|------|
| `openspec-layout.md` | 目錄結構指引 + Spectra CLI 指令速查 + amplifier Step 0-5 對應 |
| `proposal-template.md` | Proposal 空骨架（Step 1b US+AC + Step 4 + Step 5） |
| `design-template.md` | Design 空骨架（Step 3） |
| `tasks-template.md` | Implementation checklist 空骨架（每個 US 以綁定 `tc:` 的 red-first 測試開頭）|
| `spec-delta-template.md` | Delta spec 骨架（GIVEN/WHEN/THEN + [ADDED]/[MODIFIED]/[REMOVED]） |
| `testplan-template.md` | testplan.md 空骨架（Step 2 Test Seams + TC 表格 + Coverage Analysis, **NEW v1.3**）|
| `spectra-archive-snippet.md` | PR 收尾 Spectra Archive + Jira Sync 完整步驟 |

## License

MIT
