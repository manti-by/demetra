---
title: 'MNT-316: Merge the watcher, listener and deploy daemon into one watcher'
generated: {by: demetra, at: '2026-12-02T00:00:00Z'}
description: The watcher, listener and deploy daemon were merged into a single universal watcher with a source registry, deploy operations moved to a privileged RQ queue, notification read fixed, and "merged" status added, with all 1994 tests passing successfully.
type: implementation
status: stable
session_id: ses_dcda729b1ffej5EQtTMRZQZE9s
services: [.env.docker, AGENTS, Makefile, README, deployer.py, library, listener.py, queries, daemons/deployer, daemons/listener, daemons/registry, daemons/status, daemons/watcher, linear/__init__, linear/tasks, persistence/database, persistence/queue, runtime/subprocess, runtime/utils, settings, watcher.py, worker.py, docker-compose, pyproject, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, conftest, test_daemon_registry, test_database, test_deployer, test_docker_compose, test_entrypoints, test_linear, test_listener, test_queue, test_status_listener, test_subprocess, test_utils, uv, INDEX, 2026-11-14-mnt-315-auto-deploy-on-master-commits, 2026-12-01-mnt-316-universal-watcher]
branch: mnt-316-merge-the-watcher-listener-and-deploy-daemon-into-one-watcher
tickets: [MNT-316]
tags: [wiki, backend, feature]
related: [2026-08-10-docker-compose-deploy.md, 2026-09-28-compose-langsmith-host-env.md, 2026-11-25-deploy-deadlock-container-cleanup.md, 2026-11-25-mnt-323-worker-generation-swap.md]
---

# MNT-316: Merge the watcher, listener and deploy daemon into one watcher

## TL;DR

This session merged the watcher, listener and deploy daemon into a single universal watcher driven by a source registry. The deploy cycle was moved to a dedicated privileged RQ queue, the line-limited notification read was fixed, and a "merged" session step was added. All 1994 tests passed successfully.

## Overview

The watcher, listener and deploy daemon were three separate entrypoints, each running its own poll loop with its own configuration, logging and failure handling. They were merged into a single universal listener that polls every configured source and dispatches the matching workflow. Deploy operations were moved to run as RQ jobs on a dedicated queue.

## Step 1 — Add "merged" status

**File:** `demetra/library/models.py`

Added `"merged"` to `StepType` Literal to represent the new session status when a Linear ticket reaches Done and its PR is merged.

## Step 2 — Fix notification read defect

**File:** `demetra/services/runtime/utils.py`

Modified `live_stream` and `log_stream` to use chunked reads instead of `readline()` to fix the issue where notifications larger than the buffer were dropped and never processed.

## Step 3 — Create status listener

**File:** `demetra/services/daemons/status.py`

Added `get_done_issues()` to poll Linear for Done tickets and `mark_sessions_merged()` to update matching sessions to the new "merged" status.

## Step 4 — Build source registry

**File:** `demetra/services/daemons/registry.py`

Created a `DaemonSource` dataclass and `build_sources()` to return all four sources: Linear TODO, GitHub notifications, Linear Done, and deploy.

## Step 5 — Rewrite watcher entrypoint

**File:** `demetra/watcher.py`

Implemented a new unified poll loop that handles per-source scheduling and error isolation. Each source poll runs in its own `asyncio.Task` for concurrency.

## Step 6 — Update deployer

**File:** `demetra/services/daemons/deployer.py`

Added `enqueue_deploy_cycle()` to queue deploy jobs on the dedicated `deploy` queue, while keeping `run_deploy_cycle()` unchanged.

## Step 7 — Container changes

**File:** `docker-compose.yaml`

Merged compose services into a single privileged `watcher` service and added a dedicated `deploy-worker` service for privileged jobs.

## Step 8 — Queue changes

**File:** `demetra/services/persistence/queue.py`

Added a dedicated deploy queue and updated the worker to support queue selection.

## Step 9 — Update documentation

**File:** `AGENTS.md`, `README.md`

Updated documentation to reflect the changes, including the new universal watcher and deploy worker.

## Step 10 — Testing

Added/modified tests for:
- Daemon registry
- Status listener  
- Subprocess changes
- Queue behavior
- Compose configuration

## Test Results

`uv run pytest tests/` — **1994 passed**. New coverage includes:
- `tests/test_daemon_registry.py` (registry contents, per-source intervals, error isolation, cancellation, per-source cadence, concurrent sources and skip-while-running)
- `tests/test_status_listener.py` (Done poll, merged marking, idempotency, no-session skip, timeline row, atomic transition, query pagination)  
- `tests/test_utils.py`/`tests/test_subprocess.py` (oversized-line and pending-line-budget tests)
- `TestDeployJobTimeout` and `TestUpdateSessionStepWithHistory` in `tests/test_database.py`
- `TestEnqueueDeployCycle`, `TestIsDeployCyclePending` and `TestDeployQueue` plus `parse_queues` coverage
- Rewritten `TestPollNotifications` and compose assertions

React: `merged` is treated as a completed step (`SessionList`), ends the GitHub flow node (`SessionStateFlow`), and appears in the StyleGuide variants. `bun run test` 219 passed and `bun run build` succeeds.

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-316/merge-the-watcher-listener-and-deploy-daemon-into-one-watcher
- Related: [2026-08-10-docker-compose-deploy](/pages/2026-08-10-docker-compose-deploy.md)
- Related: [2026-09-28-compose-langsmith-host-env](/pages/2026-09-28-compose-langsmith-host-env.md) 
- Related: [2026-11-25-deploy-deadlock-container-cleanup](/pages/2026-11-25-deploy-deadlock-container-cleanup.md)
- Related: [2026-11-25-mnt-323-worker-generation-swap](/pages/2026-11-25-mnt-323-worker-generation-swap.md)

> **Consistency note (2026-12-02):** The Compose `deploy-worker` service and the blue/green worker swap described above were replaced by a single-node Docker Swarm stack (`docker-stack.yaml`, plus `docker-stack-deployer.yaml` for the deploy worker) with a native rolling update. The watcher still enqueues the deploy cycle on the `deploy` queue; the cycle now runs `docker stack config | docker stack deploy` through `demetra/services/daemons/swarm.py` and waits on the `api` image revision instead of the worker generation, and the deploy worker runs in the `demetra-deployer` stack. See [Swarm rolling updates replace the Compose blue/green worker swap](/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md).

> **Update (2026-12-02):** The deploy worker no longer waits for its own replacement after dispatching a `demetra-deployer` stack update. The stack is `stop-first`, so that wait would always be cut short by the SIGTERM that retires the worker running the job; `request_deployer_recreate` now returns with `pending_recreate` still set, and the next cycle, run by the replacement worker, confirms the rollout (`wait_for_revision`, prune, clear the flag). `deploy_job_timeout` budgets one revision wait per recreate step accordingly (`RECREATE_REVISION_WAITS = 1`).
