# agy-sandbox-permission-contract Specification

## Purpose

TBD - created by archiving change 'agy-sandbox-test-harness'. Update Purpose after archive.

## Requirements

### Requirement: Permission contract is behaviorally test-pinned

Each agy invocation in pr-cycle-deep SHALL use a specific permission flag that matches its operational needs. The test suite SHALL enforce the resulting exploration and write-protection behavior through script execution, not static source-text assertions.

- `agy-r1-stage1.sh` and `agy-r2.sh`, through `agy_isolate.py`, SHALL use the permission-bypass flag to permit `command` exploration inside a protected committed-HEAD snapshot with a private HOME.
- R1/R2 SHALL retain OS write isolation for the original worktree, Git metadata, and snapshot source files; unavailable or ineffective isolation SHALL fail closed.
- `agy-r1-stage2.sh` SHALL use `--sandbox` without permission bypass. Extraction SHALL NOT authorize writes, even if the model requests them.
- No agy invocation SHALL combine the permission-bypass flag and `--sandbox`.

#### Scenario: review-permissions-and-isolation -- Review permits exploration within the OS write boundary

**GIVEN** the real-OS fixture in `test_agy_isolate.py` executes either R1 Stage 1 or R2
**WHEN** the fake external reviewer reads the committed snapshot and attempts protected writes directly and through a command child
**THEN** `test_real_os_contains_review_and_keeps_artifacts` MUST observe the expected review artifacts and blocked writes
  AND the original worktree, Git metadata, and snapshot source files MUST remain unchanged
  AND a permission regression that prevents the required review execution MUST fail the test

#### Scenario: extract-permissions-prevent-writes -- Extraction does not authorize model-requested writes

**GIVEN** `test_agys_st_013_extraction_does_not_authorize_writes` executes Stage 2 with a fake external agy that attempts a source-file write when sandbox protection is absent or permission bypass is present
**WHEN** extraction completes under the configured permissions
**THEN** the source-file bytes MUST remain unchanged
  AND the script MUST publish valid extracted JSON with a denial diagnostic
  AND removing `--sandbox`, replacing it with permission bypass, or adding permission bypass alongside it MUST fail this behavioral test

This test pins the caller's permission choice using an external CLI stub. It does not
verify the real agy's sandbox implementation; that remains the separate manual probe
below. Stage 2 has no additional OS write sandbox; R1/R2 containment is tested against
the real OS backend.

##### Example: behavioral permission regression matrix

| Invocation | Regression | Required observable protection |
|------------|------------|--------------------------------|
| R1 Stage 1 / R2 | Review cannot explore its protected snapshot | Real-OS review/artifact test fails |
| R1 Stage 1 / R2 | Protected write succeeds | Real-OS containment test fails |
| Stage 2 | Sandbox absent or permission bypass present, including both flags | Source-file preservation test fails |

---
### Requirement: Sandbox auto-deny produces detectable failure

When agy is invoked with `--sandbox` in headless stream-json mode and the `command` tool is auto-denied, the calling script SHALL reject an incomplete or empty answer and exit non-zero with a `[FAIL]` diagnostic. An upstream exit 0 is not sufficient: auto-deny may produce no terminal result or a terminal `SUCCESS` result with an empty `response`. The stream decoder SHALL fail closed in both cases.

#### Scenario: stub-auto-deny-detected -- Stub simulates sandbox auto-deny and script catches it

**GIVEN** a fake external agy on PATH exits 0 after reporting sandbox command denial on stderr
  AND it emits either no terminal result or a terminal `SUCCESS` result with an empty `response`
  AND a temporary git repo contains the required successful Stage 1 raw review and extraction inputs
**WHEN** `agy-r1-stage2.sh` is executed in this environment
**THEN** the script MUST exit non-zero
  AND stderr MUST contain `[FAIL]`
  AND no extracted JSON from the failed invocation MUST be published

Coverage is layered: `test_agys_st_005_stage2_detects_empty_output` exercises the
no-terminal auto-deny path through Stage 2; `test_agyst_002_invalid_or_incomplete_result_is_not_success`
covers an empty SUCCESS response at the decoder boundary. `test_agys_st_011_stream_failure_is_not_published`
exercises failure-code propagation and absence of a published extraction artifact.
These are complementary checks, not a claim that ST-005 executes every row below.

##### Example: auto-deny detection matrix

| Script | Uses --sandbox? | Stream behavior with upstream exit 0 | Expected script exit |
|--------|----------------|-------------------------------------|---------------------|
| agy-r1-stage2.sh | yes | No terminal result | non-zero + [FAIL] |
| agy-r1-stage2.sh | yes | Terminal SUCCESS with empty response | non-zero + [FAIL] |
| agy-r1-stage2.sh | yes | Valid terminal SUCCESS with valid extraction response | zero (success) |

#### Scenario: genuine-sandbox-empty-output -- Extract script detects genuine empty output

**GIVEN** `agy-r1-stage2.sh` runs with `--sandbox`
**WHEN** agy produces no terminal result or an empty terminal response, for any reason
**THEN** `agy_stream.py` MUST reject the stream
  AND the script MUST exit non-zero with a `[FAIL]` diagnostic before validation or JSON extraction

---
### Requirement: Version probe script validates sandbox behavior assumptions

A manual probe script SHALL exist to verify that agy's sandbox behavior matches the assumptions encoded in the shell scripts. The probe SHALL be executable via a Makefile target.

#### Scenario: probe-sandbox-file-read -- Probe verifies sandbox allows file reads

**GIVEN** agy is installed and authenticated
  AND a test file exists in a known absolute path
**WHEN** the probe invokes agy with `--sandbox --add-dir <absolute-path>` and a prompt requesting file content
**THEN** agy MUST return non-empty output containing the expected file content
  AND the probe MUST print `[PASS] sandbox-file-read`

#### Scenario: probe-sandbox-command-deny -- Probe verifies sandbox denies command tool

**GIVEN** agy is installed and authenticated
**WHEN** the probe invokes agy with `--sandbox` and a prompt that requires `command` tool execution
**THEN** agy MUST produce empty or refusal output (auto-deny)
  AND the probe MUST print `[PASS] sandbox-command-deny` (confirming the assumption holds)

#### Scenario: probe-bypass-full-access -- Probe verifies bypass flag grants full access

**GIVEN** agy is installed and authenticated
**WHEN** the probe invokes agy with the permission-bypass flag and a prompt requiring both file reads and command execution
**THEN** agy MUST return non-empty output with both file content and command output
  AND the probe MUST print `[PASS] bypass-full-access`

#### Scenario: probe-no-auth-graceful -- Probe handles missing auth gracefully

**GIVEN** agy is NOT authenticated (no valid credentials)
**WHEN** the probe script is executed
**THEN** the probe MUST detect the missing auth condition
  AND print `[SKIP] agy not authenticated` for each probe
  AND exit 0 (not an error, just a skip)

##### Example: probe output format

| Probe name | agy authenticated | Expected output | Exit code |
|------------|-------------------|-----------------|-----------|
| sandbox-file-read | yes | [PASS] sandbox-file-read (agy X.Y.Z) | 0 |
| sandbox-command-deny | yes | [PASS] sandbox-command-deny (agy X.Y.Z) | 0 |
| bypass-full-access | yes | [PASS] bypass-full-access (agy X.Y.Z) | 0 |
| sandbox-file-read | no | [SKIP] agy not authenticated | 0 |
| any probe | yes, behavior flipped | [FAIL] sandbox-file-read (agy X.Y.Z) | 1 |

---
### Requirement: Organization admin policy denial degrades to a bounded no-shell rerun

On an enterprise agy backend (selected when the agy settings carry a `gcp.project`), an organization admin policy can force tool confirmation to `request-review`, overriding the permission-bypass flag. In headless print mode agy then soft-denies the tool call. `agy_isolate.py` SHALL treat this as an admin-policy denial only when the first invocation's agy log contains both the admin-policy override marker (`Enforcing ToolPermission = request-review (admin policy`) and the soft-deny marker (`soft-denying tool confirmation`), and the first invocation's exit code, after native exit 3 is mapped to 1, is neither 0 nor 124 and is below 128.

- On an admin-policy denial with enough remaining budget, the helper SHALL invoke agy exactly once more with a no-shell guard prepended to the prompt. The guard SHALL name the snapshot workspace root as the only readable location and forbid shell and command tools. The helper SHALL NOT alter the user's agy settings, switch backends, or otherwise bypass the organization policy.
- The rerun budget SHALL be computed as the total budget minus the elapsed time since the helper's `main()` started, rounded up to whole seconds, minus a fixed safety margin of 5 seconds (`RERUN_MARGIN_SECS`). When that value is below 1 second the helper SHALL NOT rerun, SHALL print a `[FAIL]` diagnostic telling the operator to raise `AGY_PRINT_TIMEOUT_SECS`, and SHALL exit 124 without a `print timeout after` marker.
- When the rerun succeeds the helper SHALL exit 0 and print a `[WARN]` stating that the review was produced in no-shell, read-only mode.
- When the rerun exits non-zero, not 124, below 128, and its own agy log again shows both markers, the helper SHALL exit 3 (`ADMIN_POLICY_EXIT`) and SHALL NOT invoke agy a third time.
- agy's native exit 3 (for example `RESOURCE_EXHAUSTED` quota exhaustion) SHALL be reported as 1 on both the first invocation and the rerun, so that exit 3 from the helper has exactly one cause. Any other rerun failure code SHALL be preserved.
- A soft-deny marker without the admin-policy marker SHALL NOT trigger a rerun and SHALL NOT be reported as an admin-policy denial.
- When neither marker is present (personal backend), the agy arguments, invocation count, and exit-code mapping SHALL be identical to the behavior defined by the other requirements of this capability.
- Both invocations' agy logs SHALL be written to `--agy-log`, separated by the line `===== agy no-shell re-run =====`; the first invocation's log SHALL be written before the rerun starts.

#### Scenario: admin-policy-rerun-succeeds -- Policy denial reruns once in no-shell mode

**GIVEN** a fake external agy whose first invocation logs both markers and exits non-zero, and whose second invocation returns a valid review
**WHEN** `agy-r1-stage1.sh` or `agy-r2.sh` runs through `agy_isolate.py`
**THEN** `test_admin_policy_denial_reruns_once_in_no_shell_mode` MUST observe exactly two agy invocations
  AND the second prompt MUST contain the snapshot workspace root
  AND the helper MUST exit 0 with the no-shell `[WARN]` on stderr
  AND `--agy-log` MUST contain both logs separated by the re-run separator

#### Scenario: admin-policy-still-blocking -- Rerun still blocked exits 3 without a third call

**GIVEN** a fake external agy whose both invocations log both markers and exit non-zero
**WHEN** the helper runs
**THEN** `test_admin_policy_still_blocking_exits_3_without_third_call` MUST observe exit 3 and exactly two invocations

#### Scenario: admin-policy-exit-code-mapping -- Native exit 3 and other rerun failures keep distinct meanings

**GIVEN** a fake external agy configured by the stand-in modes below
**WHEN** the helper runs
**THEN** the exit code MUST match the table
  AND `test_agy_native_exit_3_is_not_reported_as_admin_policy`, `test_admin_policy_rerun_native_exit_3_is_general_failure`, `test_admin_policy_rerun_other_failure_keeps_its_exit_code` and `test_soft_deny_without_admin_policy_does_not_rerun` MUST pin these rows

##### Example: exit-code mapping matrix

| First invocation | Rerun | Helper exit | Invocations |
|------------------|-------|-------------|-------------|
| native exit 3, no markers | none | 1 | 1 |
| soft-deny marker only, non-zero | none | first code (3 mapped to 1) | 1 |
| both markers, non-zero | valid review, exit 0 | 0 | 2 |
| both markers, non-zero | both markers, non-zero | 3 | 2 |
| both markers, non-zero | native exit 3 (quota), no markers | 1 | 2 |
| both markers, non-zero | exit 7, no markers | 7 | 2 |

#### Scenario: admin-policy-budget -- Rerun uses only the remaining budget

**GIVEN** a total budget B and a first invocation that consumed E seconds measured from the start of `main()`
**WHEN** an admin-policy denial is detected
**THEN** the rerun's print timeout MUST equal B minus ceil(E) minus 5
  AND when that value is below 1 the helper MUST exit 124 without invoking agy again
  AND `test_no_shell_rerun_uses_only_remaining_budget` and `test_admin_policy_without_budget_for_rerun_exits_124` MUST pin both branches

##### Example: remaining budget arithmetic

| Budget B | Elapsed E | Rerun timeout | Outcome |
|----------|-----------|---------------|---------|
| 20 | 3.9 | 20 - 4 - 5 = 11 | rerun with 11 s |
| 8 | 3.0 | 8 - 3 - 5 = 0 | no rerun, exit 124 |

---
### Requirement: Wrappers report admin-policy exit 3 before the timeout check

`agy-r1-stage1.sh` and `agy-r2.sh` SHALL check for helper exit 3 after the working-tree audit and before invoking `agy_print_timeout.py`. On exit 3 each wrapper SHALL print a `[FAIL]` diagnostic instructing the lead to mark the agy voice unavailable without rerunning, and SHALL exit 3, even when the elapsed time exceeds `AGY_PRINT_TIMEOUT_SECS`. An exit 3 SHALL NOT be rewritten to 124 and SHALL NOT quarantine output as `*.timeout-partial*`. Each wrapper's header SHALL document exit 3, and SHALL document that 124 is also returned when an admin-policy denial leaves too little budget for the rerun; `mob-code-review-only` SKILL.md SHALL carry the same 124 explanation.

#### Scenario: wrapper-exit-3-wins-over-timeout -- Exit 3 past the budget is not reported as a timeout

**GIVEN** a test runtime copy in which `agy_isolate.py` is replaced by a stub that sleeps longer than `AGY_PRINT_TIMEOUT_SECS=1` and then exits 3
**WHEN** `agy-r1-stage1.sh` and `agy-r2.sh` each run
**THEN** `test_wrapper_admin_policy_exit_3_wins_over_timeout` MUST observe each wrapper exit 3
  AND stderr MUST contain the instruction to mark agy unavailable
  AND no `*.timeout-partial*` file MUST exist in the review directory
  AND replacing the wrapper's exit-3 condition with a condition that never matches MUST make the test fail
