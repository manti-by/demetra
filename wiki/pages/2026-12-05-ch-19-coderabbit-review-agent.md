---
title: 'CH-19: CodeRabbit review'
generated: {by: demetra, at: '2026-12-05T00:00:00Z'}
description: CodeRabbit was restored as a first-class review agent by integrating its CLI into the Docker image and wiring it into the review workflow, with opt-in feature flags and soft failure handling.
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

Restored CodeRabbit as a first-class review agent by baking its CLI into the Docker image and wiring it into the review workflow. The agent runs when enabled and an API key is present, with findings passed to the build agent on the next turn. Key decisions made it opt-in via feature flags and treat failures as soft warnings.

## Overview

The implementation:
1. Added CodeRabbit CLI to Docker image with version pinning
2. Added environment variables for configuration
3. Rewrote the dead `coderabbit_review_agent` service to run the CLI and parse findings
4. Wired it into the review workflow alongside OpenCode reviewers
5. Added tests covering all flag combinations and failure modes

## Step 1 — Docker image changes

**File:** Dockerfile

Added CodeRabbit installation with version pinning and CI mode to avoid interactive prompts:

```dockerfile
ARG CODERABBIT_VERSION=0.9.8
RUN curl -fsSL https://cli.coderabbit.ai/install.sh | CODERABBIT_VERSION="${CODERABBIT_VERSION}" CODERABBIT_INSTALL_DIR=/usr/local/bin CI=1 sh
```

## Step 2 — Configuration flags

**File:** .env.docker.example

Added opt-in flags and API key configuration:

```
# CodeRabbit CLI reviewer. The image bakes the CLI at /usr/local/bin/coderabbit;
# the reviewer runs only when IS_CODERABBIT_ENABLED is true AND CODERABBIT_API_KEY
# is set, otherwise the workflow skips it and runs the OpenCode reviewers alone.
IS_CODERABBIT_ENABLED=false
CODERABBIT_API_KEY=
CODERABBIT_REGION=us
CODERABBIT_PATH=/usr/local/bin/coderabbit
CODERABBIT_REVIEW_EVERY_ROUND=false
```

## Step 3 — Review agent implementation

**File:** demetra/services/agents/coderabbit.py

Rewrote the dead agent to:
- Run `coderabbit review --agent` with resolved API key
- Parse NDJSON findings
- Handle soft failures without aborting the review round

## Step 4 — Workflow integration

**File:** demetra/workflows/review.py

Wired CodeRabbit into the review workflow:
- Runs on first round by default (configurable to every round)
- Findings are merged with OpenCode output
- Failures are logged but don't abort the round

## Test Results

Added comprehensive tests covering:
- First-round vs every-round behavior
- Enabled/disabled states
- API key presence/absence
- Failure handling
- Finding parsing

All 1600 tests pass, including the new CodeRabbit-specific cases.

## Follow-ups

- None

## References

- External: <linear ticket URL>
- Related: [2026-11-26-mnt-324-comments-listener](/pages/2026-11-26-mnt-324-comments-listener.md)
