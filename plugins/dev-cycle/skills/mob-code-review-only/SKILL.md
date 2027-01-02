---
name: mob-code-review-only
type: know
scope: global
description: >
  Multi-frontier-model mob review of someone ELSE's PR — review-only, never modifies their code.
  自動偵測 codex / agy，≥1 家即啟動 R1 獨立 + conditional R2 交叉 debate + aggregate，產出彙整 review 報告
  並（經確認後）貼回 PR 作為建議留言。與 `/pr-cycle-deep` 共用同一套 mob review 引擎，差別在於：
  目標是**別人的 PR**、只給修改建議、**不**動手改 code、**不** re-review loop、**不** merge / archive。
  適用：review 同事 / 外部貢獻者的 PR、code review approval gate、跨家 LLM 壓力測試他人改動。
  偵測不到任何外部模型時提示改用 `/code-review <PR number>`（Claude-only，只出報告、不修改）。
  觸發情境：「review 別人的 PR」「幫我 review 這個 PR 給建議」「mob review only」「不要幫他改只給意見」
  「multi-model review someone else's PR」「code review approval」「review-only」「給 PR 留言建議」
---

# Mob Code Review — Only (Review someone else's PR, suggestions only)

Multi-frontier-model **mob review of a PR you do NOT own**. Produces an aggregated, cross-model
review report and (after your confirmation) posts it back to the PR as constructive feedback for
the author. **It never modifies the author's code.**

This skill **reuses the exact mob review engine of `/pr-cycle-deep`** (reviewer detection + R1
independent review + R2 cross-debate + aggregation). `/pr-cycle-deep` is the **engine owner**;
this skill is a thin wrapper that changes only three things:

| Delta | `/pr-cycle-deep` | `mob-code-review-only` (this skill) |
| --- | --- | --- |
| **Target** | Your own PR / current branch | **Someone else's PR** (fetched via `gh pr checkout`) |
| **Action on findings** | Fix → commit → re-review until all voices LGTM | **Deliver as suggestions only** — never edit, commit, or push |
| **Lifecycle tail** | Human pass → CI → merge → spectra archive → Jira sync | **Stops after delivering feedback** — no merge, no archive |

## When to use

- You are reviewing a **teammate's / external contributor's PR** and want broad, cross-model coverage.
- You want a defensible **approval gate**: multiple LLM families independently flag the same issues.
- You explicitly **must not touch the author's branch** — only leave review comments.

## When NOT to use

- **Reviewing AND fixing your own PR** → use `/pr-cycle-deep` (full lifecycle with fix loop).
- **Small PR, Claude-only review is enough** → use `/code-review <PR number>` (report-only unless `--fix` is passed, no external models).
  Not `/pr-review-cycle`: that one commits fixes to the branch and ends in a merge.
- **One quick external second opinion** → use `/agy-review` or `/codex-review` (single reviewer, no mob).
- **No external model installed** → this skill terminates and points you to `/code-review <PR number>`.

## Usage

```text
/mob-code-review-only #<PR number>
/mob-code-review-only <PR URL>
```

A PR number (or URL) is **required** — this skill always reviews an existing PR you specify.

---

## Step 1 — Identify & fetch the target PR

> **Why checkout**: codex (`codex exec -C <worktree>`) and agy (`--add-dir <abs path>`) need the PR's working
> tree for surrounding-code context, not just the diff. `gh pr checkout` is the standard way to
> review a PR locally and handles fork-based PRs automatically.
>
> **Working-tree safety**: `gh pr checkout` switches your current branch. Run this skill in a
> dedicated worktree (or confirm your working tree is clean first) so you don't disrupt in-progress
> work. A background/isolated session is already safe.

### 1a — Pre-flight: confirm clean working tree

```bash
git status --short
```

Non-empty output → there are uncommitted changes. **Stop** and tell the user: commit/stash first,
or re-run this skill inside a fresh worktree. Do not `gh pr checkout` over a dirty tree.

### 1b — Resolve PR metadata

```bash
gh pr view "{{pr_number}}" --json number,title,headRefName,baseRefName,author,isDraft
```

If the command exits non-zero (PR not found / auth / network) → `[FAIL]` and stop; show the error.
Note the base branch as `{{base_branch}}` (the `baseRefName` field) and the author as `{{author}}`.

### 1c — Checkout the PR

```bash
gh pr checkout "{{pr_number}}"
```

Non-zero exit → `[FAIL]` and stop (e.g. local branch name collision; show the error).

---

## Step 2 — Reviewer detection

Run **`/pr-cycle-deep` Step 0** exactly as written there (Step 0a cache reuse + auth re-verify, or
Step 0b full detection + `~/.claude/mob-detection-cache` write). The detection logic, the
`BINARY_OK + NOT_AUTHED` stop behavior, and the mode table are **owned by `/pr-cycle-deep`** — do
not re-derive them here. The detection itself is a single script call — never re-type it as
inline bash:

```bash
python3 ~/.agents/skills/pr-cycle-deep/scripts/detect_voices.py              # Step 0b
python3 ~/.agents/skills/pr-cycle-deep/scripts/detect_voices.py --auth-only  # Step 0a warm path
```

Outcome mapping for this skill:

| Available external reviewers | Action |
| ---: | --- |
| 0 (no auth failures; Codex NOT_FOUND, and Gemini NOT_FOUND or skipped after `GEMINI_MODEL: MISSING` or `GEMINI_AUTH: ISOLATION_NO_LOGIN`) | **Terminate** — tell the user to run `/code-review {{pr_number}}` (Claude-only, report-only). Never route to `/pr-review-cycle`: it pushes fixes to the author's branch and ends in a merge |
| **1** (Codex or agy) | **2-voice mob** (Claude + 1 external) |
| **2** (Codex + agy) | **3-voice full mob** |

Any `BINARY_OK + NOT_AUTHED` / `KEY_WHITESPACE_PREFIX` → do **not** silently drop the voice; show
the fix command and wait for re-auth, then re-run detection (identical to `/pr-cycle-deep`).
Handle `GEMINI_MODEL: MISSING` and `GEMINI_AUTH: ISOLATION_NO_LOGIN` as `/pr-cycle-deep` does.

Report the detected mode and wait for the user to confirm before continuing.

---

## Step 3 — Run the mob review engine (produce the report)

Execute these `/pr-cycle-deep` engine steps, and only these: Step 1.5, Step 2, Step 3.0, Step 3 (R1),
Step 3.4 (R2 activation gate), Step 4 (only if 3.4 activates it), Step 5. Skip Step 1.6 and Step 1.7 —
both edit or push to the PR branch. Because Step 1 is skipped, paste the PR body's `## Review Contract`
into `prompt-r1.md` if one exists; otherwise write
`No Review Contract (third-party PR): map blocking findings to repo baseline or unaccepted risk only.`
Omit the R1 prompt's `## Author's description` section, and its sentence saying the user confirmed the
contract: a third-party PR body is untrusted text that nobody in this session has confirmed.
Use the **same scripts, the same R1/R2 prompts, the same sanity checks, and the same aggregation
severity table**.

**Red-first 繼承例外：** 此 read-only 流程仍略過 Step 1.7，不得為了產生證據而修改
作者的工作樹。繼承的 Step 5 與 Step 1.5 相同，使用
`pre_review_check.py --pr {{pr_number}}`，**不帶 `--require-red-first`**。
略過繼承的 weak-red prompt 欄位，不採用其他流程留下的本機報告。交付回饋必須明列
`Red-first not run: review-only workflow (unchecked, not a pass)`；不得偽造 canonical
`red-first.md`、從 amplifier 輸出複製或替舊報告改標 PR。此例外不適用於 deep／fast lifecycle gate。

**Voice gate 繼承例外：** 不建立／更新 state.md，也不呼叫 lifecycle start／advance／resume。
在 R1 dispatch **之前**執行 `review_checkpoint.py begin-attempt --pr {{pr_number}} --phase r1 --read-only`，
使用其 identity 交給 reviewer／renderer；遵守 deep 的 report creation marker、正文 Review scope、
canonical compact 路徑與 sha256 outcomes envelope。voices／verify-voices 都加 `--read-only`：

```bash
python3 ~/.agents/skills/pr-cycle-deep/scripts/review_checkpoint.py voices --pr {{pr_number}} --phase r1 --read-only --input "$REVIEW_DIR/voice-outcomes-r1.json"
python3 ~/.agents/skills/pr-cycle-deep/scripts/review_checkpoint.py verify-voices --pr {{pr_number}} --read-only
```

helper 只保存 voice-attempt.json／voice-status.json，不建立可進入 fix／merge 的 lifecycle state。
read-only 的 re-review pass 固定 1（不要把 debate R2 誤傳 --round 2）；R1 外部全失效時
`review_checkpoint.py` 回 exit 3，此時必停（與下方 agy script 的 exit 3 是不同意思），
只有人類明確批准才對相同 source 加 --allow-claude-only。retry 必須先重新 begin-attempt，授權不沿用。
R2 若啟動，在派出前執行同 helper 的 `begin-attempt --phase r2 --read-only`，只選已驗證 R1
active_voices，完成後 voices 加 `--phase r2 --read-only` 與本次 r2 outcomes；不是重跑 R1 或 lifecycle pass。
Step 5 彙整／發布之前一律 verify-voices --read-only，重新驗 source/report/publication fingerprints；
只沿用其實際 mode、R1 voice_failures、R2 debate_failures 與失敗歷史。R2 失效不刪除有效 R1。
略過 deep 的 checkpoint-final marker（它需要 lifecycle resume identity）及所有 late checkpoint，
但不略過上述 read-only verification；不得為了生成 marker 建立 state.md。

| Engine step (owned by `/pr-cycle-deep`) | What runs |
| --- | --- |
| **Step 1.5** Pre-review check | One Bash call (no Task agents): `pre_review_check.py --pr {{pr_number}}` — diff stats + CI state + `amplifier-verify.py`; exit 0 continue / 1 findings, continue / 2 stop |
| **Step 2** Code review | `/code-review` (report-only) for defect detection |
| **Step 3.0** Snapshot preflight | `preflight-review-snapshot.sh check` → **blocking**; no voice is dispatched until it exits 0 |
| **Step 3** Round 1 | `setup-review-dir.sh origin/{{base_branch}}` → each voice reviews independently → `<voice>-r1.md` |
| **Step 3.4** R2 activation gate | Decide from the R1 results whether Round 2 runs at all (the gate's criteria live in `/pr-cycle-deep` Step 3.4) |
| **Step 4** Round 2 (conditional) | **Only when Step 3.4 activates it**: build `r1-aggregate.md` → each voice cross-debates → `<voice>-r2.md` |
| **Step 5** Aggregation | Re-run check with `pre_review_check.py --pr {{pr_number}}` (without `--require-red-first`). Lead synthesizes `final.md` per the RFC 2119 severity table. **Skip all Checkpoint operations**, including Step 1.5 start/advance and Step 5's Checkpoint paragraph — no `state.md`, no `/pr-cycle-deep --resume` hint: resuming leads into Step 6, which commits and pushes to someone else's PR |

The script invocations are the same installed paths (shared with `/pr-cycle-deep`):

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh check
bash ~/.agents/skills/pr-cycle-deep/scripts/setup-review-dir.sh origin/{{base_branch}}
```

> **The preflight is blocking and runs first.** Reviewers read the **working tree**, which is not
> an immutable snapshot: a concurrent session in the same worktree, or an in-progress merge, lets
> a voice read an intermediate state and report a finding that does not hold for what actually
> landed. Exit `2` (unmerged files) and exit `3` (merge in progress) both mean **do not dispatch**;
> exit `3` can be overridden only by pinning an immutable SHA
> (`check --sha <40-hex>`), which additionally requires every voice to read via
> `git show <sha>:<path>` rather than the working tree. Full exit-code table: `/pr-cycle-deep`
> Step 3.0 (the engine owner). Record the `HEAD=<sha>` line and re-run
> `preflight-review-snapshot.sh verify <sha>` once all voices have returned — exit `4` means the
> base moved mid-round and that round's findings must not be silently accepted.
>
> This is **especially** relevant here: reviewing someone else's PR usually means a
> `gh pr checkout`, and switching branches under a session that is mid-merge is exactly how the
> intermediate state arises.
>
> **Either `{{base_branch}}` or `origin/{{base_branch}}` works — the script normalizes both.**
> `setup-review-dir.sh` `git fetch`es the base branch fresh and diffs against `FETCH_HEAD`; it
> strips a leading `origin/` or `upstream/` prefix, so a stale or absent **local** base ref (the
> common case after `gh pr checkout` when reviewing someone else's PR) no longer matters either way.
> **Base remote (issue #196):** when an `upstream` remote exists the script fetches base from it,
> otherwise from `origin`. This matters here because reviewing someone else's PR often means your
> local `origin` is a **personal fork** whose `main` lags the real base repo; fetching base from the
> fork would resolve a stale merge-base and balloon the review diff to hundreds of unrelated files
> silently. Set up the fork clone as `origin` + base repo as `upstream` (the conventional layout)
> and the script picks the right base automatically. If you suspect remote-side staleness, confirm
> with `git fetch upstream {{base_branch}}` (or `origin` if no upstream) directly.

then per available voice: `codex-r1-stage1.sh` / `codex-r1-stage2.sh` (Codex), `agy-r1-stage1.sh` /
`agy-r1-stage2.sh` (agy), the 4 `pr-review-toolkit` subagents (Claude), and for R2
`codex-r2.sh` / `agy-r2.sh`. Run Stage 2 only after Stage 1 succeeds. It rejects missing,
empty or whitespace-only raw output before calling the model. Read only this attempt's successful
R1 extraction to render compact `<voice>-r1.md`, and only this attempt's successful R2 Markdown for
`<voice>-r2.md`, both with the current attempt creation identity and Review scope. Never aggregate or summarize `.prev`,
`.failed` or `*.timeout-partial*` files. Exit 3 from the agy scripts
`agy-r1-stage1.sh` / `agy-r2.sh` (not from `review_checkpoint.py`) means
the organization admin policy still blocked a tool (shell, or a file read outside the workspace) after the
helper's automatic no-shell re-run, so agy was already called twice:
mark agy unavailable without re-running (see `/pr-cycle-deep` Step 3.2). Exit 124 from the same scripts
normally means an agy print timeout, but it is also returned when the admin policy blocked the first call
and too little budget remained for the no-shell re-run: that case did not time out, carries no
`print timeout after` marker and creates no `*.timeout-partial*` file; raise `AGY_PRINT_TIMEOUT_SECS` and retry.
Preserve exact execution failures by phase;
R1 exhaustion stops for explicit approval, whereas R2 failures do not erase valid R1 participation.

> **Single-voice [Critical] → empirically verify BEFORE writing it into the report.** This matters
> *more* here than in `/pr-cycle-deep`: a wrong Critical posted to someone else's PR is a public
> false accusation. Construct a minimal repro and run it; confirmed → keep, refuted → drop with the
> evidence noted, can't-test → label "unverified — needs author input" in the report. (Stricter than
> `/pr-cycle-deep` Step 5, which demotes on a zero-hit grep; here a public comment needs a repro.)

**Review-only reframing — the only behavioral change to the engine:**

- The `final.md` severity grades are **the author's to-do list, not yours.** Note that the engine's
  `final.md` template uses self-directed, imperative section headers (`## Consensus Critical (must
  fix)`) — those belong to
  *your own* PR lifecycle and are presumptuous on a contributor's PR. **Do not post `final.md`
  verbatim**; Step 4 rewrites it into author-facing suggestion language before posting (see Step 4a).
  Internally `final.md` is still graded normally; only the *delivered* wording softens.
- **Do NOT** run `/pr-cycle-deep` Step 6 (Fix), Step 7 (re-review loop), Step 8 (human pass to ship),
  Step 9 (CI watch), Step 10 (merge), or Step 11 (archive / Jira). The engine stops at `final.md`.
- There is **no convergence loop**: this is a single R1 (+ R2 when Step 3.4 activates it) + aggregate pass. You are not waiting
  for LGTM because you are not fixing anything.

Report the `final.md` summary to the user. For any **Disputed** item, surface both sides and let the
user decide whether it belongs in the feedback — do not unilaterally assert a disputed finding on
the author's PR.

---

## Step 4 — Deliver the feedback

Posting a comment to someone else's PR is an **outward-facing action** — get explicit user
confirmation before posting (the user may want to edit tone or drop disputed items first).

### 4a — Build the author-facing comment (rewrite `final.md` headers)

Do **not** post `final.md` verbatim — its `must fix` headers
are self-directed and presumptuous on a contributor's PR. Use the Write tool to produce
`$REVIEW_DIR/review-comment.md` from `final.md`, keeping every finding's content and file:line
intact but rewriting the section headers into suggestion language:

| `final.md` header (engine) | `review-comment.md` header (this skill) |
| --- | --- |
| `## Consensus Critical (must fix)` | `## Blocking concerns (strongly recommend addressing before merge)` |
| `## Consensus Important (must fix)` | `## Important suggestions` |
| `## Actionable NIT (deferred — never blocks; fix opportunistically)` | `## Minor suggestions (nits)` |
| `## Disputed (user decides)` | `## Points the reviewers disagreed on (your call)` |
| `## Voices unavailable` | `## Voices unavailable` (unchanged) |

Also add a lead-in at the top so the author knows these are suggestions and that red-first was not run, e.g.:

```text
Mob review by {{N}} independent LLM reviewers (Claude / Codex / agy). These are suggestions —
the call on what to apply is yours.
Red-first not run: review-only workflow (unchecked, not a pass)
```

### 4b — Show the report and confirm

Show the user the `review-comment.md` content (or its path) and ask:

```text
Mob review complete ({{N}}/3 voices). Report: <REVIEW_DIR>/review-comment.md
Post this as a review comment on PR #{{pr_number}} (by {{author}})?
  [Post as one summary comment / Post as inline comments / Don't post — I'll handle it]
```

### 4c — Post (after confirmation)

**Option A — single summary comment** (default; recompute `REVIEW_DIR` in the same block, since each
Bash call is a fresh shell):

```bash
WT_ROOT=$(git rev-parse --show-toplevel)
REVIEW_DIR="$WT_ROOT/.pr-review"
if [ ! -f "$REVIEW_DIR/review-comment.md" ]; then
  echo "[WARN] review-comment.md missing -- complete Step 4a first, then re-run this block" >&2
else
  gh pr comment "{{pr_number}}" --body-file "$REVIEW_DIR/review-comment.md"
fi
```

`gh pr comment` exit codes: **exit 0** → report the comment URL to the user; **non-zero** (auth /
network / PR not found) → `[WARN] 無法貼 review 留言到 PR`, show the manual command, and report the
report path so the user can post it themselves.

> First-time `gh pr comment` use: if prompted every run, add `Bash(gh pr comment:*)` to
> `settings.local.json` (rule 16 safe form — verb locked at prefix).

**Option B — inline comments**: re-run Step 2's `/code-review --comment` to post defect findings as
GitHub inline comments, then post `review-comment.md` as the summary comment (Option A) for the mob consensus.

**Option C — don't post**: report the `review-comment.md` path to the user and stop.

### 4d — Wrap up

Report to the user: voices active, headline counts (Consensus Critical / Important / NIT / Disputed),
the verdict per voice, and the comment URL (if posted). **Do not** offer to fix, merge, or archive —
those belong to the PR author.

---

## What this skill does NOT do (boundary)

| Not done | Why | Who does it |
| --- | --- | --- |
| Edit / commit / push code | This is review of someone else's PR | The PR author |
| Re-review loop until LGTM | No fixes means nothing to converge on | — (single pass) |
| `gh pr merge` | Not your PR to merge | The PR author / maintainer |
| `spectra archive` / Jira sync | Lifecycle wrap-up belongs to the owner | The PR author |

If, after reviewing, **you decide to take over and fix the PR** (e.g. it becomes your branch),
switch to `/pr-cycle-deep` — that skill owns the fix → re-review → merge lifecycle.

---

## FAQ

| Issue | How to handle |
| --- | --- |
| Engine scripts missing (`~/.agents/skills/pr-cycle-deep/scripts/...` not found) | `/pr-cycle-deep` is not installed. Run `make install` in the yibi-stack repo, or `claude plugin install dev-cycle@yibi-stack`. Verify: `ls ~/.agents/skills/pr-cycle-deep/scripts/setup-review-dir.sh` returns the path |
| `git status --short` shows uncommitted changes | Do not `gh pr checkout` over a dirty tree; commit/stash, or re-run inside a fresh worktree |
| `gh pr checkout` fails with local branch name collision | The PR's head branch name already exists locally; `gh pr checkout {{pr_number}} -b mob-review-{{pr_number}}` to use an alternate local name |
| `setup-review-dir.sh` fails with `[FAIL] git fetch <remote> ... 失敗` | `{{base_branch}}` doesn't exist on the selected base remote (`upstream` if that remote exists, else `origin`); a typo, or a local-only/unpushed branch (the script fetches from the remote and no longer falls back to a local ref). Confirm the branch name and that it's pushed to that remote, then re-run |
| 0 external reviewers detected | This skill terminates; run `/code-review {{pr_number}}` (Claude-only, report-only) |
| A voice flags a single Critical the others missed | Empirically verify with a minimal repro **before** writing it into the report — a wrong Critical on someone else's PR is a public false accusation (Step 3) |
| `gh pr comment` fails (auth / network) | `[WARN]`; show the manual command and report the `review-comment.md` path so the user can post it themselves; do not block |
| User wants me to also fix the issues | Out of scope by design — this skill is review-only. Switch to `/pr-cycle-deep` if the PR becomes yours to fix |
| All other engine issues (JSON extract fails, agy went agentic, voice failed twice, etc.) | Handled identically to `/pr-cycle-deep` — see its Troubleshooting table (engine owner) |

---

## Relationship to other PR review skills

| Skill | Target | Fixes code? | Reviewers |
| --- | --- | --- | --- |
| `/pr-review-cycle` | Your own PR | Yes (then merge) | Claude pr-review-toolkit 4 subagents |
| `/pr-cycle-fast` | Your own PR | Yes (then merge) | Claude (state machine, 1 reviewer) |
| `/pr-cycle-deep` | Your own PR | Yes (then merge) | Claude + Codex + agy (mob, R1 + conditional R2) |
| **`/mob-code-review-only`** (this skill) | **Someone else's PR** | **No — suggestions only** | Claude + Codex + agy (mob, R1 + conditional R2) |
| `/agy-review`, `/codex-review` | Any PR / diff | No | Single external model |

This skill requires ≥1 external reviewer (Codex or agy) to start; with 0, it points you to
`/code-review <PR number>`. agy is optional — Codex-only runs a 2-voice mob; both available runs a 3-voice
full mob.
