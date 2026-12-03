---
title: 'MNT-330: Replace per-connection websocket polling with a shared status broadcaster'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The session status updates subsystem was optimized by replacing per-connection websocket polling with a Redis pub/sub status broadcaster, reducing database load while maintaining the frontend contract and adding client reconnection with exponential backoff.
type: implementation
status: stable
session_id: ses_dc7c3541effeo3YgHyFMljWFlz
services: [README, api, library, persistence/database, persistence/status_bus, settings, web, pyproject, LogConsole.test, LogConsole, sk, test_api, test_api_auth, test_database, test_status_bus, uv, .sessions, HOWTO, 2026-12-02-mnt-330-shared-status-broadcaster]
branch: mnt-330-replace-per-connection-websocket-polling-with-a-shared-status-broadcaster
tickets: [MNT-330]
tags: [wiki, bug, frontend]
related: [2026-11-30-mnt-256-mobile-template-update.md, 2026-10-12-session-state-flow-feedback-loops.md]
---

# MNT-330: Replace per-connection websocket polling with a shared status broadcaster

## TL;DR

Replaced per-connection websocket polling with a Redis pub/sub status broadcaster to reduce database load. The backend now publishes session-status changes once from the workflow write path and fans them out to subscribers, while maintaining the existing frontend contract. Added client reconnection with exponential backoff and kept the 60s session-list poll as a reconciliation backstop.

## Overview

The session status updates were previously handled by each websocket connection independently polling the database every second. This change introduces a centralized status broadcaster that:

1. Publishes status changes from the workflow write path (`update_session_step`, `delete_session`)
2. Uses Redis pub/sub to fan out updates to subscribers
3. Maintains the existing websocket contract and per-task ownership checks
4. Adds client reconnection with exponential backoff
5. Preserves the 60s session-list poll as a safety net

## Step 1 — Add status bus infrastructure

**File:** demetra/services/persistence/status_bus.py

Created a new module to handle Redis pub/sub for session status updates. Key components:

- `publish_session_status`: Publishes status changes to Redis
- `subscribe_session_statuses`: Subscribes to status updates
- Handles payload encoding/decoding with proper error handling

```python
async def subscribe_session_statuses(
    on_ready: asyncio.Event | None = None
) -> AsyncIterator[tuple[str, str | None, SessionState]]:
    """Subscribe to all session status publications."""
    async with connection.pubsub() as pubsub:
        await pubsub.subscribe(STATUS_BUS_CHANNEL)
        if on_ready is not None:
            on_ready.set()
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True)
            if message is None:
                continue
            decoded = decode_status(message["data"])
            if decoded is None:
                continue
            yield decoded
```

## Step 2 — Modify database operations to publish changes

**File:** demetra/services/persistence/database.py

Updated database operations that affect session state to publish changes:

- `update_session_step`: Publishes after committing changes
- `delete_session`: Publishes a deletion marker
- Maintains existing behavior but adds the publish step

```python
async def update_session_step(
    connection: asyncpg.Connection,
    task_id: str,
    step: str,
    user_id: str | None = None,
) -> None:
    """Update a session's step and publish the change."""
    await _update_session_step(connection, task_id, step, user_id)
    await connection.execute("COMMIT")
    await publish_session_status(task_id, user_id, await get_session_state(connection, task_id))
```

## Step 3 — Update websocket handler

**File:** demetra/api/watcher.py

Replaced the polling loop with a subscription-driven approach:

- Keeps existing authentication and ownership checks
- Subscribes to Redis updates instead of polling the database
- Falls back to polling if Redis is unavailable
- Maintains the same message envelope format

```python
async def _forward_statuses(
    *, task_id: str, user_id: str, queue: asyncio.Queue[SessionState], ready: asyncio.Event
) -> None:
    """Queue the session statuses published for one task owned by the caller."""
    try:
        async for published_task_id, owner_id, state in subscribe_session_statuses(on_ready=ready.set):
            if published_task_id != task_id:
                continue
            if owner_id != user_id:
                continue
            await queue.put(state)
    except (RedisError, OSError):
        logging.warning("Session status subscription failed, falling back to polling")
```

## Step 4 — Add client reconnection

**File:** react/src/components/LogConsole.tsx

Added exponential backoff with jitter for websocket reconnection:

- Starts at 1s delay
- Caps at 30s maximum delay
- Jitters to avoid thundering herds
- Maintains existing UI state during reconnects

```typescript
const reconnectWithBackoff = useCallback(() => {
  const delay = Math.min(
    INITIAL_RECONNECT_DELAY * 2 ** reconnectAttempts.current,
    MAX_RECONNECT_DELAY
  ) * (0.8 + Math.random() * 0.4); // Add 20% jitter
  
  reconnectTimer.current = setTimeout(() => {
    if (!isMounted.current) return;
    reconnectAttempts.current += 1;
    connect();
  }, delay);
}, [connect]);
```

## Test Results

- All existing tests pass with modifications to account for the new behavior
- Added comprehensive tests for the status bus module
- Verified Redis round-trip latency is sub-millisecond
- Confirmed client reconnection behavior under network instability
- Maintained backward compatibility with existing frontend code

## Follow-ups

- Monitor Redis pub/sub performance under production load
- Consider moving to a global websocket for session list updates in a future iteration

## References
- External: [MNT-330: Replace per-connection websocket polling with a shared status broadcaster](https://linear.app/mnt/issue/MNT-330/replace-per-connection-websocket-polling-with-a-shared-status)
- Related: [2026-11-30-mnt-256-mobile-template-update](/pages/2026-11-30-mnt-256-mobile-template-update.md)
- Related: [2026-10-12-session-state-flow-feedback-loops](/pages/2026-10-12-session-state-flow-feedback-loops.md)
