---
title: 'MNT-302: Workflow status fixes'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The Demetra platform implemented five workflow status fixes, including adding `merge` and `rebase` statuses, updating review fixes to `build`, adding a PR merge listener, revalidating `awaiting_input` sessions, and consolidating completed sessions in the UI, all tested and verified successfully.
type: implementation
status: stable
session_id: ses_dc3a6b141ffepD8pm88WRsIOoE
services: [AGENTS, README, library, daemons/registry, daemons/status, daemons/watcher, persistence/database, vcs/github, workflows, web, pyproject, App, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, sk, test_api_coverage, test_daemon_registry, test_entrypoints, test_merge_workflow, test_models, test_rebase_workflow, test_review_fixes_workflow, test_status_listener, test_workflow_statuses, uv, HOWTO, INDEX, 2026-12-03-mnt-302-workflow-status-fixes]
branch: mnt-302-workflow-status-fixes
tickets: [MNT-302]
tags: [wiki, backend, frontend, bug]
related: [2026-12-01-mnt-316-universal-watcher.md, 2026-11-15-session-list-three-sections.md, 2026-11-12-ch-11-failed-status-for-awaiting-input-tickets.md, 2026-11-26-mnt-322-run-ci-after-merge.md]
---

# MNT-302: Workflow status fixes

## TL;DR

This session implemented five workflow status fixes in the Demetra platform: 
1) Added `merge` and `rebase` statuses for branch update workflows
2) Set `build` status for "fix review findings" runs
3) Added a listener to mark sessions `merged` when their PR merges
4) Revalidated `awaiting_input` sessions when re-picked
5) Moved completed sessions under Backlog in the UI

All changes were implemented by extending the existing `StepType` model and status tracking system without introducing new services.

## Overview

The changes centered around the `StepType` enum in `demetra/library/models.py`, which defines all possible workflow statuses. The implementation:

1. Extended the status vocabulary with `merge` and `rebase`
2. Modified workflows to report accurate statuses
3. Added a new listener for PR merge events
4. Implemented revalidation for parked sessions
5. Simplified the UI session grouping

## Step 1 — Extend status vocabulary

**File:** demetra/library/models.py:25-28

```python
StepType = Literal[
    "merge",
    "rebase",
```

Added new statuses to the core `StepType` enum that drives both backend validation and frontend display.

## Step 2 — Merge/rebase workflows report their status

**File:** demetra/workflows/merge.py
Modified merge and rebase workflows to maintain their specific status throughout execution rather than defaulting to `build`.

## Step 3 — Review fixes as build

**File:** demetra/workflows/review_fixes.py
Set the session step to `build` immediately when starting review fixes, since this is fundamentally a build activity.

## Step 4 — PR merge listener

**File:** demetra/services/daemons/status.py
Added `poll_merged_pull_requests()` that:
- Checks GitHub for merged PRs
- Matches them to open sessions
- Updates matching sessions to `merged` status

## Step 5 — Awaiting input revalidation

**File:** demetra/services/daemons/watcher.py
Added logic to:
- Check if parked session had approved plan
- Resume at `build` if approved
- Restart at `plan` if unapproved (with fresh plan)

## Step 6 — UI grouping changes

**File:** react/src/components/SessionList.tsx
Consolidated completed sessions under Backlog section and:
- Removed separate Completed section
- Added status badge styling for new states
- Updated flow diagram to show merge/rebase states

## Test Results

All 1519 tests passed, including new tests for:
- Status persistence (`test_workflow_statuses.py`)
- Merge listener behavior (`test_status_listener.py`)
- UI rendering changes (`SessionList.test.tsx`)
- Workflow status reporting (`test_merge_workflow.py`)

Manual verification confirmed:
- Merge workflows show `merge` status throughout
- Review fixes show `build` status
- Merged PRs flip session to `merged`
- Parked sessions resume correctly
- UI shows new grouping

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-302/workflow-status-fixes
- Related: [2026-12-01-mnt-316-universal-watcher](/pages/2026-12-01-mnt-316-universal-watcher.md)
- Related: [2026-11-15-session-list-three-sections](/pages/2026-11-15-session-list-three-sections.md)
- Related: [2026-11-12-ch-11-failed-status-for-awaiting-input-tickets](/pages/2026-11-12-ch-11-failed-status-for-awaiting-input-tickets.md)
- Related: [2026-11-26-mnt-322-run-ci-after-merge](/pages/2026-11-26-mnt-322-run-ci-after-merge.md)
