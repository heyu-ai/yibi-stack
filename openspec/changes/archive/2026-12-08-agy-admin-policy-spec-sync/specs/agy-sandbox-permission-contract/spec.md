## ADDED Requirements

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

### Requirement: Wrappers report admin-policy exit 3 before the timeout check

`agy-r1-stage1.sh` and `agy-r2.sh` SHALL check for helper exit 3 after the working-tree audit and before invoking `agy_print_timeout.py`. On exit 3 each wrapper SHALL print a `[FAIL]` diagnostic instructing the lead to mark the agy voice unavailable without rerunning, and SHALL exit 3, even when the elapsed time exceeds `AGY_PRINT_TIMEOUT_SECS`. An exit 3 SHALL NOT be rewritten to 124 and SHALL NOT quarantine output as `*.timeout-partial*`. Each wrapper's header SHALL document exit 3, and SHALL document that 124 is also returned when an admin-policy denial leaves too little budget for the rerun; `mob-code-review-only` SKILL.md SHALL carry the same 124 explanation.

#### Scenario: wrapper-exit-3-wins-over-timeout -- Exit 3 past the budget is not reported as a timeout

**GIVEN** a test runtime copy in which `agy_isolate.py` is replaced by a stub that sleeps longer than `AGY_PRINT_TIMEOUT_SECS=1` and then exits 3
**WHEN** `agy-r1-stage1.sh` and `agy-r2.sh` each run
**THEN** `test_wrapper_admin_policy_exit_3_wins_over_timeout` MUST observe each wrapper exit 3
  AND stderr MUST contain the instruction to mark agy unavailable
  AND no `*.timeout-partial*` file MUST exist in the review directory
  AND replacing the wrapper's exit-3 condition with a condition that never matches MUST make the test fail
