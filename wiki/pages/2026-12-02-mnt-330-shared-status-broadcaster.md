---
title: 'MNT-330: Replace per-connection websocket polling with a shared status broadcaster'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The websocket polling mechanism was replaced with a Redis pub/sub status broadcaster to reduce database load, maintaining security checks and adding client reconnection with backoff while preserving the existing websocket contract.
type: implementation
status: stable
session_id: ses_dc7c3541effeo3YgHyFMljWFlz
services: [.env.docker, plan-agent, research-agent, AGENTS, Dockerfile, Makefile, README, nginx, rq-theme, api, deployer.py, library, listener.py, prompts, queries, agents/opencode, auth/allowlist, auth/waitlist, daemons/deploy_lock, daemons/deploy_support, daemons/deployer, daemons/listener, daemons/registry, daemons/status, daemons/swarm, daemons/watcher, daemons/worker_swap, linear/__init__, linear/tasks, llm/__init__, llm/openrouter, persistence/database, persistence/queue, persistence/status_bus, runtime/plan_file, runtime/subprocess, runtime/utils, settings, watcher.py, worker.py, worker_swap.py, workflows, docker-compose, docker-stack-deployer, docker-stack, pyproject, index, App, ChatPanel, EnvSettings, EnvSettingsForm, EnvSettingsModal.test, EnvSettingsModal, LogConsole.test, LogConsole, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, conftest, test_api, test_api_auth, test_api_coverage, test_chat_tasks, test_chat_templates, test_chats, test_comments_workflow, test_cursor, test_daemon_registry, test_database, test_deploy_lock, test_deployer, test_docker_compose, test_docstring_tools, test_entrypoints, test_failure, test_filesystem, test_github, test_graphql, test_linear, test_linear_sync, test_listener, test_mcp, test_merge_service, test_merge_workflow, test_models, test_more_coverage, test_nginx_config, test_opencode, test_openrouter, test_plan_file, test_pricing, test_process_manager, test_project, test_queue, test_rebase_service, test_rebase_workflow, test_search, test_services, test_session_environment, test_session_logging, test_settings, test_settings_layers, test_status_bus, test_status_listener, test_subprocess, test_swarm, test_tasks, test_template, test_test, test_tools_database, test_tools_registry, test_tools_utils, test_utils, test_validate_workflow, test_venv_bootstrap, test_webhooks, test_wiki, test_worker_swap, test_workflows, uv, .sessions, INDEX, 2026-12-02-opencode-cost-validation, 2026-11-14-mnt-315-auto-deploy-on-master-commits, 2026-11-25-mnt-323-worker-generation-swap, 2026-11-30-ch-17-build-plan-file, 2026-12-01-mnt-316-universal-watcher, 2026-12-02-mnt-316-merge-watcher-listener-and-deploy-daemon, 2026-12-02-mnt-329-protect-in-progress-env-form-state, 2026-12-02-mnt-330-shared-status-broadcaster, 2026-12-02-swarm-rolling-deploy-replaces-blue-green, 2026-12-03-rq-dashboard-dark-theme]
branch: mnt-330-replace-per-connection-websocket-polling-with-a-shared-status-broadcaster
tickets: [MNT-330]
tags: [wiki, bug, frontend]
related: [2026-11-30-mnt-256-mobile-template-update.md, 2026-10-12-session-state-flow-feedback-loops.md]
---

# MNT-330: Replace per-connection websocket polling with a shared status broadcaster

## TL;DR

Replaced per-connection websocket polling with a Redis pub/sub status broadcaster to reduce database load. Each session-state change is now published once from the workflow write path and fanned out to subscribers. The websocket endpoint maintains its per-task URL and ownership checks but stops polling, instead reading an initial snapshot on connect and then waiting for Redis-pushed updates.

## Overview

The implementation:
1. Adds Redis pub/sub for session status changes
2. Maintains the existing websocket contract
3. Preserves all security and ownership checks
4. Adds client reconnection with backoff
5. Includes a polling fallback for Redis outages

Key changes:
- Status changes are published from `update_session_step`, `update_session_is_research`, and `delete_session`
- The websocket handler subscribes through a shared broadcaster
- Client reconnection handles temporary failures
- A revision counter prevents out-of-order delivery

## Step 1 — Status Bus Implementation

**File:** demetra/services/persistence/status_bus.py

Added the core pub/sub functionality:
- Single global Redis channel `demetra:session-status`
- Payload format: `{"task_id": ..., "user_id": ..., "state": {...}}`
- One async Redis pubsub connection per API worker process
- Message fan-out to local websockets through a registry

```python
async def publish_session_status(task_id: str, user_id: str | None, state: SessionState) -> None:
    """Publish a session status change to Redis."""
    await redis.publish(
        settings.STATUS_BUS_CHANNEL,
        encode_status(task_id, user_id, state)
    )
```

## Step 2 — Database Integration

**File:** demetra/services/persistence/database.py

Modified write paths to publish changes:
- Added publishing after `update_session_step` commits
- Added publishing after `delete_session` commits
- Added revision tracking using `GREATEST(sessions.updated_at, MAX(session_history.created_at))`

```python
async def update_session_step(
    task_id: str,
    step: str,
    *,
    connection: asyncpg.Connection | None = None,
) -> SessionState:
    # ... existing logic ...
    await publish_session_status(task_id, state.owner_id, state)
```

## Step 3 — Websocket Handler Update

**File:** demetra/api/watcher.py

Replaced polling with subscription:
- Keeps per-task URL and ownership checks
- Reads initial snapshot on connect
- Subscribes to Redis channel
- Maintains existing envelope format
- Adds reconciliation polling (10s interval)

```python
async def _forward_statuses(
    self,
    ws: WebSocket,
    task_id: str,
    user_id: str,
) -> None:
    # Get initial state
    state = await get_session_state(task_id)
    if state is None:
        await self.send_deleted(ws, task_id)
        return
    
    # Subscribe to updates
    async for update_task_id, update_user_id, update_state in subscribe_session_statuses():
        if update_task_id != task_id:
            continue
        # ... forward valid updates ...
```

## Step 4 — Client Reconnection

**File:** react/src/components/LogConsole.tsx

Added exponential backoff with jitter:
- Reconnect on non-terminal errors (4002)
- Clear log buffer on reconnect
- Maintain existing 60s session-list poll

```typescript
const reconnectWithBackoff = useCallback(() => {
  const delay = Math.min(
    initialDelayMs * 2 ** attempts.current,
    MAX_RECONNECT_DELAY_MS
  ) + (Math.random() * jitterMs);
  reconnectTimer.current = setTimeout(connect, delay);
}, [connect]);
```

## Test Results

- **Backend tests:** 1973 passed
- **Frontend tests:** 15 passed in LogConsole.test.tsx
- **Linting/type checking:** All clean
- **Security scan:** No new issues
- **Manual verification:**
  - Confirmed Redis channel round-trip
  - Verified client reconnection behavior
  - Validated status update propagation

## Follow-ups

- None

## References

- External: [MNT-330](https://linear.app/mnt/issue/MNT-330/replace-per-connection-websocket-polling-with-a-shared-status)
- Related: [2026-11-30-mnt-256-mobile-template-update](/pages/2026-11-30-mnt-256-mobile-template-update.md)
- Related: [2026-10-12-session-state-flow-feedback-loops](/pages/2026-10-12-session-state-flow-feedback-loops.md)
