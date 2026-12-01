---
name: pr-cycle-fast
type: exec
scope: global
description: PR 生命週期自動化 orchestrator（快速版）：偵測 open PR、並行 code review + CI monitor + conflict detect、auto-fix markdownlint/CI、merge 後自動觸發 /pr-retro 寫 mycelium、最後 /clean-wt。支援中斷後 resume。小型 PR 或追求快速 lifecycle 首選；大型 PR 或 SDD 專案請改用 /pr-cycle-deep；只需平行 code review、不要自動 merge / CI orchestration 請改用 /pr-review-cycle。
---

# /pr-cycle-fast — PR Lifecycle Orchestrator (Fast)

## Usage

```text
/pr-cycle-fast              # 自動偵測目前分支的 open PR，從頭執行
/pr-cycle-fast resume       # 讀取最新 state file，從上次中斷點繼續
/pr-cycle-fast --pr <n>     # 明確指定 PR 號碼
/pr-cycle-fast status       # 顯示目前 state
```

## Steps

### Step 0 — Environment Check

以**本次實際載入的 skill 目錄**定位 scripts，不從 `installed_plugins.json` 挑第一筆安裝，
也不依賴呼叫端 cwd 猜 source checkout。Claude Code 會在載入 skill 時展開 `${CLAUDE_SKILL_DIR}`，
它不是要留給下一個 Bash call 的環境變數。若執行器沒有展開此佔位符，從載入訊息的
**Skill directory／SKILL.md 絕對路徑**取得目錄，在每個命令中直接代入並正確引用；
取不到就 `[FAIL]` 並重新載入 skill，不把空值交給 shell。

確認 installed CLI **具備本 skill 實際會呼叫的介面**——不是只確認它存在：

```bash
bash "${CLAUDE_SKILL_DIR}/scripts/check-cli-capability.sh"
```

Exit code 語義：

- **exit 0** — 介面齊備，繼續 Step 1
- **exit 1** — PATH 中沒有 `pr-orchestrator`（未安裝）→ 停止，照 stderr 的安裝指令執行
- **exit 2（安裝損毀）** — 已安裝但某子指令 `--help` 跑不起來 → 停止，照 stderr 的 `--force` 重裝指令執行
- **exit 2（版本過舊）** — 已安裝且 `--help` 正常，但缺少 `--repo-root` → 停止，照 stderr 的升級指令執行
- **exit 127** — 這不是本 script 的結果：bash 找不到 `/scripts/check-cli-capability.sh`，代表載入目錄沒有被代入 → 停止，重新載入 skill 或代入絕對路徑，不要當成 CLI 缺漏處理

  兩個 exit 2 子情況訊息不同、修法不同，不要互相套用（stderr 已指明各自的指令）

> **為什麼探能力而不是比版本**：`uv tool install git+...` 裝的是 HEAD，版本字串卻取自上次
> release 的 `pyproject.toml`，兩次 release 之間所有 commit 回報同一字串，semver 比對因此
> 無法區分「沒有漂移」與「偵測不到漂移」（issue #256、PR #249）。本 skill 已經知道自己要
> 呼叫 `--repo-root`，直接探測該能力即可，不需要任何版本號。

擷取**目標 repo** 的 checkout 路徑（即目前 session 的 cwd，如 yibi-mvp）：

```bash
REPO_ROOT="$PWD"
```

> **為什麼需要 `REPO_ROOT`**：installed `pr-orchestrator` 雖然從目標 repo 啟動，
> 仍務必用 `--repo-root "$REPO_ROOT"` 明確指定 Git/GitHub 與 auto-fix 的作用範圍，
> 不依賴 CLI process cwd 推斷目標 checkout。

確認 `gh`、`git` 可用：

```bash
if ! command -v gh >/dev/null 2>&1; then echo '[FAIL] 缺少必要工具 gh，請先安裝' >&2; exit 1; fi
if ! command -v git >/dev/null 2>&1; then echo '[FAIL] 缺少必要工具 git，請先安裝' >&2; exit 1; fi
```

若任一失敗：`[FAIL] 缺少必要工具，請先安裝` >&2，停止。

### Step 1 — Detect or Resume

**auto-detect（無引數）**：

```bash
pr-orchestrator detect --repo-root "$REPO_ROOT"
```

`--repo-root "$REPO_ROOT"` 讓 branch/gh 偵測回到目標 repo（見 Step 0 說明）。
明確指定 PR 時同樣帶上：

```bash
pr-orchestrator detect --pr {{pr_number}} --repo-root "$REPO_ROOT"
```

若失敗（多 PR 同分支）：停止，告訴 user 加 `--pr <n>` 重跑。

**resume**：

```bash
pr-orchestrator resume --repo-root "$REPO_ROOT"
```

輸出 PR 號碼與當前 state。若無 active state 檔案：停止並提示先執行 detect。

**讀取 state**：

```bash
pr-orchestrator status --repo-root "$REPO_ROOT"
```

將輸出 JSON 的 `current_state` 存入變數，依此進入對應步驟。

resume 若進入 `REVIEWING`、`REVIEW_DONE`、`CI_WAIT`、`AUTO_FIX`、`CI_PASS` 或 `MERGEABLE`，
先 Read `$REPO_ROOT/.pr-review/red-first.md`，依 deep Step 1.7 evidence contract 檢查
header／PR identity／完整終行及 `pass` 或 `unchecked` 結果。缺漏、不可讀、格式錯誤或 blocking
結果 → `[FAIL]`，transition 到 `BLOCKED`；不可從舊 comment、amplifier 報告或記憶推定通過。
captured HEAD 可因修正而不同於目前 HEAD；只揭露原始 identity，不宣稱新 HEAD 重跑過。

### Step 2 — Execute Current-State Action

依 `current_state` 執行對應動作：

| current_state | 動作 |
|--------------|------|
| `DETECTED` | 轉到 Step 3（dispatch review subagents） |
| `REVIEWING` | 讀取 spawn-manifest（Step 3），dispatch 三個並行 subagent |
| `REVIEW_DONE` | 轉到 CI_WAIT（`--to CI_WAIT`），再進 Step 4 |
| `CI_WAIT` | 輪詢 CI（Step 4） |
| `AUTO_FIX` | 執行 auto-fix（Step 5） |
| `CI_PASS` | transition to MERGEABLE（`--to MERGEABLE`），再進 Step 6 |
| `MERGEABLE` | 等待 user 確認 merge（Step 6） |
| `MERGED` | 執行 retro（Step 7） |
| `RETRO_DONE` | 執行 clean（Step 8） |
| `CLEANED` | 完成，報告給 user |
| `BLOCKED` | 顯示所有 blockers，等待 user 解除後 `/pr-cycle-fast resume` |
| `FAILED` | 顯示錯誤，等待人工介入 |

transition 後讀取新 state，自動循環推進，直到 BLOCKED / FAILED / CLEANED / MERGEABLE 停下等待 user。

### Step 3 — Dispatch Review Subagents (DETECTED → REVIEWING)

#### 3.0 — 快照 preflight（阻擋性；在任何 subagent 派出去之前跑）

code-review subagent 讀的是**工作區**檔案，而工作區不是 immutable snapshot。只要有另一個
session 同時在同一個 worktree 動作，或本 session 正在解 merge 衝突，reviewer 就會讀到中間
狀態，並回報**對實際落地內容不成立**的 finding——它吃掉一整輪 fix + re-review，而且讀起來
和真 finding 一模一樣。

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh check
```

退出碼語意（每個都是具名結果，不是籠統的 PASS/FAIL）：

| Exit | 意義 | 動作 |
|------|------|------|
| `0` | 快照穩定 | 記下 stdout 的 `HEAD=<sha>`，往下走 |
| `1` | 用法錯誤 / 不在 git repo 內 / 指定的 SHA 不存在 | 修正呼叫，不要派 subagent |
| `2` | 有未解衝突的檔案 | **停止。** 解完衝突並 commit 後重跑。`--sha` 不能 override——工作區此時是半套用狀態 |
| `3` | merge 進行中（`MERGE_HEAD` 存在） | **預設停止。** 要在 merge 期間 review，改跑 `check --sha <40-hex>`，並要求 reviewer 一律用 `git show <sha>:<path>` 讀檔，不得讀工作區 |
| `4` | （verify 模式）HEAD 已移動 | 見下方 |

三個 subagent **全部**回來後，確認基準沒被搬走：

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh verify {{head_sha_from_3_0}}
```

exit `4` 代表 review 期間基準已改變。**不要**默默採信該輪 finding：重跑 preflight 並重新
派工，或在回報時明講這輪是對一個已經改變的基準做的。

> **本 script 隨 `/pr-cycle-deep` 出貨。** 找不到即代表 `/pr-cycle-deep` 未安裝——在
> yibi-stack repo 跑 `make install`，或
> `claude plugin install dev-cycle@yibi-stack`。驗證：
> `ls ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh`。
>
> **與 conflict-detector subagent 不重複**：那個查的是 **GitHub 端**的 PR mergeability，
> 與本地工作區狀態是兩個不同的問題，兩者不互相取代。本 preflight 是**前置**閘門，
> conflict-detector 是三個並行 subagent 之一。

#### 3.0b — Red-first preflight（阻擋性；3.0 通過後、派 subagent 之前跑）

規則、exit code 語意與各項防護同 `/pr-cycle-deep` Step 1.7（該處為正本，本段不複述理由）。
**只能用下面這一個呼叫**（Bash 要給 `timeout: 600000`，checker 會跑兩次測試），不要自己拆成多個
步驟：Bash call 之間不保留 shell 變數，而把標題貼進指令會被展開（`${N}`、反引號）。腳本會 fetch
base、只用變數傳標題；merge／rebase／cherry-pick／revert 進行中，或跑之前工作樹不乾淨（staged、未 stage、
untracked 或 submodule 內的改動）時以 exit 2 拒絕執行；跑完後工作樹必須仍乾淨、HEAD 的 commit 與分支不變，否則 exit 3：

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/red-first.sh --pr {{pr_number}} --repo-root "$REPO_ROOT" --out-dir "$CLAUDE_JOB_DIR/tmp"
```

輸出最後一行是 `RED_FIRST_RESULT=<token>`，token 只會是 `pass`、`unchecked`、`fail`、`error`、
`tree-not-restored` 其中之一，是腳本寫死的字串，可以直接放進下面的 `--reason`。

腳本自動產生 `$REPO_ROOT/.pr-review/red-first.md`；第一行已是
`<!-- red-first:<captured HEAD SHA or unknown> -->`，第二行是 `PR: {{pr_number}}`，
最後一行是完整 result token，中間包含 wrapper warnings、checker stdout/stderr 與失敗診斷。
不論 token 為何（包括失敗），直接把這份完整報告貼上 PR，讓換 session 也讀得到。
不要自行加 header、用目前 HEAD 重建 identity、複製到 amplifier 報告，或改貼 scratch `red-first.out`。
若 target 尚未解析就失敗，或呼叫中斷而沒有完整報告，不得貼舊檔／重建一份假報告：
顯示 stderr／已取得的 token，依下表 transition 到 `BLOCKED`。
另取得的證據（例如手動 mutation 失敗輸出）必須另貼補充 comment，註明 captured HEAD／PR，
標明「補充，不等於通過」，且不得使用 `<!-- red-first:` 開頭或改動 canonical 報告。

```bash
gh pr comment {{pr_number}} --body-file "$REPO_ROOT/.pr-review/red-first.md"
```

`gh pr comment` 非零退出 → `[FAIL]`，以 reason `red-first: comment-not-recorded` transition 到 `BLOCKED`
（否則 Step 6 會把「沒貼上」誤讀成「沒有要確認的項目」）。

| Exit | 動作 |
|------|------|
| `0` | PASS、SKIP、EXEMPT 或 UNCHECKED，往下走。`[WEAK-RED]` 的測試交給 code-review subagent 優先檢查是否 tautological；`[EXEMPT]` 不得自行認可，Step 6 列給 user 確認。token 為 `unchecked` 時**不是通過**：checker 說它沒有檢查任何東西，或 repo 根本沒有 checker（不論 PR 類型），比照 `[EXEMPT]`，它的 `[WARN] red-first:` 行在 Step 6 列給 user；另附的證據（例如手動 mutation）只是補充，不會讓結果變成通過 |
| `1` | 測試抓不到這次改動（或 refactor 改了期望值）。transition 到 `BLOCKED`，**不要**派 review subagent |
| `2` | 前提不成立或工具出錯（含 traceback、跑之前工作樹就不乾淨、merge／rebase 等操作進行中）。原文回報並 transition 到 `BLOCKED` |
| `3` 或呼叫被中斷 | 產品碼可能沒還原（或 checker 動了 HEAD）。顯示 `git -C "$REPO_ROOT" status --short`，並比對 HEAD 的 commit 與分支是否與跑之前相同，transition 到 `BLOCKED`（中斷時沒有 token，reason 寫 `red-first: interrupted`），**不要**自行還原（rule 15） |

```bash
pr-orchestrator transition --pr {{pr_number}} --to BLOCKED --reason "red-first: <RED_FIRST_RESULT token>" --repo-root "$REPO_ROOT"
```

3.0 走 `check --sha`（merge 進行中仍 review）時，HEAD 不是合併後的樹、工作樹也不乾淨，腳本會以 exit 2
拒絕執行 → `BLOCKED`；這是預期行為，red-first 要等 merge 完成、工作樹乾淨後再跑。

先 transition 到 REVIEWING：

```bash
pr-orchestrator transition --pr {{pr_number}} --to REVIEWING --reason "spawning review subagents; red-first: <RED_FIRST_RESULT token>" --repo-root "$REPO_ROOT"
```

寫出 spawn-manifest（用 `write-manifest` 明確觸發）：

```bash
pr-orchestrator write-manifest --pr {{pr_number}} --repo-root "$REPO_ROOT"
```

讀取 manifest 路徑（來自 status JSON 的 `artifacts.spawn_manifest`），然後**在同一個 message 內**用 Task tool 一次 dispatch 三個並行 subagent：

> **重要**：所有三個 subagent 必須在同一個 message 中 dispatch（一個 Task tool call 一個），不得拆成多個 turn。

1. **code-review subagent**（`pr-review-toolkit:code-reviewer`）：review PR #{{pr_number}}，findings 直接回傳給 lead；
   3.0b 有 `[WEAK-RED]` 時把獨立 `.pr-review/red-first.md` 的那幾行與 captured HEAD／PR 附進 prompt
   （從 REVIEWING resume 時也讀同一份報告並先驗證，不從舊 comment 推定通過）
2. **ci-monitor subagent**（`general-purpose`）：`python3 ~/.agents/skills/pr-cycle-deep/scripts/wait_for_checks.py --pr {{pr_number}}`
   （有界等待 checks 註冊並跑完；exit 0 才算通過，2 代表逾時或沒有任何 check，不可當成通過）。
   exit 0 回傳 CI_PASS，其餘回傳 CI_FAIL 並附輸出
3. **conflict-detector subagent**（`general-purpose`）：`gh pr view {{pr_number}} --json mergeable,mergeStateStatus`，回傳 OK 或 CONFLICT

> **若 `pr-review-toolkit:code-reviewer` 不可用**（本專案未安裝外部 pr-review-toolkit plugin）：
> `[WARN]` 改用內建 `/code-review` skill（或 `general-purpose` subagent）執行 report-only code review，
> 並提示使用者安裝以取得完整 review：
> `claude plugin marketplace add anthropics/claude-plugins-official && claude plugin install pr-review-toolkit@claude-plugins-official`。
> ci-monitor / conflict-detector 用內建 `general-purpose`，不受影響。

等待所有三個 subagent 完成後：

- 若有 CONFLICT → transition `CONFLICT` → `BLOCKED`（等人工解）
- `pr-review-toolkit:code-reviewer` 只回報 Critical／Important 等級，因此它回傳的**任何** finding 都擋下；
  改用 `/code-review` fallback 時，它回報的任何 correctness finding 同樣擋下。
- 若 code-review 回傳任何 finding → 逐條列給 user（檔案:行號 + 問題摘要），
  transition `REVIEWING` → `BLOCKED`，停下等 user 修正；**不得**進入 `REVIEW_DONE`：

  ```bash
  pr-orchestrator transition --pr {{pr_number}} --to BLOCKED --reason "code-review findings" --repo-root "$REPO_ROOT"
  ```

  修正後依 BLOCKED 的下一步 transition 回 `DETECTED` 重跑 review。本 skill **沒有**「接受 finding 不修」
  的出口，也無法記錄這種決定：user 若檢視後決定接受某個 finding 不修，須自行手動 merge，不經本 skill。

- 只有 code-review 沒有任何 finding 時 → transition `REVIEWING` → `REVIEW_DONE`，
  再 transition → `CI_WAIT`（Step 4）：

```bash
pr-orchestrator transition --pr {{pr_number}} --to REVIEW_DONE --reason "all reviewers done; no findings" --repo-root "$REPO_ROOT"
pr-orchestrator transition --pr {{pr_number}} --to CI_WAIT --reason "entering CI wait" --repo-root "$REPO_ROOT"
```

### Step 4 — CI Monitor (CI_WAIT)

ci-monitor subagent 的結果決定下一步：

- `CI_PASS` → transition `CI_WAIT → CI_PASS → MERGEABLE`
- `CI_FAIL` → transition `CI_WAIT → AUTO_FIX`（Step 5）
- `CONFLICT` → transition `CI_WAIT → CONFLICT → BLOCKED`

```bash
pr-orchestrator transition --pr {{pr_number}} --to {{next_state}} --reason "{{reason}}" --repo-root "$REPO_ROOT"
```

若 CI_PASS：再 transition → MERGEABLE，停下等待 user ship 確認（Step 6）。

### Step 5 — Auto-Fix Loop (AUTO_FIX)

```bash
pr-orchestrator status --pr {{pr_number}} --repo-root "$REPO_ROOT"
```

> **注意**：auto-fix loop 由 Python CLI 內部管理（`tasks.pr_orchestrator.auto_fix.run()`），skill 只需觸發並等待結果。若 state 回到 CI_WAIT → 回到 Step 4；若 BLOCKED → 顯示 blockers 給 user。

明確觸發方式（transition 到 AUTO_FIX 後執行）：

```bash
pr-orchestrator auto-fix --pr {{pr_number}} --repo-root "$REPO_ROOT"
```

> **務必帶 `--repo-root "$REPO_ROOT"`**：省略時 `auto-fix` 會 fallback 到 `os.getcwd()`。
> 顯式 target 可確保 `git add/commit/push`、fork 安全檢查與 diff 範圍都作用在目標 repo，
> 避免 wrong-repo `git push`。與 Step 1 同源。

### Step 6 — Ship Gate (MERGEABLE)

⚠️ **Irreversible Operation（Rule 15）**：`gh pr merge` 是不可逆操作。

先讀 3.0b 貼的**最新一則** red-first comment（resume 進來的 session 也一樣，不要依賴對話記憶；
更早的 comment 是舊一輪的結果，不採用）：

```bash
gh pr view {{pr_number}} --json comments -q '[.comments[].body | select(startswith("<!-- red-first:"))] | last'
```

`gh` 非零退出 → `[FAIL]`，停止。讀不到這則 comment（3.0b 每次都要貼），或 header／PR
identity／完整 terminal token 不符 deep Step 1.7 evidence contract → `[FAIL]`，transition 到 `BLOCKED`。
結果必須是 `pass` 或 `unchecked`；`fail`／`error`／`tree-not-restored` 不得往 merge 前進。
comment 第一行的 SHA 是原始證據 identity；即使與目前 HEAD 不同（例如 auto-fix 之後又 push 了），
也保留並揭露，不宣稱新 HEAD 重跑過。另讀補充 comment，與 canonical 結果分開呈現，不得用來升格成 pass。

顯示給 user（第二行固定揭露 captured identity；有 `[EXEMPT]`／`[WARN] red-first:` 時列出原文）。
code-review 有任何 finding 時 Step 3 已轉 BLOCKED，不會走到這裡，所以第一行固定寫「無 finding」：

```text
PR #{{pr_number}} CI 已通過；code review：無 finding。
red-first：<result>；原始 HEAD／PR：<captured identity>（不是新 HEAD 的重跑）；待確認：<[EXEMPT] / [WARN] red-first: 原文，沒有則寫「無」>；補充證據（不等於通過）：<另貼的補充 comment，沒有就寫「未附證據」>
準備 merge：gh pr merge {{pr_number}} --squash --delete-branch
請確認後手動執行，或輸入 "ship" 確認由 skill 代為執行。
```

若 user 確認後執行：

```bash
gh pr merge {{pr_number}} --squash --delete-branch
```

> **若 repo 裝有 protect-push 等 PreToolUse hook 擋下 `gh pr merge`**：skill 無法代跑，
> 請 user 自行執行 `! gh pr merge {{pr_number}} --squash --delete-branch`，
> 且需從**主 repo 目錄**執行（linked worktree 內會 `'main' is already used by worktree` 失敗）。
> user 手動 merge 完成後，繼續執行下方 transition。

若成功，transition MERGEABLE → MERGED：

```bash
pr-orchestrator transition --pr {{pr_number}} --to MERGED --reason "user confirmed merge" --repo-root "$REPO_ROOT"
```

### Step 7 — Retro (MERGED → RETRO_DONE)

在同一 session 內觸發 `/pr-retro`：

```bash
pr-orchestrator transition --pr {{pr_number}} --to RETRO_DONE --reason "pr-retro completed" --repo-root "$REPO_ROOT"
```

> 實際執行：在此 step 前，先完整跑完 `/pr-retro`（包含 Step 4b typed lessons add），完成後才 transition 到 RETRO_DONE。

### Step 8 — Clean (RETRO_DONE → CLEANED)

在同一 session 內觸發 `/clean-wt`，清除已 merge 的分支與 worktree。
`/clean-wt` 預設只報告；把它的 SAFE 清單呈現給使用者確認後，才用 `--apply` 實際刪除。

> **本 session 所在的 worktree 不會被清掉**：這個 step 通常就在剛合併完的 worktree 裡執行，
> 而該分支此刻剛好符合 SAFE 條件。`/clean-wt` 一律把**呼叫端所在的分支**歸為 KEEP——否則
> 它會把自己腳下的工作目錄連根移除（實測會讓 cwd 消失）。
> 要一併清掉這個 worktree，請在**主 repo** 目錄另外執行一次 `/clean-wt --apply`。

完成後 transition：

```bash
pr-orchestrator transition --pr {{pr_number}} --to CLEANED --reason "clean-wt done" --repo-root "$REPO_ROOT"
```

State file 從 `.runtime/pr_orchestrator/` 搬到 `~/.claude/pr_orchestrator/<repo>/` 歸檔（Python CLI 自動處理）。

### Step 9 — Report

顯示完整 transition log：

```bash
pr-orchestrator log-view --pr {{pr_number}} --repo-root "$REPO_ROOT"
```

回報：PR 號碼、merge commit、retro handover ID、clean 結果。

## State Machine（速查）

```text
DETECTED → REVIEWING → REVIEW_DONE → CI_WAIT → CI_PASS → MERGEABLE
                                        ↕
                                     AUTO_FIX (≤3 次)
MERGED → RETRO_DONE → CLEANED
CONFLICT → BLOCKED（人工解）
FAILED（terminal）
```

## Interrupt & Resume

任何時候 session 中斷，state file 保留在 `.runtime/pr_orchestrator/<pr>.json`。
重新開 session 後執行 `/pr-cycle-fast resume` 即可從上次 state 接續。

## 注意事項

- **Subagent in-session-only**：CI monitor subagent 需要 active session；關閉 session 後 polling 停止。Resume 後 skill 會重新 dispatch ci-monitor。
- **Fork PR**：auto-fix 預設拒絕外部 fork PR（`allow_fork_fix=false`）。
- **多 PR 同分支**：`gh pr list --head` 回 ≥2 時 fail-loud，需 `--pr <n>`。

## FAQ

| 問題 | 修復方式 |
|------|---------|
| `[FAIL] 缺少 pr-orchestrator`（exit 1） | 執行 `uv tool install "yibi-stack @ git+https://github.com/heyu-ai/yibi-stack@v1.23.2"` |
| `[FAIL] 已安裝的 pr-orchestrator 缺少 --repo-root`（exit 2） | 版本過舊。執行 `uv tool install --force "yibi-stack @ git+https://github.com/heyu-ai/yibi-stack@v1.23.2"`；帶 `--force` 是因為它在「已安裝」與「未安裝」兩種狀態下都成立，不需要先判斷目前狀態 |
| `[FAIL] pr-orchestrator <sub> --help 無法執行`（exit 2） | 安裝損毀，非版本問題。同樣以 `--force` 重裝；若仍失敗，先 `uv tool uninstall yibi-stack` 再安裝 |
| bash 回報 `/scripts/check-cli-capability.sh: No such file or directory`（exit 127） | 載入目錄沒有被代入。重新載入 skill，或從載入訊息的 Skill directory 取得絕對路徑，代入 `${CLAUDE_SKILL_DIR}` 後再執行 |
| `分支沒有對應的 open PR` | 先 `gh pr create` 建立 PR |
| `多個 PR 對應同分支` | 加 `--pr <n>` 明確指定 |
| State 停在 BLOCKED | 看 blockers 訊息，解除後跑 `/pr-cycle-fast resume` |
| auto-fix 超過 3 次上限 | 手動修 CI 失敗後 push，再跑 `/pr-cycle-fast resume` |
| merge 後找不到 state | 查 `~/.claude/pr_orchestrator/<repo>/` 歸檔 |
