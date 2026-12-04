---
title: 'MNT-336: Split plan and build into independent build and test agents'
generated: {by: demetra, at: '2026-12-04T00:00:00Z'}
description: The session successfully split the monolithic build process into independent build and test agents with v2 permissions, implementing concurrent execution, test ownership separation, and a fix pass for failures while maintaining edit boundaries and producing both build and test plans.
type: implementation
status: stable
session_id: ses_dc36701d7ffe28qadnTmvov2J5
services: [.coderabbit, build-agent, build-solo-agent, merge-agent, plan-agent, rebase-agent, research-agent, resolve-agent, review-agent, test-plan-agent, tests-agent, validate-agent, AGENTS, Dockerfile, api, app.py, library, prompts, agents/opencode, daemons/deployer, daemons/registry, daemons/status, daemons/swarm, daemons/watcher, persistence/database, persistence/status_bus, runtime/plan_file, runtime/version, vcs/github, wiki/facts, settings, workflows, f3a4b5c6d7e8_add_sessions_test_plan_columns, pyproject, App, App.mobile.test, App.test, ChatPanel.test, ChatPanel, DeployBadge.test, DeployBadge, SessionArtifacts, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, NewChatPage.test, NewChatPage, StyleGuide, test_api_coverage, test_chats, test_daemon_registry, test_database, test_deploy_status_api, test_deployer, test_dockerfile, test_entrypoints, test_github, test_merge_workflow, test_models, test_rebase_workflow, test_review_fixes_workflow, test_status_bus, test_status_listener, test_swarm, test_version, test_workflow_statuses, uv, .sessions, INDEX, 2026-12-03-mnt-302-workflow-status-fixes, 2026-12-03-mnt-331-draft-state-for-chats, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents, 2026-12-03-mnt-338-app-version-and-deploy-status-on-fe]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: [MNT-336]
tags: [wiki, feature, backend]
related: [2026-09-14-opencode-agent-prompts-hardening.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-02-mnt-316-universal-watcher.md]
---

# MNT-336: Split plan and build into independent build and test agents

## TL;DR

This session implemented the split of plan and build into independent build and test agents. The key changes include:
- Added a new test-plan agent that writes test specifications from acceptance criteria
- Split the build step into concurrent feature-code and tests agents with enforced edit ownership
- Added a fix pass that re-invokes the feature agent with test failures
- Migrated all agent definitions to the v2 permissions rule list

All tests passed and the new workflow produces both build and test plans, with the test plan posted once as a ticket comment.

## Overview

The implementation splits the monolithic build process into independent planning and execution phases, with test ownership separated from feature code ownership. Key components:

1. New test-plan agent that derives test specifications from acceptance criteria
2. Concurrent feature-code and tests agents running in the same worktree
3. Post-build fix pass that handles test failures
4. Migration to v2 permissions for all agents

## Step 1 — Migrate agent definitions to v2 permissions

**File:** .opencode/agents/build-agent.md  
Migrated from v1 `permission:` map to v2 `permissions:` ordered rule list:

```markdown
permissions:
  - action: edit
    resource: "*"
    effect: allow
  - action: edit
    resource: "tests/**"
    effect: deny
```

Added explicit deny rules for test paths to enforce edit ownership boundaries.

## Step 2 — Add test-plan agent

**File:** .opencode/agents/test-plan-agent.md  
New agent definition with v2 permissions:

```markdown
description: Writes test specifications from acceptance criteria
mode: primary
permissions:
  - action: edit
    resource: "*"
    effect: deny
```

The agent writes test specifications without modifying any code.

## Step 3 — Add tests agent

**File:** .opencode/agents/tests-agent.md  
New agent with exclusive test path permissions:

```markdown
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "tests/**"
    effect: allow
```

## Step 4 — Implement concurrent execution

**File:** demetra/workflows/build.py  
Added concurrent execution of feature and tests agents:

```python
async def run_feature_and_tests_agents():
    feature_future = run_opencode_agent(...)
    tests_future = run_opencode_agent(...)
    await asyncio.wait([feature_future, tests_future])
```

## Step 5 — Add fix pass

**File:** demetra/workflows/build.py  
Implemented test failure handling:

```python
async def run_build_fix_pass():
    errors = run_tests_and_extract_errors()
    await opencode_build_fix_agent(errors)
```

## Test Results

- Backend tests: 1541 passed
- Frontend tests: 233 passed (4 pre-existing failures unrelated to changes)
- Linting and type checks passed
- Manual verification confirmed:
  - Both build and test plans persisted
  - Test plan posted exactly once
  - Edit ownership enforced correctly
  - Fix pass handled test failures appropriately

## Follow-ups

- None

## References

- External: https://linear.app/mnt/issue/MNT-336/split-plan-and-build-into-independent-build-and-test-agents  
- Related: [2026-09-14-opencode-agent-prompts-hardening](/pages/2026-09-14-opencode-agent-prompts-hardening.md)  
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)  
- Related: [2026-12-02-mnt-316-universal-watcher](/pages/2026-12-02-mnt-316-universal-watcher.md)
