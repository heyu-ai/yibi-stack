---
name: pr-review-cycle
type: know
scope: global
description: >
  完整 PR 生命週期（通用版，任何專案皆可用）：從建立 PR 到 code-review → parallel review（4 個 pr-review-toolkit subagent）
  → fix → re-review → CI → merge。無 SDD/spectra 依賴。
  SDD 專案（需要 spectra archive + Jira sync + amplifier-verifier）請改用 /pr-cycle-deep。
  要全自動 orchestrator（auto-fix CI、merge 後自動 retro、中斷 resume）請改用 /pr-cycle-fast。
  觸發情境：「跑 PR cycle」「review 這個 PR」「pr-review-cycle」「完整 PR 流程」「parallel review」
---

# PR Review Cycle

Complete workflow from PR creation to merge, for any tech stack (Python / JS / Go / others).

## Usage

```text
/pr-review-cycle
/pr-review-cycle #<PR number>   ← skip to Step 2 if PR already exists
```

---

## Review Severity Standard (RFC 2119)

This is the **canonical** grading standard for every PR review finding — in this skill and in
`/pr-cycle-deep`. It applies regardless of source: `/code-review`, the four
`pr-review-toolkit` subagents, or external mob voices (Codex / Gemini). The grade a finding
receives is what decides its merge consequence.

Strength keywords follow [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119): **MUST** / **MUST
NOT** are absolute requirements; **SHOULD** / **SHOULD NOT** may be deviated from only with a
documented reason; **MAY** is genuinely optional. Grade by *merge consequence*, not by how bad
a finding subjectively feels.

| RFC 2119 | Grade | Merge consequence | What belongs here |
|----------|-------|-------------------|-------------------|
| **MUST** fix | **Critical** | Blocks merge — cannot merge until fixed | Functional / logic errors; security vulnerabilities (injection, auth bypass); secret or PII exposure in logs; data loss or corruption; violation of an explicit team baseline (a rule in `.claude/rules/`, a CLAUDE.md hard constraint, or a documented spec) |
| **SHOULD** fix | **Important** | Does not hard-block, but if deferred the author MUST record the reason in the PR description | Test coverage gaps on changed critical paths; maintainability defects (silent failures, swallowed exceptions, unsafe fallbacks); team-consistency violations (naming, module structure); documentation / comment rot that misleads readers |
| **MAY** fix | **Actionable NIT** | Does not block merge — fix opportunistically | Concrete, low-risk cleanup with an objective fix: naming alignment, typo / comment spelling, import order, small documentation clarification; never subjective preference or a vague needs-more-context concern |

### Per-category checklist

Concrete checks to run while reviewing; the strength keyword fixes each finding's grade.

#### Security & data protection

- Logs and error messages **MUST NOT** contain PII or secrets (tokens, passwords, keys).
- External input **MUST** be validated before use.
- Existing permission / authorization checks **MUST** be preserved.

#### Testing

- New error / failure branches **SHOULD** be covered by a test.
- Critical flows (payment, auth, migration) **SHOULD** have the happy path and at least one
  failure path tested.
- Each new conditional branch **SHOULD** have a corresponding case.

#### Code quality

- Code **SHOULD** use idiomatic language / framework features rather than reinventing them.
- Naming **SHOULD** stay consistent with the surrounding module.
- Code that intentionally keeps a legacy or non-obvious approach **SHOULD** document the
  rationale in a comment.

### Not a finding (discard)

The following are **never** raised — they are noise, not signal:

- Subjective preference with no objectively verifiable reason ("I find X more elegant than Y").
- Behaviour that is correct and tested but stylistically different from the reviewer's habit.
- A vague concern with no concrete, actionable fix.
- Design trade-offs with no objectively correct answer and no local consistency rule.

### Human-in-the-loop

Automated reviewers (`/code-review`, subagents, mob voices) **MAY** grade findings and propose
fixes, but they **MUST NOT** make the final call on a **Disputed** or **MAY**-level item — the
human author / reviewer decides. AI assists; it does not decide for the team.

---

## Workflow

### Step 1 — Create PR

If no PR exists yet, run in order:

```bash
# Confirm you're on a feature branch, not main
git branch --show-current

# Commit all uncommitted changes
git add <files>
git commit -m "..."
# Multi-line message: write to $CLAUDE_JOB_DIR/tmp/commit_msg.txt with Write tool, then git commit -F

# Push and create PR
git push -u origin HEAD
# Write PR body with Write tool to $CLAUDE_JOB_DIR/tmp/pr-body.md, then pass it in
# (avoids hook intercepting markdown headers; job dir is auto-cleaned, no rm needed)
gh pr create --title "..." --body-file "$CLAUDE_JOB_DIR/tmp/pr-body.md"
```

If the project has `/commit-commands:commit-push-pr` installed, run that directly (auto commit + push + PR).

Note the PR number as `{{pr_number}}` for later steps.

---

### Step 1.5 — Scope Drift Detection (Informational, non-blocking)

After creating the PR, check: "Did it do what it should — not too much, not too little?"

```bash
gh pr diff {{pr_number}} --name-only
```

Also read the PR description (stated intent):

```bash
gh pr view --json title,body -q '"\(.title)\n\(.body)"'
```

Compare diff against stated intent, output:

```text
Scope Check: [CLEAN / DRIFT DETECTED / REQUIREMENTS MISSING]
Intent:    <1 sentence: what the PR claims to do>
Delivered: <1 sentence: what the diff actually changed>
[If DRIFT: list each change not in the plan]
[If MISSING: list requirements mentioned in PR description but absent from diff]
```

This step is **informational** and does not block the workflow. If DRIFT DETECTED, note it alongside the Step 3 code review results.

---

### Step 1.6 — Parallel Pre-review Check (2 agents, same message)

> Unlike Step 1.5, this step is **blocking** — do not proceed to Step 2 if any agent fails or returns no usable output.

Spawn two Task agents **in a single message** to gather baseline information in parallel:

| Agent | Task |
|-------|------|
| **diff-reviewer** | Run `gh pr diff {{pr_number}}`; summarise changed files and line counts. **Do not use local `main`** — always fetch from GitHub. If the command exits non-zero, report `[FAIL] gh pr diff: <exact error>` and stop. |
| **ci-checker** | Run `gh pr checks {{pr_number}}`; report pass / fail / pending per check. If the list is empty, report "CI: not yet triggered". If the command exits non-zero, report `[FAIL] gh pr checks: <exact error>` and stop. |

If any agent reports `[FAIL]`, stop and report the failure explicitly; do not proceed to Step 2.

Once both return successfully, report the pre-review summary inline:

```text
Pre-review Check
- Diff: <file count> files, <line count> lines changed
- CI: <pass / fail / pending / not yet triggered — list any failing checks by name>
```

---

### Step 1.7 — Snapshot Preflight (blocking; run before any reviewer)

Every reviewer from Step 2 onward reads files from the **working tree**, which is not an
immutable snapshot. A concurrent session in the same worktree — or an in-progress merge in this
one — lets a reviewer read an intermediate state and report a finding that **does not hold for
what actually landed**. That costs a full fix + re-review round, and it reads exactly like a
real finding.

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh check
```

Exit-code semantics — each is a **named outcome**, not a generic PASS/FAIL:

| Exit | Meaning | Action |
|------|---------|--------|
| `0` | Snapshot stable | Record the `HEAD=<sha>` line from stdout; proceed to Step 2 |
| `1` | Usage error / not in a git repo / pinned SHA does not exist | Fix the invocation; do not dispatch |
| `2` | Unmerged files present | **Stop.** Resolve the conflict and commit, then re-run. No `--sha` overrides this — the tree is half-applied |
| `3` | Merge in progress (`MERGE_HEAD` exists) | **Stop by default.** To review during a merge, re-run with `check --sha <40-hex>` and require reviewers to read via `git show <sha>:<path>`, never the working tree |
| `4` | (verify mode only) HEAD moved | See below |

After Step 3's parallel agents have **all** returned, confirm the base did not move:

```bash
bash ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh verify {{head_sha_from_1_7}}
```

Exit `4` means the review base moved mid-round. Do **not** silently accept those findings:
re-run the preflight and re-dispatch, or state explicitly in the summary that the findings were
produced against a base that has since changed.

> **The script ships with `/pr-cycle-deep`.** If it is missing, `/pr-cycle-deep` is not
> installed — run `make install` in the yibi-stack repo, or
> `claude plugin install dev-cycle@yibi-stack`. Verify with
> `ls ~/.agents/skills/pr-cycle-deep/scripts/preflight-review-snapshot.sh`.
>
> **Why a review-entrypoint preflight rather than a global `PreToolUse` hook**: a hook would also
> block "have a reviewer help me audit this conflict resolution", which is entirely legitimate,
> and it cannot gate human review at all. Gating at the review entrypoint with an explicit-SHA
> override has the lowest false-positive rate.

---

### Step 2 — Code Review (defect detection)

Run `/code-review` to scan all PR changes for correctness bugs:

```text
/code-review
```

For stricter review, specify effort:

```text
/code-review high
```

Optional: add `--comment` to post findings directly as GitHub PR inline comments:

```text
/code-review --comment
```

- **No findings** → proceed to Step 3.
- **Has findings** → bring into Step 4 (Fix) and handle together with parallel review results.
  `/code-review` **does not modify code**; findings are review comments and do not need a separate commit.

#### Auto-apply cleanups (optional)

The default stays report-only — run this sub-step only when the user explicitly asks for
auto-applied cleanups.

- `/code-review --fix` — detects correctness bugs and auto-applies its findings (including
  reuse / simplification / efficiency / altitude cleanups) to the working tree.
- `/simplify` — cleanup-only review (reuse / simplification / efficiency); applies fixes
  without hunting for bugs.

Auto-applied changes modify the working tree: review the resulting diff and commit it through
the existing diff-review + commit flow before any push. (Division of labor verified against
the official /code-review docs, 2026-07-23, Claude Code 2.1.218.)

---

### Step 3 — Parallel Review (launch 4 agents in parallel)

Launch all review agents (`pr-review-toolkit` subagents) **in the same message**:

> **If `pr-review-toolkit` subagents are not available** (the external `pr-review-toolkit` plugin
> is not installed in this project): `[WARN]` fall back to the built-in `/code-review` skill
> (report-only) and prompt the user to install for the full 4-agent review:
> `claude plugin marketplace add anthropics/claude-plugins-official && claude plugin install pr-review-toolkit@claude-plugins-official`

| Agent | Focus |
|-------|-------|
| `code-reviewer` | Convention compliance, potential bugs, logic errors |
| `silent-failure-hunter` | Silent failures, swallowed exceptions, bad fallbacks |
| `pr-test-analyzer` | Test coverage gaps, untested critical paths |
| `comment-analyzer` | Documentation accuracy, comment rot, misleading descriptions |

Aggregate results and grade each finding per the
[Review Severity Standard](#review-severity-standard-rfc-2119):

- **Critical** — MUST fix; blocks merge
- **Important** — SHOULD fix; defer only with a documented reason in the PR description
- **Actionable NIT** — MAY fix; optional

---

### Step 3b — Post review summary to PR

Post the aggregated findings to the PR as a comment, **before** fixes start, so the review's
decision trail is permanently recorded on the PR for anyone reading it later. This is a pre-fix
snapshot; the subsequent fix commits show what was changed in response.

The parallel-review results live only in conversation context, so first compose the summary with
the **Write tool** to `$CLAUDE_JOB_DIR/tmp/pr-review-summary.md` (multi-line content via Write, not a
heredoc; consistent with this skill's commit-message convention above). Mirror this structure:

```text
# PR Review Summary — PR #{{pr_number}}

## Reviewed by
code-reviewer / silent-failure-hunter / pr-test-analyzer / comment-analyzer

## Critical (MUST fix)
1. <finding> — <file:line>

## Important (SHOULD fix)
1. <finding> — <file:line>

## Actionable NIT (MAY fix)
1. <finding> — <file:line>

## Verdict
<APPROVE / NEEDS_CHANGES + one-line summary>
```

Then post it (`$CLAUDE_JOB_DIR` is an environment variable, so it stays in scope in this fresh
shell — no re-assignment needed):

```bash
gh pr comment "{{pr_number}}" --body-file "$CLAUDE_JOB_DIR/tmp/pr-review-summary.md"
```

`gh pr comment` exit code semantics:

- **exit 0** — comment posted; report the comment URL to the user.
- **non-zero** (auth / network / PR not found) — `[WARN] 無法貼 review summary 到 PR`; do **not**
  hand the user a `$CLAUDE_JOB_DIR` path (it is an agent job dir, unavailable in their shell and
  auto-cleaned). Instead paste the summary body into the conversation so the user can post it via
  the GitHub UI, then **continue to Step 4** (posting is a provenance nicety and must not block
  fixes).

> First-time `gh pr comment` use in this skill: if the agent is prompted for permission each run,
> add `Bash(gh pr comment:*)` to `settings.local.json` (rule 16 safe form — verb locked at prefix).
> `$CLAUDE_JOB_DIR` is auto-cleaned when the job ends; no `rm` needed.

---

### Step 4 — Fix

Process **Critical** → **Important** in order:

1. Modify the code.

2. After each batch of fixes, run local CI. First read the project root to find the actual CI command:

   ```bash
   # Find CI entry point (check in order; each file may be absent -- that is fine)
   grep -E '^(ci|test|check):' Makefile
   python3 -c "import json; s=json.load(open('package.json')).get('scripts',{}); [print(k,':',v) for k,v in s.items() if k in ('test','ci','check')]"
   grep -A2 -E '\[tool\.pytest|testpaths' pyproject.toml
   ```

   Common CI commands by stack:

   | Stack | Typical local CI command |
   |-------|--------------------------|
   | Python (make) | `make ci` |
   | Python (bare) | `uv run pytest` / `pytest` |
   | Node.js | `npm test` / `npm run ci` |
   | Go | `go test ./...` |
   | Rust | `cargo test` |

   If CI fails, **fix it before continuing** — do not skip.

3. Commit (message describes what was fixed, not "fix review comments"):

   ```bash
   git commit -m "fix(...): ..."
   git push
   ```

---

### Step 5 — Re-review

Re-run the Step 3 agents on **files modified in this round**:

```bash
gh pr diff {{pr_number}} --name-only   # confirm scope (GitHub's view of the PR base)
```

Confirm all Critical / Important issues are resolved. If new issues appear, return to Step 4.

---

### Step 6 — CI Check

Wait for GitHub Actions to pass:

```bash
python3 ~/.agents/skills/pr-cycle-deep/scripts/wait_for_checks.py --pr {{pr_number}}
```

剛推送時 checks 可能尚未註冊（`gh pr checks --watch` 此時回 exit 1 與 `no checks reported`，與 CI 失敗無法區分），
所以改用有界輪詢的 `wait_for_checks.py`：exit 0 才是通過、1 是 CI 失敗、2 是逾時或無法判定（含 checks 始終未出現），
2 要回報 `[FAIL]` 並請人工確認，**不可當成通過**。

If CI fails:

1. Reproduce locally first (using the local CI command found in Step 4).
2. Fix, commit, push.
3. Wait for CI again.

Local CI is authoritative: when CI and local results differ, trust local output and check for environment differences (Python version, env vars, cache, etc.).

---

### Step 7 — Merge

### Pre-merge check: version bump

First detect whether this repo derives its versions at deploy time. Run it inside the PR checkout and
pass the PR head being merged, so the result is bound to that commit rather than the working tree.
Read the head SHA first:

```bash
gh pr view "{{pr_number}}" --json headRefOid -q .headRefOid
```

Then pass that SHA as `{{pr_head_sha}}` (run `git fetch` first if the commit is not local yet):

```bash
python3 ~/.agents/skills/pr-cycle-deep/scripts/detect_version_mode.py --rev "{{pr_head_sha}}"
```

The first stderr line is `evaluated: <SHA>`; if it is not `{{pr_head_sha}}`, treat the result as `ask`.

| Detector result | Action |
|-----------------|--------|
| exit 0, stdout `skip` | **Do not ask.** Every git-tracked version file is the `0.0.0` placeholder: versions are derived at deploy time and PRs never bump them. Confirm the PR title's conventional type is right (it drives the derived version), tell the user `version bump skipped` with the detector's stderr lines, then still ask one merge go-ahead question (`version bump skipped — merge now?`). Only the version-bump question is dropped; this is the last human stop before `gh pr merge`, so the merge confirmation stays |
| exit 0, stdout `ask` | Ask as below |
| any non-zero exit | Ask as below and show the detector's full stderr; never treat it as `skip` |

When the detector says `ask`, before running `gh pr merge`, pause and ask the user:

> Does this change require a version bump?
>
> - **Yes** → run [`/bump-version`](../bump-version/SKILL.md) first (commits version files + CHANGELOG + git tag + push on the feature branch).
>   After that, **return to the previous step and wait for CI to go green** (new commit triggers a new CI run), then come back here to continue merging.
>   Note: after `--squash` merge the git tag points to the feature branch HEAD, not the main merge commit; if you need the tag on main, re-tag on main after merging.
> - **No** → confirm and proceed to merge.
> - **Unsure** → describe the change; the agent evaluates and suggests a bump type, then **waits for user confirmation** before running `/bump-version` or proceeding.

Decision guide (agent may pre-evaluate before asking):

| Change type | Recommendation |
|-------------|----------------|
| Pure internal refactor, tests, CI config | Usually no bump needed |
| Bug fix, doc fix, performance, compatibility | patch |
| New feature, new API (backward-compatible) | minor |
| Breaking change (API-incompatible) | major |

(This guide is for quick assessment only; full definition in [`/bump-version`](../bump-version/SKILL.md) Step 1.)

Only proceed to `gh pr merge` after either (a) the detector exited 0, printed `skip`, its `evaluated:` line
equals `{{pr_head_sha}}`, and the user confirmed the merge, or (b) the user explicitly says "no bump needed" or "I've run `/bump-version`".
If the user says "I've run `/bump-version`", confirm the bump commit was pushed to remote:

```bash
git fetch
```

```bash
git log --oneline -3 '@{upstream}'
```

Confirm that one of the last 3 commits matches `chore(release): v*` format; if not, prompt the user to complete `/bump-version` Step 4 (push) before continuing.
Extract the version tag from that commit message (e.g. `v1.2.3`) and confirm that tag was pushed to remote (commit push and tag push are independent operations; tags may silently not be pushed):

```bash
git ls-remote --tags origin 'refs/tags/v<TAG_VERSION>'
```

(e.g. `git ls-remote --tags origin 'refs/tags/v1.2.3'`)
Confirm the output contains the exact version tag, not just older tags; if empty, prompt the user to run `git push --tags`.

> **If the target repo has tag-triggered CI/CD** (e.g. automatic GitHub Release on tag push):
> the git tag is pushed before the merge and may trigger a production deployment. Evaluate the
> risk before continuing, or re-tag on main after merging instead.

---

After CI is fully green, squash merge pinned to the head the version-bump check evaluated:

```bash
gh pr merge {{pr_number}} --squash --delete-branch --match-head-commit "{{pr_head_sha}}"
```

If GitHub rejects it because the head moved, re-read the head and redo the version-bump check; never retry without `--match-head-commit`.

---

## Troubleshooting

<!-- KEEP IN SYNC WITH ../pr-cycle-deep/SKILL.md (same FAQ row for pr-test-analyzer anti-patterns). If you update one, update both. -->

| Issue | How to handle |
|-------|---------------|
| How to avoid the three pr-test-analyzer traps (fake test / presence-only / no-CI)? | Three anti-patterns to always check: (1) **Fake test** (inverse of mutation testing) — the test case logic has a silent bug; all cases PASS but some test action never fires (e.g. env-var override test takes the unset branch; empty value not actually exported, so it runs the same path as another case); "all green" masks a scenario never tested. Fix: mutation testing intuition — intentionally break one production line and check whether that test case **really** fails; if not, it's a fake test. (2) **Presence test ≠ contract test** — `grep function_name` confirming the function is called is the weakest form; if the invariant is "the function must be called **with the correct args**" (e.g. the deploy script must call the guard helper with the **correct default context**), the test must verify the full contract (`function_name <expected_arg>` paired), not just function name presence. (3) **Test not wired to CI = half-finished test** — submitting a test file with no CI / pre-commit / git-hook / `make test` trigger means regressions are only caught when an operator manually runs tests; operators rarely do this spontaneously. Fix: "wired to CI?" should be listed alongside "what to test" and "how to test" as the three required test-design elements. Choose the mechanism per tech stack: Python repos use pre-commit local hook + `files:` regex; TS/JS use husky / lefthook; Go / Rust use `make test` + CI workflow `step: run: make test`. Common requirement: changing production code triggers tests automatically. |
| Step 3 agents have no git diff to read | Run Step 1 to create a branch/PR first |
| Step 7 `gh pr merge` blocked by a protect-push (or similar) PreToolUse hook | The agent cannot merge in repos with a merge-blocking hook. Ask the user to run it themselves: `! gh pr merge {{pr_number}} --squash --delete-branch --match-head-commit "{{pr_head_sha}}"`. Also run it from the main repo directory, not a linked worktree (worktree merge fails with `'main' is already used by worktree`) |
| Cannot find local CI command | Read `Makefile` / `package.json` / `pyproject.toml`, or ask the user |
| Linter fails | Check the tool's `--fix` option (ruff: `ruff check --fix`; eslint: `--fix`; gofmt: auto-format) |
| Type checker fails | Check untyped third-party lib config (mypy: `follow_imports = skip`; tsc: add `@types/<pkg>` or set `skipLibCheck: true`) |
| Security scanner fails | Add the tool's ignore comment (bandit: `# nosec BXXX`), and explain the reason in the PR |
| Re-review finds new issues | Return to Step 4; do not merge directly |
| CI and local results differ | Trust local CI; compare tool versions and env vars between CI and local |
| Want to skip a review agent | Allowed, but explain the reason |
| SDD project needs spectra archive + Jira sync | Use `/pr-cycle-deep` instead, which includes post-merge spectra archive and Jira sync steps |
| User skipped bump but needs a version tag later | Create a release branch, run [`/bump-version`](../bump-version/SKILL.md) on it, then open a PR to merge into main (CI pass + CHANGELOG confirmed is sufficient; no full review cycle needed; if main has new commits, CHANGELOG may include extra entries — verify manually) |
