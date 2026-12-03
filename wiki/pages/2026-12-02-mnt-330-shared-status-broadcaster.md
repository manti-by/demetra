---
title: 'MNT-330: Replace per-connection websocket polling with a shared status broadcaster'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The session status system was refactored to replace per-connection websocket polling with a Redis pub/sub broadcaster (MNT-330), reducing database load while maintaining the frontend contract and adding client reconnection with exponential backoff.
type: implementation
status: stable
session_id: ses_dc7c3541effeo3YgHyFMljWFlz
services: [.env.docker, plan-agent, research-agent, AGENTS, Dockerfile, Makefile, README, api, deployer.py, library, listener.py, prompts, queries, agents/opencode, auth/allowlist, auth/waitlist, daemons/deploy_lock, daemons/deploy_support, daemons/deployer, daemons/listener, daemons/registry, daemons/status, daemons/swarm, daemons/watcher, daemons/worker_swap, linear/__init__, linear/tasks, llm/__init__, llm/openrouter, persistence/database, persistence/queue, persistence/status_bus, runtime/plan_file, runtime/subprocess, runtime/utils, settings, watcher.py, worker.py, worker_swap.py, workflows, docker-compose, docker-stack-deployer, docker-stack, pyproject, App, ChatPanel, EnvSettings, EnvSettingsForm, EnvSettingsModal.test, EnvSettingsModal, LogConsole.test, LogConsole, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, conftest, test_api, test_api_auth, test_api_coverage, test_chat_tasks, test_chat_templates, test_chats, test_comments_workflow, test_cursor, test_daemon_registry, test_database, test_deploy_lock, test_deployer, test_docker_compose, test_docstring_tools, test_entrypoints, test_failure, test_filesystem, test_github, test_graphql, test_linear, test_linear_sync, test_listener, test_mcp, test_merge_service, test_merge_workflow, test_models, test_more_coverage, test_opencode, test_openrouter, test_plan_file, test_pricing, test_process_manager, test_project, test_queue, test_rebase_service, test_rebase_workflow, test_search, test_services, test_session_environment, test_session_logging, test_settings, test_settings_layers, test_status_bus, test_status_listener, test_subprocess, test_swarm, test_tasks, test_template, test_test, test_tools_database, test_tools_registry, test_tools_utils, test_utils, test_validate_workflow, test_venv_bootstrap, test_webhooks, test_wiki, test_worker_swap, test_workflows, uv, .sessions, INDEX, 2026-11-14-mnt-315-auto-deploy-on-master-commits, 2026-11-25-mnt-323-worker-generation-swap, 2026-11-30-ch-17-build-plan-file, 2026-12-01-mnt-316-universal-watcher, 2026-12-02-mnt-316-merge-watcher-listener-and-deploy-daemon, 2026-12-02-mnt-329-protect-in-progress-env-form-state, 2026-12-02-mnt-330-shared-status-broadcaster, 2026-12-02-swarm-rolling-deploy-replaces-blue-green]
branch: mnt-330-replace-per-connection-websocket-polling-with-a-shared-status-broadcaster
tickets: [MNT-330]
tags: [wiki, bug, frontend]
related: [2026-11-30-mnt-256-mobile-template-update.md, 2026-10-12-session-state-flow-feedback-loops.md]
---

# MNT-330: Replace per-connection websocket polling with a shared status broadcaster

## TL;DR

Replaced per-connection websocket polling with a Redis pub/sub status broadcaster to reduce database load. The system now publishes session-status changes once from the workflow write path and fans them out to subscribers. All tests passed, and the frontend contract remains unchanged while adding client reconnection with exponential backoff.

## Overview

The implementation replaces the existing per-connection polling mechanism with a centralized Redis-based pub/sub system. Key changes include:

1. New status broadcaster module handling publish/subscribe
2. Workflow write paths now publish status changes
3. Websocket endpoint maintains per-task URLs but stops polling
4. Added client reconnection logic with exponential backoff

## Step 1 — Status Bus Implementation

**File:** demetra/services/persistence/status_bus.py

Created a new module with:
- `publish_session_status` for workflow steps to push updates
- `subscribe_session_statuses` for websockets to receive updates
- Redis channel management with error handling

## Step 2 — Database Write Path Updates

**File:** demetra/services/persistence/database.py

Modified to publish after:
- `update_session_step`
- `update_session_is_research` 
- `delete_session`

Each publish happens after the relevant commit to ensure data consistency.

## Step 3 — Websocket Endpoint Changes

**File:** demetra/api/watcher.py

Replaced polling loop with:
1. Initial snapshot on connect
2. Redis subscription wait
3. Event-driven status pushes
4. Maintained existing envelope format

## Step 4 — Client Reconnection Logic

**File:** react/src/components/LogConsole.tsx

Added:
- Exponential backoff with jitter on close
- Reconnect attempts up to `STATUS_BUS_RECONNECT_MAX_DELAY`
- Maintained existing 60s session-list poll as fallback

## Step 5 — Workflow Integration

Modified workflow files to explicitly publish status changes after committing history rows, ensuring `feedback_loops` data is never stale:

**Files:**
- demetra/workflows/build.py
- demetra/workflows/lint.py  
- demetra/workflows/plan.py
- demetra/workflows/cleanup.py
- demetra/workflows/research.py
- demetra/workflows/merge.py
- demetra/workflows/rebase.py
- demetra/workflows/comments.py

## Test Results

All tests passed successfully:
- 1962 tests in 53.62s
- Full test suite including new status bus tests
- Frontend tests with updated reconnection logic
- Security scans and type checks clean

## Follow-ups

- Monitor Redis performance under production load
- Consider global authenticated socket for future list updates
- Review websocket connection metrics after deployment

## References
- External: [MNT-330](https://linear.app/mnt/issue/MNT-330/replace-per-connection-websocket-polling-with-a-shared-status)
- Related: [2026-11-30-mnt-256-mobile-template-update](/pages/2026-11-30-mnt-256-mobile-template-update.md)
- Related: [2026-10-12-session-state-flow-feedback-loops](/pages/2026-10-12-session-state-flow-feedback-loops.md)
