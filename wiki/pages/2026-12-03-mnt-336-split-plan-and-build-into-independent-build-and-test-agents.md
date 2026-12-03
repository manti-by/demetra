---
title: 'MNT-336: Split plan and build into independent build and test agents'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The session successfully split the monolithic build process into independent planning and execution phases with a new test-plan agent, concurrent feature-code and tests agents with enforced permissions, and a fix pass for test failures, resulting in all tests passing and persisted build/test plans.
type: implementation
status: stable
session_id: ses_dc36701d7ffe28qadnTmvov2J5
services: [build-agent, merge-agent, plan-agent, rebase-agent, research-agent, resolve-agent, review-agent, test-plan-agent, tests-agent, validate-agent, AGENTS, library, prompts, agents/opencode, persistence/database, runtime/plan_file, wiki/facts, settings, workflows, f3a4b5c6d7e8_add_sessions_test_plan_columns, SessionArtifacts, SessionStateFlow, api, INDEX, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: [MNT-336]
tags: [wiki, feature, backend]
related: [2026-09-14-opencode-agent-prompts-hardening.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-02-mnt-316-universal-watcher.md]
---

# MNT-336: Split plan and build into independent build and test agents

## TL;DR

This session implemented the split of planning and building into independent build and test agents. The changes introduce a new test-plan agent that writes test specifications from acceptance criteria, concurrent feature-code and tests agents with enforced edit permissions, and a fix pass that re-invokes the feature agent with test failures. All tests pass, and the new workflow produces and persists both build and test plans.

## Overview

The implementation separates the monolithic build process into distinct planning and execution phases with independent agents:

1. Test-plan agent creates test specifications from ticket acceptance criteria
2. Feature-code and tests agents run concurrently with enforced file ownership
3. Fix pass handles test failures by re-invoking the feature agent
4. All agents migrated to v2 permissions rule lists

## Step 1 — Test-plan agent implementation

**File:** .opencode/agents/test-plan-agent.md  
Added a new agent definition with:
- Temperature: 0.4
- Edit permissions denied (planning-only agent)
- Task prompt focused on deriving test cases from acceptance criteria

**File:** demetra/workflows/test_plan.py  
Added new workflow for:
- Creating fresh sessions for test planning
- Persisting test plans to database
- Posting test plans as ticket comments

## Step 2 — Concurrent build agents with permissions

**File:** .opencode/agents/build-agent.md  
Updated build agent with v2 permissions:
- Allowed edits to all files except test paths
- Explicit deny rules for test file patterns

**File:** .opencode/agents/tests-agent.md  
Added new tests agent with:
- Complementary permissions (only test files editable)
- Temperature: 0.3
- Task prompt focused on implementing test cases

## Step 3 — Database changes

**File:** demetra/library/models.py  
Added `test_plan` column to sessions table:
- Nullable text field
- Exposed alongside build plan in API responses

**File:** migration file  
Added migration for new column with unused revision ID

## Step 4 — Fix pass implementation

**File:** demetra/workflows/build.py  
Modified build workflow to:
- Run feature and test agents concurrently
- Add fix pass after both complete
- Extract actionable test errors
- Re-invoke feature agent with errors (restricting test edits)

## Test Results

All 1541 tests passed successfully, including new workflow integration tests verifying:
- Concurrent agent execution
- Edit permission enforcement
- Test plan persistence
- Fix pass behavior
- Worktree management

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-336/split-plan-and-build-into-independent-build-and-test-agents
- Related: [2026-09-14-opencode-agent-prompts-hardening](/pages/2026-09-14-opencode-agent-prompts-hardening.md)
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)
- Related: [2026-12-02-mnt-316-universal-watcher](/pages/2026-12-02-mnt-316-universal-watcher.md)
