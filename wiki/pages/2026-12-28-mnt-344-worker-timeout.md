---
title: 'MNT-344: Worker timeout'
generated: {by: demetra, at: '2026-12-29T00:00:00Z'}
description: The session addressed a worker timeout issue in `watcher.py` by making the timeout configurable via `SUBPROCESS_TIMEOUT`, implementing proper process tree termination, and ensuring timed-out workflows are recoverable.
type: implementation
status: stable
session_id: ses_d430e5f67ffei0EYq8bBekKZCK
services: [.env.docker, AGENTS, Makefile, api, library, chat/notifications, daemons/swarm, daemons/watcher, persistence/database, persistence/queue, settings, docker-compose, docker-stack, ChatPanel.test, ChatPanel, test_api_coverage, test_chats, test_deploy_lock, test_deployer, test_fasttrack, test_more_coverage, test_queue, test_status_listener, test_swarm, test_watcher_timeout, test_workflow_statuses, INDEX, 2026-12-28-mnt-344-worker-timeout]
branch: mnt-344-worker-timeout
tickets: [MNT-344]
tags: [wiki, bug, infrastructure]
related: []
---

# MNT-344: Worker timeout

## TL;DR

This session fixed a worker timeout issue where workflows were being killed after exactly 1 hour due to a hardcoded timeout in `watcher.py`. The root cause was that while RQ's queue timeout had been updated to use `SUBPROCESS_TIMEOUT` (4 hours), the watcher's timeout remained hardcoded at 3600s. The fix derives the watcher timeout from `SUBPROCESS_TIMEOUT` and implements proper timeout handling with process tree termination and session parking.

## Overview

The session implemented several key changes to properly handle workflow timeouts:

1. Made the watcher timeout configurable via `SUBPROCESS_TIMEOUT`
2. Added proper process tree termination using `terminate_process_tree`
3. Implemented a new `timed_out` session state for parked workflows
4. Updated queue and worker timeouts to stay synchronized
5. Made timed-out sessions recoverable through existing mechanisms

## Step 1 — Update watcher timeout

**File:** demetra/services/daemons/watcher.py:42-44

Changed the hardcoded timeout to use `SUBPROCESS_TIMEOUT`:

```python
-TIMEOUT = 60 * 60
+TIMEOUT = SUBPROCESS_TIMEOUT
+TIMED_OUT_STEP = "timed_out"
+TIMED_OUT_MESSAGE = f"Workflow timed out after {TIMEOUT}s and was stopped"
```

## Step 2 — Implement timeout handling

**File:** demetra/services/daemons/watcher.py:152-195

Added new timeout handling logic that:
- Stops the process tree with `terminate_process_tree`
- Parks the session in `timed_out` state
- Posts Linear comments for Linear tasks
- Handles chat tasks separately
- Survives Linear/notification failures

```python
async def handle_timed_out_workflow(task_id: str, user_id: str | None, project_id: str | None) -> None:
    logger.warning(f"Workflow timed out after {TIMEOUT}s for task {task_id}, parking in Awaiting Input")
    if await is_chat_task(task_id=task_id):
        await record_chat_status(task_id=task_id, state=TIMED_OUT_STEP)
        try:
            await record_chat_message(task_id=task_id, body=TIMED_OUT_MESSAGE, kind="failure")
        except Exception as e:
            logger.exception(f"Failed to record the timeout message for chat task {task_id}: {e}")
        return

    await update_session_step(task_id=task_id, step=TIMED_OUT_STEP)
    try:
        comment_id = await post_comment(task_id=task_id, body=TIMED_OUT_MESSAGE)
        if comment_id:
            await record_linear_comment(task_id=task_id, body=TIMED_OUT_MESSAGE, kind="failure", external_id=comment_id)
        state_id, warning = await resolve_awaiting_input_state(user_id=user_id, project_id=project_id)
        if warning:
            logger.warning(warning)
        if state_id is None:
            logger.error("Linear state 'awaiting_input' is not configured")
            return
        if not await update_ticket_status(task_id=task_id, state_id=state_id):
            logger.warning(f"Failed to move task {task_id} to 'awaiting_input'")
    except (LinearError, OSError, SQLAlchemyError) as e:
        logger.error(f"Failed to notify Linear about the timeout of task {task_id}: {e}")
```

## Step 3 — Update queue and worker timeouts

**File:** demetra/services/persistence/queue.py:17

Updated queue timeout to use the new stop-grace period:

```python
-queue = Queue(connection=connection, default_timeout=SUBPROCESS_TIMEOUT)
+queue = Queue(connection=connection, default_timeout=SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD)
```

**File:** demetra/services/daemons/swarm.py:150

Updated worker grace period derivation:

```python
-WORKER_STOP_GRACE_ENV: f"{SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_MARGIN}s",
+WORKER_STOP_GRACE_ENV: f"{SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD}s",
```

## Step 4 — Make timed-out sessions recoverable

**File:** demetra/api/chats.py:42-43

Added `timed_out` to resumable steps:

```python
+RESUMABLE_MESSAGE_STEPS = ("awaiting_input", "timed_out")
```

**File:** demetra/library/models.py:38

Added `timed_out` to `StepType`:

```python
+    "timed_out",
```

## Test Results

The implementation was verified through:
- Unit tests covering all new timeout scenarios
- Integration tests for session parking and recovery
- Type checking and linting
- Manual verification of timeout behavior

Key test cases confirmed:
- Watcher respects `SUBPROCESS_TIMEOUT`
- Process trees are properly terminated
- Sessions are parked in `timed_out` state
- Linear tickets are moved to Awaiting Input
- Chat tasks are properly handled
- Timeouts don't count against run attempts
- Sessions remain recoverable

## Follow-ups

- None

## References

- None
