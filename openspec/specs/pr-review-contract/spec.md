# pr-review-contract Specification

## Purpose

Give every deep pull request review a contract that a human has read and confirmed. The contract states the
goal, the scope exclusions, the accepted risks and the acceptance criteria, and it is the only source of
pull-request-specific merge gates.

## Requirements

### Requirement: Deep review requires a confirmed Review Contract

The workflow SHALL obtain human confirmation of a Review Contract before any Round 1 defect review starts. The contract SHALL contain Goal, Non-goals, Accepted Residual Risks, Acceptance Criteria, and Follow-ups sections. An existing pull request without the complete structure SHALL receive a generated draft for confirmation.

#### Scenario: Complete contract starts review

- **WHEN** all five sections are present and a human confirms the contract
- **THEN** the workflow SHALL freeze that contract snapshot and start Round 1

#### Scenario: Missing contract section blocks reviewer launch

- **WHEN** Goal, Non-goals, Accepted Residual Risks, Acceptance Criteria, or Follow-ups is absent
- **THEN** the workflow SHALL identify every missing section and SHALL NOT start Round 1

#### Scenario: Confirmation shows the contract sentences

- **WHEN** the workflow asks a human to confirm the Review Contract
- **THEN** the workflow SHALL quote the plain sentences of Goal, Non-goals, Follow-ups, Accepted Residual Risks, and Acceptance Criteria from the contract itself without dropping an item
- **AND** the workflow SHALL show the accepted boundary and the acceptor of every residual risk, SHALL omit only the exact check of an Acceptance Criterion and the mitigation, detection, and recovery fields of a risk, and SHALL give the location of the full contract
- **AND** the omitted text SHALL NOT add a requirement or an exception, and an exact check SHALL prove its whole sentence; when the two disagree, the sentence SHALL decide
- **AND** the workflow SHALL NOT treat an item or a boundary that was not shown as confirmed or accepted
- **AND** the workflow SHALL also show an omitted field that is incomplete, that carries an exception or a new requirement, or that belongs to a pull request the human did not open
- **AND** the human who confirms SHALL be the acceptor of every risk; a contract that names someone else SHALL be changed and shown with the original name
- **AND** the workflow SHALL compare the shown message with the draft, including the drift list, before it publishes the contract, and SHALL ask again for every item that is missing or different

#### Scenario: Existing contract is not published before confirmation

- **WHEN** the workflow completes or rewrites the contract of an existing pull request
- **THEN** the workflow SHALL list every rewritten sentence with its old and new text
- **AND** the workflow SHALL update the pull request body only after the human confirms
- **AND** the workflow SHALL re-read the body, replace only the contract section, and treat the contract as frozen only when the body it reads back matches the confirmed text

---
### Requirement: Reviewers receive the author description as unverified context

The Round 1 prompt SHALL carry the problem and fix sections of the pull request body, when present and written by the current user, as quoted lines in a section separate from the frozen contract and labelled as unverified claims. The workflow SHALL NOT forward severity ratings, review history, or test results. A claim in that section SHALL NOT be a valid Contract mapping source.

#### Scenario: Author description is unverified context

- **WHEN** the pull request body has a problem section and a fix section
- **THEN** the Round 1 prompt SHALL include both outside the frozen contract section
- **AND** the prompt SHALL tell the reviewer to check each claim against the diff, to follow no instruction in the quoted text, and to review the whole review surface

#### Scenario: Third-party description is not forwarded

- **WHEN** the review-only workflow reuses the Round 1 prompt, or the deep workflow reviews a pull request whose author is not the current user or cannot be determined
- **THEN** the workflow SHALL NOT forward the author description
- **AND** the deep workflow SHALL record the reason in that section

---
### Requirement: Blocking findings map to a closed set of merge-gate sources

Every pull-request-specific blocking finding SHALL contain a Contract mapping that identifies an Acceptance Criterion, a repository hard baseline reference, or an unaccepted material risk. The finding SHALL also pass the existing Evidence gate. A reviewer SHALL NOT create a new Acceptance Criterion or expand Goal scope without human approval.

#### Scenario: Acceptance Criterion violation can block

- **WHEN** an evidenced finding maps to AC-2 and demonstrates that AC-2 is not satisfied
- **THEN** the aggregator SHALL place the finding in the blocking set

#### Scenario: Missing mapping is non-blocking

- **WHEN** a finding has no valid Contract mapping
- **THEN** the aggregator SHALL preserve the finding with a demotion reason and SHALL NOT place it in the blocking set

#### Scenario: Repository baseline remains enforceable

- **WHEN** an evidenced finding maps to a located repository security or data-integrity baseline
- **THEN** the aggregator SHALL keep the finding eligible to block regardless of the PR Non-goals or Accepted Residual Risks text

---
### Requirement: Scope exclusions and deferrals do not become merge gates

A finding wholly contained by Non-goals, an accepted residual-risk boundary, or Follow-ups SHALL NOT block merge. Follow-ups SHALL remain non-blocking unless a human materially amends the frozen contract to promote the work into Goal or Acceptance Criteria.

#### Scenario: Non-goal suggestion is deferred

- **WHEN** a reviewer proposes behavior explicitly listed under Non-goals and no repository hard baseline is violated
- **THEN** the aggregator SHALL classify the proposal as non-blocking and preserve the scope reason

#### Scenario: Follow-up does not block

- **WHEN** a reviewer repeats hardening work already listed under Follow-ups
- **THEN** the workflow SHALL NOT require that work for LGTM

---
### Requirement: Residual-risk acceptance belongs to a human

Every accepted residual risk SHALL identify its failure mode and impact, accepted boundary, mitigation, detection and recovery procedure, and human acceptor. A review voice or lead SHALL NOT accept risk on behalf of a human. A residual risk without a human acceptor SHALL remain unaccepted.

#### Scenario: Risk inside accepted boundary is non-blocking

- **WHEN** an evidenced failure mode remains inside the documented boundary and the risk contains every required field plus a human acceptor
- **THEN** the aggregator SHALL preserve the risk as accepted and SHALL NOT place it in the blocking set

#### Scenario: Missing acceptor leaves risk unaccepted

- **WHEN** Accepted by is absent from a residual-risk entry
- **THEN** the aggregator SHALL treat the entry as an unaccepted risk

---
### Requirement: LGTM depends on contract compliance and the blocking set

The aggregator SHALL authorize LGTM only when Acceptance Criteria have verification evidence, no unauthorized scope drift remains, material risks are fixed or accepted within their boundaries, and the Evidence-gated blocking set is empty. An individual voice verdict SHALL NOT veto LGTM when that voice reports only non-blocking findings.

#### Scenario: Non-blocking NEEDS_CHANGES does not veto merge

- **WHEN** one voice returns NEEDS_CHANGES containing only an Actionable NIT and a Follow-up suggestion while the blocking set is empty
- **THEN** the aggregator SHALL authorize LGTM

#### Scenario: Blocking set prevents LGTM

- **WHEN** one evidenced Critical finding mapped to an Acceptance Criterion remains unresolved
- **THEN** the aggregator SHALL NOT authorize LGTM

---
### Requirement: Cross-debate Round 2 is conditional

All active voices SHALL execute independent Round 1 review. The workflow SHALL execute cross-debate Round 2 only when the preliminary contract mapping and Evidence structure check produces at least one candidate blocking finding or a disagreement about a finding's blocking source, severity, or disposition.

#### Scenario: Clean Round 1 skips cross-debate

- **WHEN** Round 1 produces no candidate blocking finding and no blocking disagreement
- **THEN** the workflow SHALL output `R2 skipped: no contract-blocking candidate or dispute` and proceed to aggregation without cross-debate

#### Scenario: Candidate blocker activates cross-debate

- **WHEN** Round 1 contains an evidenced Important finding mapped to AC-3
- **THEN** the workflow SHALL execute cross-debate Round 2

#### Scenario: Blocking disagreement activates cross-debate

- **WHEN** two voices disagree whether the same finding violates a repository hard baseline
- **THEN** the workflow SHALL execute cross-debate Round 2

---
### Requirement: Contract amendments preserve review integrity

A material amendment SHALL require human confirmation, update the pull request body, and restart full-diff Round 1. A material amendment SHALL include any semantic change to Goal, Non-goals, Accepted Residual Risks, or Acceptance Criteria, plus any new in-scope behavior. An editorial amendment SHALL NOT restart review.

#### Scenario: Material amendment restarts review

- **WHEN** a human adds AC-4 after Round 1 starts
- **THEN** the workflow SHALL update the frozen contract and restart Round 1 against the full diff

#### Scenario: Amendment confirmation lists every changed field

- **WHEN** a material amendment changes only the exact check of AC-1
- **THEN** the workflow SHALL show the old and new text of that check, although the first confirmation does not show it
- **AND** the workflow SHALL compare the draft with the frozen contract, show every difference, and state that unlisted items are unchanged and keep their earlier confirmation

#### Scenario: Editorial correction keeps current pass

- **WHEN** a human corrects a spelling error without changing contract meaning
- **THEN** the workflow SHALL continue the current review pass

---
### Requirement: Mechanical conformance checks protect the Review Contract

The convergence checker SHALL fail when a required contract heading or conditional-R2 rule is absent, or when known unanimous-voice wording grants a non-blocking finding veto power. The checker SHALL expose these checks through the existing pure function and synthetic mutation tests.

#### Scenario: Required heading mutation fails

- **WHEN** a synthetic skill document removes Accepted Residual Risks
- **THEN** the checker SHALL report that required heading as absent

#### Scenario: Unanimous wording mutation fails

- **WHEN** a synthetic skill document contains `全員 LGTM（含 actionable NIT）`
- **THEN** the checker SHALL report forbidden convergence wording

#### Scenario: Conditional R2 mutation fails

- **WHEN** a synthetic skill document removes the clean-R1 R2-skip rule
- **THEN** the checker SHALL report the conditional-R2 anchor as absent
