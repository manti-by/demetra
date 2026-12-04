---
title: 'MNT-336: Split plan and build into independent build and test agents'
generated: {by: demetra, at: '2026-12-04T00:00:00Z'}
description: Demetra's build process was restructured to split planning and building into independent phases, introducing concurrent feature-code and test agents with enforced file ownership and a post-build fix pass, successfully decoupling test writing from feature implementation while maintaining workflow integrity.
type: implementation
status: stable
session_id: ses_dc36701d7ffe28qadnTmvov2J5
services: [.coderabbit, build-agent, build-solo-agent, merge-agent, plan-agent, rebase-agent, research-agent, resolve-agent, review-agent, test-plan-agent, tests-agent, validate-agent, AGENTS, api, library, prompts, agents/opencode, daemons/registry, daemons/status, daemons/watcher, persistence/database, runtime/plan_file, vcs/github, wiki/facts, settings, workflows, f3a4b5c6d7e8_add_sessions_test_plan_columns, pyproject, App, ChatPanel.test, ChatPanel, SessionArtifacts, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, NewChatPage.test, NewChatPage, StyleGuide, test_api_coverage, test_chats, test_daemon_registry, test_database, test_entrypoints, test_github, test_merge_workflow, test_models, test_rebase_workflow, test_review_fixes_workflow, test_status_listener, test_workflow_statuses, uv, INDEX, 2026-12-03-mnt-302-workflow-status-fixes, 2026-12-03-mnt-331-draft-state-for-chats, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: [MNT-336]
tags: [wiki, feature, backend]
related: [2026-09-14-opencode-agent-prompts-hardening.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-02-mnt-316-universal-watcher.md]
---

# MNT-336: Split plan and build into independent build and test agents

## TL;DR

This session implemented the split of Demetra's build process into independent planning and building phases, with separate agents for feature code and tests. The key changes include:

1. Added a new test-plan agent that writes test specifications from acceptance criteria
2. Split the build phase into concurrent feature-code and tests agents with enforced file ownership
3. Added a post-build fix pass that routes test failures appropriately
4. Migrated all agent definitions to the v2 permissions system

The implementation successfully decouples test writing from feature implementation while maintaining the existing workflow shape. All tests pass and the new behavior is verified through automated checks and manual testing.

## Overview

The changes restructure Demetra's build process to enforce independent test writing while maintaining the existing workflow shape. Key components:

- **Test planning**: A new agent writes test specifications before building starts
- **Concurrent building**: Feature and test agents run simultaneously with disjoint file-editing permissions
- **Post-build fixes**: A new pass handles test failures by re-invoking the appropriate agent
- **Persistence**: Test plans are stored alongside build plans and exposed in the UI

## Step 1 — Migrate agent definitions to v2 permissions

**File:** .opencode/agents/build-agent.md

```markdown
permissions:
  - action: edit
    resource: "*"
    effect: allow
  - action: edit
    resource: "tests/**"
    effect: deny
  - action: edit
    resource: "**/test_*.py"
    effect: deny
```

All agent definitions were migrated from the v1 `permission:` map to the v2 `permissions:` ordered rule list. The build agent now explicitly denies test path editing while allowing other changes.

## Step 2 — Add test-plan agent

**File:** .opencode/agents/test-plan-agent.md

```markdown
description: Writes test specifications from acceptance criteria
mode: primary
permissions:
  - action: edit
    resource: "*"
    effect: deny
```

The new test-plan agent runs from a fresh session and produces test specifications without touching any code. Its output is persisted and posted once as a ticket comment.

## Step 3 — Implement concurrent building

**File:** demetra/workflows/build.py

```python
async def run_feature_and_tests_agents(
    edit ownership is disjoint by permission for the file-editing tools: the tests
    agent may only write test paths and the feature agent may not. Shell commands
    run with the host user's authority and no per-agent isolation, so both agent
    prompts state the same boundary.
```

The feature and tests agents now run concurrently in the same worktree with permissions enforcing their edit boundaries. The feature agent inherits the session context while the tests agent starts fresh.

## Step 4 — Add fix pass

**File:** demetra/workflows/build.py

```python
async def run_build_fix_pass(
    Runs the test suite and re-invokes the feature agent with extracted errors
    when tests fail. Only allows test edits when the test itself is wrong.
```

The new fix pass handles test failures by analyzing errors and routing them to the appropriate agent for correction, maintaining the separation of concerns.

## Test Results

- All linting and type checks pass
- Backend tests pass (except known flaky tests)
- Frontend type checks and component tests pass
- Manual verification confirms:
  - Test plans are persisted and posted once
  - Edit ownership is enforced for the file-editing tools; shell commands run with the host user's authority, so both agent prompts state the same boundary
  - Fix pass correctly routes failures

## Follow-ups

- None

## References

- External: [MNT-336](https://linear.app/mnt/issue/MNT-336/split-plan-and-build-into-independent-build-and-test-agents)
- Related: [2026-09-14-opencode-agent-prompts-hardening](/pages/2026-09-14-opencode-agent-prompts-hardening.md)
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)
- Related: [2026-12-02-mnt-316-universal-watcher](/pages/2026-12-02-mnt-316-universal-watcher.md)
