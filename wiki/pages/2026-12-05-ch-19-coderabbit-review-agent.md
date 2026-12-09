---
title: 'CH-19: CodeRabbit review'
generated: {by: demetra, at: '2026-12-07T00:00:00Z'}
description: The session successfully integrated CodeRabbit as a review agent in Demetra by adding its CLI to the Docker image, configuring authentication, updating the agent service, and wiring it into the review workflow to combine findings with OpenCode results.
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

This session implemented CodeRabbit as a first-class review agent in Demetra. The CodeRabbit CLI was added to the Docker image, authenticated via an API key, and wired into the review workflow. Findings from CodeRabbit are now parsed and passed to the build agent alongside OpenCode findings. The implementation includes feature flags to control when CodeRabbit runs and handles incomplete runs gracefully.

## Overview

The goal was to restore CodeRabbit as a review agent in Demetra. This required:

1. Adding the CodeRabbit CLI to the Docker image
2. Authenticating CodeRabbit via an API key
3. Updating the dead `coderabbit_review_agent` service to run CodeRabbit and parse its findings
4. Wiring CodeRabbit into the review workflow so its findings are summarized alongside OpenCode findings

## Step 1 — Add CodeRabbit CLI to Docker image

**File:** Dockerfile

```dockerfile
ARG CODERABBIT_VERSION=0.9.8
RUN curl -fsSL https://cli.coderabbit.ai/install.sh | CODERABBIT_VERSION="${CODERABBIT_VERSION}" CODERABBIT_INSTALL_DIR=/usr/local/bin CI=1 sh
COPY --from=builder /usr/local/bin/coderabbit /usr/local/bin/coderabbit
RUN coderabbit --version | grep -qF "${CODERABBIT_VERSION}"
```

The CodeRabbit CLI is installed via its installer script, pinned to version 0.9.8. The binary is copied to `/usr/local/bin` and its version is verified.

## Step 2 — Add CodeRabbit authentication

**File:** .env.docker.example

```env
IS_CODERABBIT_ENABLED=false
CODERABBIT_API_KEY=
CODERABBIT_REGION=us
CODERABBIT_PATH=/usr/local/bin/coderabbit
CODERABBIT_REVIEW_EVERY_ROUND=false
```

CodeRabbit runs only when `IS_CODERABBIT_ENABLED` is true and `CODERABBIT_API_KEY` is set. By default, it reviews only the first round of each build loop unless `CODERABBIT_REVIEW_EVERY_ROUND` is enabled.

## Step 3 — Update CodeRabbit agent

**File:** demetra/services/agents/coderabbit.py

The `coderabbit_review_agent` was updated to run `coderabbit review --agent` and parse its NDJSON `finding` events into `CodeRabbitFinding` records. Findings are only retained when the exit code is 0:

```python
if exit_code != 0:
    logger.warning(f"CodeRabbit review incomplete (exit code {exit_code}): {stderr.strip()[:500]}")
else:
    coderabbit_findings = findings
```

## Step 4 — Wire CodeRabbit into review workflow

**File:** demetra/workflows/review.py

CodeRabbit was added to `run_review_agents` so its findings join the LLM-summarized review output that `run_build_step` feeds to the build agent on the next turn. The CodeRabbit task is awaited separately from the OpenCode tasks:

```python
coderabbit_task = asyncio.create_task(
    coderabbit_review_agent(target_path, environment=environment),
    name="coderabbit_review",
)
```

## Test Results

A new test `test_run_review_agents_discards_findings_from_an_incomplete_coderabbit_run` was added to verify that incomplete CodeRabbit runs don't contribute findings:

```python
async def test_run_review_agents_discards_findings_from_an_incomplete_coderabbit_run(self):
    mock_coderabbit_agent.return_value = (
        1,
        [{"severity": "major", "file_name": "demetra/app.py", ...}],
        "review interrupted",
    )
    await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())
    assert "Fix the CodeRabbit bug" not in review_output
```

All tests pass:

```
$ pytest tests/test_workflows.py -k TestWorkflowReview
====================== 15 passed, 94 deselected in 0.79s =======================
```

## Follow-ups

- None

## References

- External: -
- Related: [2026-11-26-mnt-324-comments-listener](/pages/2026-11-26-mnt-324-comments-listener.md)
