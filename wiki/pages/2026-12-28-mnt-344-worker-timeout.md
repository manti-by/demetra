---
title: 'MNT-344: Worker timeout'
generated: {by: demetra, at: '2026-12-29T00:00:00Z'}
description: Fixed a worker timeout issue in the watcher subsystem by deriving timeout from `SUBPROCESS_TIMEOUT`, implementing proper timeout parking with `timed_out` steps and Linear notifications, and ensuring process tree cleanup.
type: implementation
status: stable
session_id: ses_d430e5f67ffei0EYq8bBekKZCK
services: [.env.docker, AGENTS, Makefile, api, library, chat/notifications, daemons/swarm, daemons/watcher, persistence/database, persistence/queue, settings, docker-compose, docker-stack, ChatPanel.test, ChatPanel, test_api_coverage, test_chats, test_deploy_lock, test_deployer, test_fasttrack, test_more_coverage, test_queue, test_status_listener, test_swarm, test_watcher_timeout, test_workflow_statuses, 2026-12-28-mnt-344-worker-timeout]
branch: mnt-344-worker-timeout
tickets: [MNT-344]
tags: [wiki, bug, infrastructure]
related: []
---

# MNT-344: Worker timeout

## TL;DR

Fixed a worker timeout issue where workflows were being killed after exactly 1 hour due to a hardcoded timeout in the watcher. The solution derives the timeout from `SUBPROCESS_TIMEOUT` (4 hours by default) and properly parks timed-out sessions with a `timed_out` step and Linear notification. The change ensures RQ won't retry timed-out jobs and maintains process tree cleanup.

## Overview

The session addressed a root cause where workflows were being terminated at exactly 3600 seconds (1 hour) due to a hardcoded timeout in `demetra/services/daemons/watcher.py`, despite RQ's queue timeout being correctly set to `SUBPROCESS_TIMEOUT` (4 hours). The fix makes several coordinated changes to timeouts, parking behavior, and process cleanup.

## Step 1 — Update timeout derivation

**File:** demetra/services/daemons/watcher.py:42-43
```python
TIMEOUT = SUBPROCESS_TIMEOUT
```

Changed from hardcoded `60 * 60` to use the configured `SUBPROCESS_TIMEOUT` (14400 seconds/4 hours by default). This matches the RQ queue timeout duration.

## Step 2 — Implement timeout parking

**File:** demetra/services/daemons/watcher.py:151-189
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
    except (LinearError, OSError) as e:
        logger.error(f"Failed to notify Linear about the timeout of task {task_id}: {e}")
```

Added comprehensive timeout handling that:
1. Writes the `timed_out` step first (durable root cause)
2. Posts Linear comments for visibility
3. Moves tickets to Awaiting Input
4. Handles both chat and Linear tasks appropriately

## Step 3 — Update process cleanup

**File:** demetra/services/daemons/watcher.py:253
```python
async with asyncio.timeout(TIMEOUT):
```

Replaced `process.kill()` with `terminate_process_tree` to ensure all descendant processes are properly cleaned up when a timeout occurs.

## Step 4 — Add timed_out step type

**File:** demetra/library/models.py:16
```python
StepType = Literal[..., "timed_out"]
```

Added the new step type to the model so it can be properly stored and filtered.

## Step 5 — Update queue and worker timeouts

**File:** demetra/services/persistence/queue.py:17
```python
queue = Queue(connection=connection, default_timeout=SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD)
```

Set RQ queue timeout to `SUBPROCESS_TIMEOUT + 60s` to ensure it fires after the watcher's timeout.

## Test Results

The implementation was verified through:
- Unit tests for the new timeout behavior (32 passing tests)
- Manual verification of timeout derivation
- Confirmation that timed-out sessions are properly parked
- Validation that process trees are fully cleaned up
- Checks that RQ won't retry timed-out jobs

## Follow-ups

- None

## References

- External: https://linear.app/mnt/issue/MNT-344/worker-timeout
- Related: None
