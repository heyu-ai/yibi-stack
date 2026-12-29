# retro-pr-context-read Specification

## Purpose

This capability reads the pull request identity and the context that a retrospective needs through REST requests only. Local sessions and cloud sessions share the same read path, so `/pr-retro` can produce a grounded draft in either environment.

## Requirements

### Requirement: Read PR context without GraphQL

When a PR number is given, the system SHALL read the PR URL, title, body, state, merge time, labels, added and deleted line counts, commits (SHA, headline, body, author date and author name), file list and AI reviewer comments without sending any GraphQL request. (AC-001-1)

#### Scenario: context-read-rest-only -- All context fields come from REST

- **GIVEN** an existing PR in a repository that the session can read
- **WHEN** `pr_context.py context --pr <n> --repo <owner>/<name>` runs
- **THEN** it SHALL exit 0 and print JSON with `url`, `title`, `body`, `state`, `mergedAt`, `labels`, `additions`, `deletions`, `commits`, `files` and `reviewer_comments`
- **AND** it SHALL NOT send any GraphQL request

#### Scenario: context-read-all-pages -- Multi-page lists are read completely

- **GIVEN** a PR whose commits, files and comments each span more than one page
- **WHEN** `pr_context.py context` reads that PR
- **THEN** `commits`, `files` and `reviewer_comments` SHALL include the matching entries from every page
- **AND** the output SHALL NOT be limited to the first page

#### Scenario: reviewer-comments-filtered -- Only AI reviewer comments are kept

- **GIVEN** a PR with comments from authors whose names contain `codex` or `claude` and comments from other authors
- **WHEN** `pr_context.py context` reads that PR
- **THEN** `reviewer_comments` SHALL contain the comments from authors whose names contain `codex` or `claude`
- **AND** `reviewer_comments` SHALL NOT contain comments from other authors

#### Scenario: context-commit-details -- Commits keep what a draft cites

- **GIVEN** a PR with a long commit headline, CRLF line endings and a commit body
- **WHEN** `pr_context.py context` reads that PR
- **THEN** each entry of `commits` SHALL contain the full `sha`, `headline`, `body`, `authoredDate` and `author` name
- **AND** `headline` and `body` SHALL NOT contain carriage returns, and the author email SHALL NOT be output

#### Scenario: context-output-segmentable -- Large output can be read in segments

- **GIVEN** a PR whose context is larger than one tool result
- **WHEN** the retrospective reads the context
- **THEN** `pr_context.py context` SHALL print the JSON over multiple lines
- **AND** the runbook SHALL require reading the whole saved output in segments before a draft is written

### Requirement: Report merged, closed and open states distinctly

The system SHALL report the PR state as `MERGED`, `CLOSED` or `OPEN`, and SHALL distinguish a merged PR from a PR closed without merging although REST reports both as `closed`. (AC-001-2)

#### Scenario: state-merged -- A merged PR is reported as MERGED

- **GIVEN** REST reports the PR with `state=closed` and `merged=true`
- **WHEN** `pr_context.py context` reads the PR
- **THEN** the output `state` SHALL be `MERGED`
- **AND** the output `state` SHALL NOT be `CLOSED`

#### Scenario: state-closed-unmerged -- A closed, unmerged PR stays CLOSED

- **GIVEN** REST reports the PR with `state=closed` and `merged=false`
- **WHEN** `pr_context.py context` reads the PR
- **THEN** the output `state` SHALL be `CLOSED`
- **AND** the output `state` SHALL NOT be `MERGED`

#### Scenario: state-open -- An open PR is reported as OPEN

- **GIVEN** REST reports the PR with `state=open`
- **WHEN** `pr_context.py context` reads the PR
- **THEN** the output `state` SHALL be `OPEN`
- **AND** the output `state` SHALL NOT be `CLOSED` or `MERGED`

### Requirement: Detect the PR from the current branch

When no PR number is given, the system SHALL use the single PR that corresponds to the current branch, and SHALL stop and ask for `--pr <n>` when no PR is found or the choice is ambiguous. (AC-001-3)

#### Scenario: detect-single-candidate -- A unique candidate is selected

- **GIVEN** the current branch has exactly one open PR, or is not the default branch of the target repository and has no open PR and exactly one closed or merged PR
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL print `PR_NUMBER=<n>` for that PR and exit 0
- **AND** the flow SHALL NOT ask the user for `--pr <n>`

#### Scenario: detect-undecidable-stops -- No unique candidate stops the flow

- **GIVEN** the current branch has no PR, several open PRs, or no open PR and several closed or merged PRs
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL exit 1 and the flow SHALL ask the user for `--pr <n>`
- **AND** it SHALL NOT select any candidate PR

#### Scenario: detect-fork-layout -- A PR opened from a fork is found

- **GIVEN** the `origin` remote is the fork, the `upstream` remote is the target repository, and the current branch has one open PR against the target
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL search the target repository for the branch owned by the `origin` owner
- **AND** it SHALL print `PR_NUMBER=<n>` for that PR and exit 0

#### Scenario: detect-renamed-owner -- A former owner name still finds the PR

- **GIVEN** the `origin` remote URL still uses the owner name from before the repository moved, and the current branch has one open PR
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL search with the current owner name, print `PR_NUMBER=<n>` for that PR and exit 0
- **AND** it SHALL NOT report that no PR exists because of the former name

#### Scenario: detect-tracking-mismatch-stops -- A branch that tracks something else stops

- **GIVEN** the current branch pushes to a remote other than `origin` (by `pushRemote`, `remote.pushDefault`, or else `branch.<name>.remote`, except `upstream` or `.` while tracking the default branch), or tracks a branch that is not the default branch and is not the same name on `origin`
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL exit 1 and ask for `--pr <n>`
- **AND** it SHALL NOT select a PR by the local branch name

#### Scenario: detect-tracking-default-branch -- A branch cut from the default branch keeps its local name

- **GIVEN** the current branch tracks the default branch of the target repository, or tracks the same name on `origin`
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL search with the local branch name

#### Scenario: detect-default-branch-history -- History on the default branch is not adopted

- **GIVEN** the current branch is the default branch of the target repository and it has no open PR
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL exit 1 and ask for `--pr <n>`
- **AND** it SHALL NOT select a closed or merged PR
- **AND** the default branch of the `origin` fork SHALL count the same way as the target repository's

### Requirement: Determine the repository from the PR URL

The system SHALL determine the repository of a PR from the actual PR URL, and SHALL still ask the user to confirm the project when the current directory repository differs or cannot be resolved. (AC-001-4)

#### Scenario: cwd-repo-renamed -- A renamed repository uses its current name

- **GIVEN** the git remote of the current directory still uses the former name of a renamed repository
- **WHEN** `pr_context.py cwd-repo` runs
- **THEN** it SHALL print the current `<owner>/<name>` and exit 0
- **AND** it SHALL NOT print the former name

#### Scenario: cwd-repo-unknown-or-different -- Project needs confirmation

- **GIVEN** the current directory repository cannot be resolved, or differs from the repository in the PR URL
- **WHEN** the retrospective determines the project for the PR
- **THEN** it SHALL take the PR repository from the PR URL and ask the user to confirm the project
- **AND** it SHALL NOT assume the project from the current directory

#### Scenario: cwd-repo-gh-default -- The gh default repository is honoured

- **GIVEN** a git remote carries a `gh-resolved` setting with the value `base` or `<owner>/<name>`
- **WHEN** `pr_context.py cwd-repo` runs
- **THEN** it SHALL print the repository that setting names
- **AND** it SHALL NOT prefer `upstream` over that setting

#### Scenario: cwd-repo-gh-default-conflict -- Conflicting defaults stop the flow

- **GIVEN** several `gh-resolved` settings name different repositories
- **WHEN** `pr_context.py cwd-repo` runs
- **THEN** it SHALL exit 1 and mention `--repo`
- **AND** it SHALL NOT pick one of them

#### Scenario: remote-unrecognised-hint -- An unusable remote explains how to proceed

- **GIVEN** the remote URL is not a recognised github.com URL
- **WHEN** the repository of the current directory is resolved
- **THEN** the error SHALL mention `--repo owner/name` together with `--pr <n>`, and `GH_REPO`

#### Scenario: repo-name-invalid -- Path segments are rejected

- **GIVEN** a repository name whose owner or name is `.` or `..`
- **WHEN** `pr_context.py` receives it as an argument or as `full_name`
- **THEN** it SHALL exit 1 without output

#### Scenario: pr-url-invalid-stops -- A bad PR URL stops the flow

- **GIVEN** a PR number is given
- **WHEN** `pr_context.py identity --pr <n>` fails with exit 1, or yields a URL that is invalid or does not match the requested PR
- **THEN** the flow SHALL stop and state the reason
- **AND** it SHALL NOT determine the repository or produce a draft

### Requirement: Stop on any failed PR read

If any read of PR data fails, the system SHALL stop and explain the reason, and SHALL NOT produce a draft from partial data. (AC-001-5)

#### Scenario: context-request-fails -- One failed request yields no output

- **GIVEN** one of the requests needed for the PR context fails while the others succeed
- **WHEN** `pr_context.py context` runs
- **THEN** it SHALL exit 1, leave stdout empty and write the reason to stderr
- **AND** it SHALL NOT output partial JSON

#### Scenario: detect-request-fails -- A failed PR search stops the flow

- **GIVEN** a REST request that detection needs fails, either reading the default branch or searching for the PR of the current branch
- **WHEN** `pr_context.py detect` runs
- **THEN** it SHALL exit 1 and the flow SHALL stop with the reason
- **AND** the flow SHALL NOT produce a draft
