---
title: 'CH-19: CodeRabbit review'
generated: {by: demetra, at: '2026-12-07T00:00:00Z'}
description: The CodeRabbit review agent was restored as a first-class reviewer by integrating its CLI into the Docker image, wiring it into the review workflow with isolated error handling, and ensuring all 1602 tests passed successfully.
type: implementation
status: stable
session_id: ses_db99dfa52ffe3V5R92R63GF1PP
services: [.env.docker, AGENTS, Dockerfile, api, app.py, library, agents/coderabbit, daemons/deployer, daemons/swarm, persistence/database, persistence/status_bus, runtime/version, settings, workflows, docker-compose, docker-stack, App, App.mobile.test, App.test, ChatPanel.test, ChatPanel, DeployBadge.test, DeployBadge, SessionStateFlow.test, SessionStateFlow, NewChatPage.test, NewChatPage, StyleGuide, test_chats, test_coderabbit, test_database, test_deploy_status_api, test_deployer, test_docker_compose, test_dockerfile, test_more_coverage, test_settings, test_status_bus, test_swarm, test_version, test_workflows, .sessions, INDEX, 2026-12-03-mnt-331-draft-state-for-chats, 2026-12-03-mnt-338-app-version-and-deploy-status-on-fe, 2026-12-05-ch-19-coderabbit-review-agent]
branch: ch-19-coderabbit-review
tickets: [CH-19]
tags: [wiki, feature, backend]
related: [2026-11-26-mnt-324-comments-listener.md]
---

# CH-19: CodeRabbit review

## TL;DR

Restored CodeRabbit as a first-class review agent by baking its CLI into the Docker image and wiring it into the review workflow. The implementation isolates CodeRabbit failures from OpenCode reviews while maintaining fail-fast behavior for OpenCode errors. All tests pass with 1602 successful assertions.

## Overview

The session implemented CodeRabbit review agent integration with these key changes:

1. Added CodeRabbit CLI to Docker image with version pinning
2. Implemented environment-based authentication and feature flags
3. Wired CodeRabbit into the review workflow with isolated error handling
4. Added comprehensive tests for failure isolation scenarios

## Step 1 — Docker integration

**File:** Dockerfile

Added CodeRabbit installation with version pinning and verification:

```dockerfile
ARG CODERABBIT_VERSION=0.9.8
RUN curl -fsSL https://cli.coderabbit.ai/install.sh | CODERABBIT_VERSION="${CODERABBIT_VERSION}" CODERABBIT_INSTALL_DIR=/usr/local/bin CI=1 sh
COPY --from=builder /usr/local/bin/coderabbit /usr/local/bin/coderabbit
RUN coderabbit --version | grep -qF "${CODERABBIT_VERSION}"
```

## Step 2 — Configuration

**File:** .env.docker.example

Added environment variables for CodeRabbit configuration:

```python
# CodeRabbit CLI reviewer
IS_CODERABBIT_ENABLED=false
CODERABBIT_API_KEY=
CODERABBIT_REGION=us
CODERABBIT_PATH=/usr/local/bin/coderabbit
CODERABBIT_REVIEW_EVERY_ROUND=false
```

## Step 3 — Workflow integration

**File:** demetra/workflows/review.py

Modified review workflow to:
- Run CodeRabbit concurrently with OpenCode reviews
- Isolate CodeRabbit failures
- Maintain fail-fast for OpenCode errors

Key changes:

```python
if is_coderabbit_enabled and coderabbit_api_key and (is_coderabbit_every_round_enabled or round_index == 1):
    coderabbit_task = asyncio.create_task(_run_coderabbit_review(...))
    # OpenCode tasks run under FIRST_EXCEPTION wait
else:
    coderabbit_task = None
```

## Step 4 — Error isolation

**File:** demetra/workflows/review.py

Implemented isolated error handling:

```python
if coderabbit_task:
    if opencode_tasks:
        outcome = (await asyncio.gather(coderabbit_task, return_exceptions=True))[0]
        if isinstance(outcome, BaseException):
            logger.warning(f"CodeRabbit review failed: {outcome}")
    else:
        await asyncio.gather(coderabbit_task, return_exceptions=True)
```

## Test Results

Added comprehensive tests verifying:

1. CodeRabbit exceptions don't affect OpenCode reviews
2. OpenCode failures still propagate and cancel CodeRabbit
3. All combinations of enabled/disabled states

**Verification:**
- 1602 tests passed
- All lint/format checks clean
- Pre-commit hooks pass

## Follow-ups

- None

## References
- External: <linear ticket URL>
- Related: [2026-11-26-mnt-324-comments-listener](/pages/2026-11-26-mnt-324-comments-listener.md)
