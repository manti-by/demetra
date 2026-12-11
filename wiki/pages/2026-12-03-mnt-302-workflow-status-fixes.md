---
title: 'MNT-302: Workflow status fixes'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The session implemented five workflow status fixes for the `StepType` model, including adding `merge`/`rebase` states, improving status reporting, adding a merged-PR listener, revalidating `awaiting_input` tickets, and regrouping finished sessions, with all tests passing and backward compatibility maintained.
type: implementation
status: stable
session_id: ses_dc3a6b141ffepD8pm88WRsIOoE
services: [AGENTS, README, api, library, daemons/registry, daemons/status, daemons/watcher, persistence/database, persistence/status_bus, vcs/github, settings, workflows, web, pyproject, App, LogConsole.test, LogConsole, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, sk, test_api, test_api_auth, test_api_coverage, test_daemon_registry, test_database, test_entrypoints, test_github, test_merge_workflow, test_models, test_rebase_workflow, test_review_fixes_workflow, test_status_bus, test_status_listener, test_workflow_statuses, uv, .sessions, HOWTO, INDEX, 2026-12-02-mnt-330-shared-status-broadcaster, 2026-12-03-mnt-302-workflow-status-fixes, watcher, linear, daemons]
branch: mnt-302-workflow-status-fixes
tickets: [MNT-302, MNT-191]
tags: [wiki, backend, frontend, bug, watcher, linear, status, in-progress, todo, workflow, queue]
related: [2026-12-01-mnt-316-universal-watcher.md, 2026-11-15-session-list-three-sections.md, 2026-11-12-ch-11-failed-status-for-awaiting-input-tickets.md, 2026-11-26-mnt-322-run-ci-after-merge.md, 2026-08-28-mnt-191-ticket-status-not-changed.md]
---

# MNT-302: Workflow status fixes

## TL;DR

This session implemented five workflow status fixes centered around the `StepType` model. Key changes include: adding `merge`/`rebase` states, making workflows report their actual status, adding a merged-PR listener, revalidating `awaiting_input` tickets on re-pick, and regrouping finished sessions under Backlog. The implementation passed all tests and maintains backward compatibility.

## Overview

The changes extend the existing `StepType` vocabulary in `demetra/library/models.py` and modify workflow behaviors to report accurate statuses. No new services were introduced - existing components like the daemon registry and status listener were extended.

## Step 1 — Extend status vocabulary

**File:** demetra/library/models.py

Added new `StepType` values and a `SessionResumeState` dataclass:

```python
class StepType(Literal):
    # ... existing values ...
    "merge"
    "rebase"

@dataclass(frozen=True)
class SessionResumeState:
    step: str
    has_build_plan: bool
    posted_to_linear: bool
```

## Step 2 — Merge/rebase workflows maintain their status

**File:** demetra/workflows/merge.py
**File:** demetra/workflows/rebase.py

Modified to preserve their status through CI runs:

```python
# In merge.py
await update_session_step(task_id=task_id, step="merge")
await run_ci_loop(..., step="merge")

# In rebase.py 
await update_session_step(task_id=task_id, step="rebase") 
await run_ci_loop(..., step="rebase")
```

## Step 3 — Review fixes workflow reports as build

**File:** demetra/workflows/review_fixes.py

Sets build status immediately:

```python
await update_session_step(task_id=task_id, step="build")
await record_session_step(task_id=task_id, step="build")
capture_agent_session(step="build", ...)  # Was "review_fixes"
```

## Step 4 — Merged-PR listener

**File:** demetra/services/daemons/status.py
**File:** demetra/services/vcs/github.py

Added GraphQL-based PR status checking:

```python
async def poll_merged_pull_requests():
    sessions = await get_open_pr_sessions()
    for repo, candidates in group_by_repo(sessions):
        merged = await get_merged_pr_urls(repo, candidates["pr_links"])
        for task_id in match_merged_sessions(candidates, merged):
            await update_session_step_with_history(
                task_id=task_id,
                step="merged",
                from_steps={"completed", "merge", "rebase"}
            )
```

## Step 5 — Revalidation of awaiting_input tickets

**File:** demetra/services/daemons/watcher.py

Added revalidation logic:

```python
async def revalidate_awaiting_input_sessions(task_ids):
    states = await get_sessions_awaiting_resume(task_ids)
    for task_id, state in states.items():
        if state.posted_to_linear and state.has_build_plan:
            await update_session_step(task_id=task_id, step="build")
        else:
            await clear_session_build_plan(task_id)
            await update_session_step(task_id=task_id, step="plan")
```

## Step 6 — UI updates

**File:** react/src/components/SessionList.tsx
**File:** react/src/components/SessionStateFlow.tsx

Updated to handle new states and grouping:

```typescript
// SessionList.tsx
function sectionOf(step: StepType): SessionSection {
  return isActiveStep(step) ? "active" : "backlog" // Was "completed"
}

// SessionStateFlow.tsx
const BUILD_FLOW = {
  // ...
  github: ["push", "merge", "rebase"] 
}
```

## Test Results

All tests passed:
- Unit tests for new components
- Integration tests for workflow behaviors
- Full suite (1527 tests)
- Style/lint checks
- Manual verification of UI states

Key test files added:
- `tests/test_workflow_statuses.py`
- `tests/test_status_listener.py`
- React component tests

## Source — [Ticket status isn't changed when watcher picks it up](/archive/2026-08-28-mnt-191-ticket-status-not-changed.md)

Watcher pickup moves the ticket itself: `process_tasks` resolves `in_progress` and updates the Linear ticket on acceptance (re-applied on every poll since MNT-183, so a ticket reverting to TODO while pending is re-moved and transient update failures self-heal), while the `main.py` update remains only as a safety net for manual CLI runs. Restricting the move to after `setup_workflow` meant setup failures left the ticket in TODO to be re-picked every poll (MNT-191). The state is now resolved through the watcher's `resolve_linear_state` helper over `SessionEnvironment`. Originally decided in [Ticket status isn't changed when watcher picks it up](/archive/2026-08-28-mnt-191-ticket-status-not-changed.md) on 2026-08-28.

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-302/workflow-status-fixes
- Related: [2026-12-01-mnt-316-universal-watcher](/pages/2026-12-01-mnt-316-universal-watcher.md)
- Related: [2026-11-15-session-list-three-sections](/pages/2026-11-15-session-list-three-sections.md)
- Related: [2026-11-12-ch-11-failed-status-for-awaiting-input-tickets](/pages/2026-11-12-ch-11-failed-status-for-awaiting-input-tickets.md)
- Related: [2026-11-26-mnt-322-run-ci-after-merge](/pages/2026-11-26-mnt-322-run-ci-after-merge.md)
