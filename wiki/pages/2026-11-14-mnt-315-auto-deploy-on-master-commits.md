---
title: 'MNT-316: Merge the watcher, listener and deploy daemon into one watcher'
generated: {by: demetra, at: '2026-12-01T00:00:00Z'}
description: The session merged three daemons (watcher, listener, deployer) into a universal watcher with unified poll loop and source registry, fixed notification read defects, added a merged status for Linear tickets, and implemented deploy operations via RQ jobs on a dedicated queue.
type: implementation
status: stable
session_id: ses_dcda729b1ffej5EQtTMRZQZE9s
services: [.env.docker, AGENTS, Makefile, README, deployer.py, library, listener.py, queries, daemons/deployer, daemons/listener, daemons/registry, daemons/status, daemons/watcher, linear/__init__, linear/tasks, persistence/database, persistence/queue, runtime/subprocess, runtime/utils, settings, watcher.py, worker.py, docker-compose, pyproject, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, conftest, test_daemon_registry, test_deployer, test_docker_compose, test_entrypoints, test_listener, test_queue, test_status_listener, test_utils, uv, INDEX, 2026-12-01-mnt-316-universal-watcher]
branch: mnt-316-merge-the-watcher-listener-and-deploy-daemon-into-one-watcher
tickets: [MNT-316]
tags: [wiki, backend, feature]
related: [2026-08-10-docker-compose-deploy.md, 2026-09-28-compose-langsmith-host-env.md, 2026-11-25-deploy-deadlock-container-cleanup.md, 2026-11-25-mnt-323-worker-generation-swap.md]
---

# MNT-316: Merge the watcher, listener and deploy daemon into one watcher

## TL;DR

This session merged three separate daemons (watcher, listener, deployer) into a single universal watcher with a unified poll loop and source registry. The new `watcher.py` entrypoint handles Linear TODO, GitHub notifications, Linear Done status, and deploy sources, each with their own poll intervals. Deploy operations now run as RQ jobs on a dedicated queue. The notification read defect was fixed by removing line-limited reads, and a new "merged" status was added for Linear tickets marked Done.

## Overview

The goal was to consolidate three separate daemons into one universal watcher that polls multiple sources and dispatches workflows. Key changes include:

1. Adding a "merged" status for Linear tickets
2. Fixing the notification read defect
3. Creating a status listener for Linear tickets
4. Building a source registry
5. Rewriting the watcher entrypoint
6. Updating the deployer
7. Merging compose services
8. Adding a dedicated deploy queue
9. Updating documentation
10. Adding/modifying tests

## Step 1 — Add "merged" status

**File:** demetra/library/models.py

Added `"merged"` to the `StepType` Literal:

```python
class StepType(str, Enum):
    merged = "merged"
```

## Step 2 — Fix notification read defect

**File:** demetra/services/runtime/utils.py

Modified `live_stream` and `log_stream` to use chunked reads instead of `readline()`:

```python
def live_stream(process: subprocess.Popen) -> Iterator[str]:
    while True:
        chunk = process.stdout.read(4096)
        if not chunk:
            break
        yield chunk.decode()
```

## Step 3 — Create status listener

**File:** demetra/services/daemons/status.py

Added `get_done_issues()` and `mark_sessions_merged()`:

```python
async def get_done_issues() -> list[LinearIssue]:
    return await linear.get_issues(state_id=LINEAR_STATE_DONE_ID)

async def mark_sessions_merged(issues: list[LinearIssue]) -> None:
    for issue in issues:
        await session_repo.update_status(issue.id, StepType.merged)
```

## Step 4 — Build source registry

**File:** demetra/services/daemons/registry.py

Added `DaemonSource` and `build_sources()`:

```python
@dataclass
class DaemonSource:
    name: str
    interval: int
    poll: Callable[[], Awaitable[None]]

def build_sources() -> list[DaemonSource]:
    return [
        DaemonSource("Linear TODO", WATCHER_POLL_INTERVAL, poll_todo_issues),
        DaemonSource("GitHub Notifications", LISTENER_POLL_INTERVAL, poll_notifications),
        DaemonSource("Linear Done", WATCHER_POLL_INTERVAL, poll_done_issues),
        DaemonSource("Deploy", DEPLOYER_POLL_INTERVAL, enqueue_deploy_cycle),
    ]
```

## Step 5 — Rewrite watcher entrypoint

**File:** demetra/watcher.py

Added unified poll loop:

```python
async def main() -> None:
    sources = build_sources()
    while True:
        for source in sources:
            await source.poll()
            await asyncio.sleep(source.interval)
```

## Step 6 — Update deployer

**File:** demetra/services/daemons/deployer.py

Added `enqueue_deploy_cycle()`:

```python
async def enqueue_deploy_cycle() -> None:
    if not is_deploy_cycle_pending():
        await queue.enqueue("deploy", run_deploy_cycle)
```

## Step 7 — Container changes

**File:** docker-compose.yaml

Merged services into single `watcher` and added `deploy-worker`:

```yaml
watcher:
  image: mantiby/demetra:latest
  command: python -m demetra.watcher

deploy-worker:
  image: mantiby/demetra:latest
  command: python -m demetra.worker --queues deploy
  privileged: true
```

## Step 8 — Queue changes

**File:** demetra/services/persistence/queue.py

Added dedicated deploy queue:

```python
QUEUES = {
    "default": Queue("default", default_timeout=SUBPROCESS_TIMEOUT),
    "deploy": Queue("deploy", default_timeout=SUBPROCESS_TIMEOUT),
}
```

## Step 9 — Update documentation

**File:** AGENTS.md, README.md

Updated documentation to reflect the new universal watcher architecture.

## Test Results

All tests passed, including new tests for the daemon registry, status listener, subprocess changes, queue behavior, and compose configuration.

## Follow-ups

- None

## References

- External: https://linear.app/mnt/issue/MNT-316/merge-the-watcher-listener-and-deploy-daemon-into-one-watcher
- Related: [2026-08-10-docker-compose-deploy](/pages/2026-08-10-docker-compose-deploy.md)
- Related: [2026-09-28-compose-langsmith-host-env](/pages/2026-09-28-compose-langsmith-host-env.md)
- Related: [2026-11-25-deploy-deadlock-container-cleanup](/pages/2026-11-25-deploy-deadlock-container-cleanup.md)
- Related: [2026-11-25-mnt-323-worker-generation-swap](/pages/2026-11-25-mnt-323-worker-generation-swap.md)
