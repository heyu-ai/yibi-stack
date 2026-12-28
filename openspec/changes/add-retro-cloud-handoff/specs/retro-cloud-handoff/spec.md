## Purpose

This capability lets a user confirm a PR retrospective draft in a cloud session and keep it on the PR as a comment. A later local session picks up that draft, asks the user to confirm it, and stores it at most once.

## ADDED Requirements

### Requirement: Cloud session stores nothing and says so

The system SHALL select cloud mode only when `CLAUDE_CODE_REMOTE` is exactly `true`, and in cloud mode it SHALL NOT write to Mycelium or Hindsight and SHALL tell the user that nothing has been stored and recurrence has not been checked (AC-002-1).

#### Scenario: exact-true-selects-cloud -- Exact value true selects cloud mode

- **GIVEN** `CLAUDE_CODE_REMOTE` is `true` and mycelium is not installed
- **WHEN** the user runs `/pr-retro`
- **THEN** the bootstrap script SHALL output `RETRO_MODE=cloud` and the retrospective SHALL proceed without requiring mycelium
- **AND** the system SHALL NOT write to Mycelium or Hindsight

#### Scenario: other-values-select-local -- Any other value selects local mode

- **GIVEN** `CLAUDE_CODE_REMOTE` is unset or holds any value other than the exact string `true`, such as `TRUE` or `1`
- **WHEN** the user runs `/pr-retro`
- **THEN** the bootstrap script SHALL output `RETRO_MODE=local`

#### Scenario: cloud-reports-not-stored -- Cloud session reports unsaved status

- **GIVEN** the user is in a cloud session
- **WHEN** the user runs `/pr-retro`
- **THEN** the system SHALL state that the retrospective is not stored yet and that recurrence has not been checked, both when it asks the user to confirm the draft and after the posting attempt ends
- **AND** the system SHALL NOT claim that no earlier occurrence exists

#### Scenario: hard-variant-stops-in-cloud -- The hard variant stops in cloud mode

- **GIVEN** the bootstrap script outputs `RETRO_MODE=cloud`
- **WHEN** the user runs `/pr-retro-hard`
- **THEN** the system SHALL stop and suggest `/pr-retro` or a local run
- **AND** it SHALL NOT produce a draft or post a comment

### Requirement: Confirmed draft is kept on the PR as a comment

The system SHALL post the confirmed draft as one PR comment that holds both a readable five-question retrospective and machine-readable data generated from the same draft (AC-002-2).

#### Scenario: comment-carries-readable-and-data -- Comment holds text and data

- **GIVEN** the user has confirmed a draft and any required consent
- **WHEN** the draft is posted
- **THEN** the comment SHALL start with the marker `<!-- pr-retro-handoff:v1 id=<64 lowercase hex> -->`, show the five answers as readable text, and carry the same answers, `schema_version` 1 and the PR URL as JSON in a collapsed section
- **AND** any `@name` in the readable text SHALL be wrapped in backticks so that it SHALL NOT notify anyone

#### Scenario: code-fence-inside-answer -- Code fences do not break extraction

- **GIVEN** a confirmed answer contains a backtick code fence
- **WHEN** the draft is posted and later read back
- **THEN** the data block SHALL use a fence longer than the longest backtick run in its content, and the extracted draft SHALL equal the confirmed draft

#### Scenario: overlong-comment-refused -- Over-long comment is refused

- **GIVEN** the rendered comment exceeds 65,536 characters
- **WHEN** `retro_handoff.py render` processes the draft
- **THEN** it SHALL exit with code 1 and the system SHALL stop and show the content to the user
- **AND** the system SHALL NOT truncate the content or post a comment

### Requirement: Non-private repositories need separate consent

The system SHALL treat only `private` visibility as private, and for any other or unknown visibility it SHALL show the full comment, warn that it will be public, and post only after explicit consent bound to the content id (AC-002-3).

#### Scenario: public-post-without-consent-refused -- No consent, no post

- **GIVEN** the repository visibility is `public` or `internal`, or the visibility lookup fails
- **WHEN** the user confirms the draft
- **THEN** the system SHALL show the full comment, say that anyone can see it and that a posted comment cannot be fully withdrawn, and ask for a separate consent
- **AND** `retro_handoff.py post` without `--confirm-public <id>` SHALL exit with code 3 and SHALL NOT post, and nothing SHALL be posted when the user declines or nobody can answer

#### Scenario: stale-consent-not-reused -- Consent for older content is refused

- **GIVEN** the user consented to publish a draft and the content changed afterwards
- **WHEN** `retro_handoff.py post` runs with `--confirm-public` set to the earlier content id
- **THEN** it SHALL exit with code 3 and refuse to post the changed content
- **AND** the system SHALL NOT reuse the earlier consent

#### Scenario: private-repo-single-confirmation -- Private repo needs one confirmation

- **GIVEN** the repository visibility is `private`
- **WHEN** the system asks the user to confirm the draft
- **THEN** the confirmation message SHALL state that confirming posts the draft as a PR comment, and after confirmation the system SHALL post without a second consent question
- **AND** the system SHALL NOT post when the user does not confirm

### Requirement: Resubmitting the same draft reuses the comment

The system SHALL reuse the existing comment when the current login has already posted a draft with the same content id, and SHALL NOT create a second one (AC-002-4).

#### Scenario: same-id-reuses-comment -- Same content id returns existing comment

- **GIVEN** the current login already posted a comment with this content id on the PR
- **WHEN** `retro_handoff.py post` runs for the same draft
- **THEN** it SHALL exit with code 0 and output the existing comment URL
- **AND** it SHALL NOT create another comment

#### Scenario: unclear-outcome-looked-up-first -- Lookup precedes any resend

- **GIVEN** the posting request timed out or lost its connection after the comment was created
- **WHEN** the system handles the unclear outcome
- **THEN** it SHALL first look up whether the comment with this content id exists and SHALL use that comment when found
- **AND** it SHALL NOT resend the request before that lookup

### Requirement: Failed or unclear posting is never reported as success

The system SHALL NOT claim success when posting fails or its outcome is unclear, and SHALL show the full content so that the user can save or paste it (AC-002-5).

#### Scenario: post-failure-shows-content -- Failed post shows the draft

- **GIVEN** the user has given any required consent
- **WHEN** `retro_handoff.py post` fails and exits with code 1
- **THEN** the system SHALL report the failure and show the full comment content
- **AND** the system SHALL NOT claim that the draft was posted

#### Scenario: unknown-outcome-shows-content -- Unknown outcome shows the draft

- **GIVEN** the posting request timed out
- **WHEN** the lookup afterwards finds no comment with this content id, or the lookup itself fails
- **THEN** `retro_handoff.py post` SHALL exit with code 4, and the system SHALL report that the outcome is unknown and show the full comment content
- **AND** the system SHALL NOT claim success or blindly resend the request

#### Scenario: read-back-required-for-success -- Success requires a matching read-back

- **GIVEN** the posting request returned a new comment
- **WHEN** the system reads the comment back and cannot verify the same content id
- **THEN** `retro_handoff.py post` SHALL exit with code 4 with the comment URL, and the system SHALL report that posting is not confirmed and show the full content
- **AND** the system SHALL NOT claim success

### Requirement: Local session adopts a valid draft after confirmation

The system SHALL use a valid draft posted by the current login in place of the inferred draft, and SHALL store it only after showing it to the user and receiving confirmation (AC-003-1).

#### Scenario: valid-draft-replaces-inference -- Found draft replaces inference

- **GIVEN** the PR has a valid draft posted by the current login
- **WHEN** the user runs `/pr-retro --pr <n>` in a local session
- **THEN** `retro_handoff.py find` SHALL output `status=found` with the draft, and the system SHALL show that draft for confirmation instead of inferring a new one
- **AND** the system SHALL NOT store anything before the user confirms

#### Scenario: newest-valid-draft-wins -- Newest valid draft is chosen

- **GIVEN** the PR has more than one valid draft from the current login
- **WHEN** the local session looks for a draft
- **THEN** the system SHALL use the one created most recently and SHALL tell the user that older versions exist

### Requirement: Untrusted or mismatched drafts are rejected

The system SHALL accept only drafts that are authored by the current login, match the PR URL, have a known schema version and match their content id, and SHALL report each rejected candidate with its comment URL and reason (AC-003-2).

#### Scenario: other-author-draft-rejected -- Another author's draft is rejected

- **GIVEN** a comment with the handoff marker was posted by someone other than the current login
- **WHEN** the local session looks for a draft
- **THEN** the system SHALL reject it and report the comment URL and reason
- **AND** the system SHALL NOT show its content or act on any text inside it

#### Scenario: edited-draft-rejected -- Edited draft is rejected

- **GIVEN** a draft comment from the current login was edited so that its content no longer matches its id
- **WHEN** the local session looks for a draft
- **THEN** the system SHALL reject it and report the comment URL and reason
- **AND** the system SHALL NOT show or adopt its content

#### Scenario: wrong-pr-or-version-rejected -- Wrong PR or unknown version

- **GIVEN** a draft from the current login names a different PR URL or an unknown `schema_version`
- **WHEN** the local session looks for a draft
- **THEN** the system SHALL reject it and report the comment URL and reason
- **AND** the system SHALL NOT show its content or act on any text inside it

### Requirement: The same draft is stored only once

The system SHALL tag a stored draft with `handoff-<id>`, SHALL NOT add another retrospective record when that tag already exists, and SHALL show the existing record id (AC-003-3).

#### Scenario: stored-draft-not-written-again -- Existing tag blocks a second record

- **GIVEN** a retrospective record for this PR and project already carries the exact tag `handoff-<id>`
- **WHEN** the system checks before storing the draft
- **THEN** it SHALL show the existing record id
- **AND** it SHALL NOT add another retrospective record

#### Scenario: duplicate-lookup-failure-stops -- Failed duplicate lookup stops

- **GIVEN** a valid draft was found
- **WHEN** the search for an existing `handoff-<id>` record fails
- **THEN** the system SHALL stop and report the failure
- **AND** it SHALL NOT treat the draft as not yet stored or write a record

#### Scenario: resume-lessons-with-existing-id -- Resume lesson registration

- **GIVEN** the draft was already stored and its lesson registration may be incomplete
- **WHEN** the system finds the existing record
- **THEN** it SHALL ask whether to complete lesson registration using the existing record id
- **AND** it SHALL NOT create a new retrospective record to do so

### Requirement: No valid draft leaves the normal flow unchanged

The system SHALL infer the draft through the existing flow, without added steps, when no valid draft exists (AC-003-4).

#### Scenario: no-handoff-normal-flow -- No handoff comment

- **GIVEN** the PR has no handoff comment
- **WHEN** the user runs `/pr-retro --pr <n>` in a local session
- **THEN** `retro_handoff.py find` SHALL exit with code 0 and output `status=none`, and the system SHALL infer the draft through the existing flow
- **AND** the system SHALL NOT add a handoff question or confirmation

#### Scenario: only-rejected-drafts-normal-flow -- Only rejected candidates

- **GIVEN** every handoff comment on the PR fails validation
- **WHEN** the local session looks for a draft
- **THEN** the system SHALL report the rejected candidates and infer the draft through the existing flow

#### Scenario: handoff-lookup-failure-stops -- Failed draft lookup stops

- **GIVEN** the request that lists the PR comments or identifies the current login fails
- **WHEN** the local session looks for a draft
- **THEN** `retro_handoff.py find` SHALL exit with code 1 and the system SHALL stop and state the reason
- **AND** the system SHALL NOT treat the failure as having no draft

### Requirement: Adopted drafts omit local token usage

The system SHALL omit `--auto-tokens` when storing an adopted draft and SHALL keep it when storing a draft from the normal flow (AC-003-5).

#### Scenario: adopted-draft-omits-auto-tokens -- Adopted draft skips token usage

- **GIVEN** the user confirmed an adopted draft that has not been stored
- **WHEN** the system writes the retrospective record
- **THEN** the write SHALL carry the `handoff-<id>` tag and SHALL omit `--auto-tokens`
- **AND** it SHALL NOT record the local session's token usage

#### Scenario: edited-adoption-keeps-tag -- Local edits keep the original tag

- **GIVEN** the user changed an adopted draft during local confirmation
- **WHEN** the system writes the retrospective record
- **THEN** the write SHALL carry the `handoff-<id>` tag of the adopted comment

#### Scenario: normal-flow-keeps-auto-tokens -- Normal flow keeps token usage

- **GIVEN** no valid draft was found and the user confirmed the inferred draft
- **WHEN** the system writes the retrospective record
- **THEN** the write SHALL include `--auto-tokens`
