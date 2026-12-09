---
title: 'MNT-336: Split plan and build into independent build and test agents'
generated: {by: demetra, at: '2026-12-08T00:00:00Z'}
description: The session successfully split the monolithic plan→build workflow into independent build and test agents by adding a test-plan agent, running feature-code and tests agents concurrently with enforced edit ownership, and implementing a fix pass for test failures while maintaining existing workflow structure.
type: implementation
status: stable
session_id: ses_dc36701d7ffe28qadnTmvov2J5
services: [build-agent, build-solo-agent, merge-agent, plan-agent, rebase-agent, research-agent, resolve-agent, review-agent, test-plan-agent, tests-agent, validate-agent, AGENTS, library, prompts, agents/opencode, chat/__init__, chat/tasks, persistence/database, runtime/plan_file, runtime/subprocess, wiki/facts, settings, workflows, f3a4b5c6d7e8_add_sessions_test_plan_columns, SessionArtifacts, SessionStateFlow, api, INDEX, 2026-12-08-agent-context-handling-audit, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: [MNT-336]
tags: [wiki, feature, backend]
related: [2026-09-14-opencode-agent-prompts-hardening.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-01-mnt-316-universal-watcher.md]
---

# MNT-336: Split plan and build into independent build and test agents

## TL;DR

This session implemented the split of the monolithic "plan → build" workflow into independent build and test agents. The key changes include: adding a test-plan agent that writes test specifications from acceptance criteria, running feature-code and tests agents concurrently with enforced edit ownership, and adding a fix pass that re-invokes the feature agent with test failures. The implementation successfully separates test design from implementation while maintaining the existing workflow structure.

## Overview

The changes create a parallel planning and building structure where:
1. A test-plan agent writes test specifications from acceptance criteria
2. Feature-code and tests agents run concurrently with mutually exclusive file permissions
3. A fix pass handles test failures by re-invoking the appropriate agent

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
    resource: "**/tests/**"
    effect: deny
  - action: edit
    resource: "conftest.py"
    effect: deny
```

All eight existing agent definitions were migrated from the v1 `permission:` map to the v2 ordered `permissions:` list format. The build agent now explicitly denies edits to test paths while allowing other edits.

## Step 2 — Add new test-plan and tests agents

**File:** .opencode/agents/test-plan-agent.md

```markdown
---
description: Writes test specifications from acceptance criteria
mode: primary
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: shell
    resource: "*"
    effect: allow
---
```

The test-plan agent operates in read-only mode, writing only its artifact file. The tests agent has complementary permissions that only allow editing test files.

## Step 3 — Implement concurrent agent execution

**File:** demetra/workflows/build.py

The feature and tests agents run concurrently using `asyncio.gather` with:
- Shared worktree but disjoint edit permissions
- Feature agent inherits session context
- Tests agent runs in a fresh session
- Both sessions captured separately

## Step 4 — Add fix pass workflow

**File:** demetra/workflows/build.py

The fix pass:
1. Runs test suite after initial build
2. Extracts actionable errors
3. Re-invokes feature agent with errors
4. Only allows test edits when the test itself is wrong
5. Repeats up to `MAX_BUILD_FIX_ATTEMPTS` times

## Step 5 — Add test plan persistence

**File:** demetra/library/tables.py

```python
Column("test_plan", Text(), nullable=True)
Column("test_plan_posted", Boolean(), nullable=False, server_default="false")
```

The test plan is:
- Persisted in the session table
- Posted once as a ticket comment
- Exposed wherever build plans are shown
- Cleaned up with worktree removal

## Test Results

- All backend tests pass (1640/1640)
- Frontend type checks pass
- Linting and formatting checks pass
- Manual verification confirms:
  - Test plans are persisted and posted once
  - Feature and tests agents respect edit boundaries
  - Fix pass correctly routes failures
  - All existing workflows continue working

## Follow-ups

- None

## References

- External: https://linear.app/mnt/issue/MNT-336/split-plan-and-build-into-independent-build-and-test-agents
- Related: [2026-09-14-opencode-agent-prompts-hardening](/pages/2026-09-14-opencode-agent-prompts-hardening.md)
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)
- Related: [2026-12-01-mnt-316-universal-watcher](/pages/2026-12-01-mnt-316-universal-watcher.md)
