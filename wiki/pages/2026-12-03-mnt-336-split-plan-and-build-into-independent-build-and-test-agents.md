---
title: 'MNT-336: Split plan and build into independent build and test agents'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: The session successfully split Demetra's monolithic build process into independent planning and building phases, introducing separate agents for feature code and tests while maintaining workflow structure and enforcing edit ownership.
type: implementation
status: stable
session_id: ses_dc36701d7ffe28qadnTmvov2J5
services: [.coderabbit, build-agent, build-solo-agent, merge-agent, plan-agent, rebase-agent, research-agent, resolve-agent, review-agent, test-plan-agent, tests-agent, validate-agent, AGENTS, library, prompts, agents/opencode, daemons/registry, daemons/status, daemons/watcher, persistence/database, runtime/plan_file, vcs/github, wiki/facts, settings, workflows, f3a4b5c6d7e8_add_sessions_test_plan_columns, App, SessionArtifacts, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide, api, test_api_coverage, test_daemon_registry, test_entrypoints, test_github, test_merge_workflow, test_models, test_rebase_workflow, test_review_fixes_workflow, test_status_listener, test_workflow_statuses, uv, INDEX, 2026-12-03-mnt-302-workflow-status-fixes, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: [MNT-336]
tags: [wiki, feature, backend]
related: [2026-09-14-opencode-agent-prompts-hardening.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-02-mnt-316-universal-watcher.md]
---

# MNT-336: Split plan and build into independent build and test agents

## TL;DR

This session implemented the split of Demetra's monolithic build process into independent planning and building phases, with separate agents for feature code and tests. The key changes include:

1. Added a new test-plan agent that derives test specifications from acceptance criteria
2. Split the build phase into concurrent feature-code and tests agents with enforced edit ownership
3. Added a post-build fix pass that re-invokes the feature agent with test failures
4. Migrated all agent definitions to the v2 permissions system
5. Persisted test plans alongside build plans and exposed them in the UI

The implementation successfully decouples test writing from feature implementation while maintaining the existing workflow structure.

## Overview

The changes restructure Demetra's build process to enforce independent test writing while maintaining the existing workflow shape. Key components:

- **Test planning**: A new agent writes test specifications before building starts
- **Concurrent building**: Feature and test agents run simultaneously with enforced file ownership
- **Post-build fixes**: A new pass handles test failures by re-invoking the appropriate agent
- **Persistence**: Test plans are stored alongside build plans and exposed in the UI

## Step 1 — Agent definition migration

Migrated all agent definitions from v1 to v2 permissions:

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

Added complementary rules to tests agent to enforce edit ownership boundaries.

## Step 2 — New agents

Added three new agent definitions:

1. **Test-plan agent**: Writes specifications from acceptance criteria
2. **Tests agent**: Implements test cases with test-only edit permissions
3. **Build-solo agent**: Fallback for when no test plan exists

**File:** .opencode/agents/tests-agent.md
```markdown
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "tests/**"
    effect: allow
  - action: edit
    resource: "**/test_*.py"
    effect: allow
```

## Step 3 — Database changes

Added persistence for test plans:

**File:** demetra/library/tables.py
```python
Column("test_plan", Text(), nullable=True)
Column("test_plan_posted", Boolean(), nullable=False, server_default="false")
```

## Step 4 — Workflow changes

Restructured the build workflow to:
1. Run test planning after build planning
2. Execute feature and test agents concurrently
3. Add a fix pass that handles test failures

**File:** demetra/workflows/build.py
Added new `run_feature_and_tests_agents()` and `run_build_fix_pass()` functions.

## Step 5 — UI integration

Updated the frontend to:
1. Show test plans alongside build plans
2. Display the new workflow steps
3. Expose test plans in the API

**File:** react/src/components/SessionStateFlow.tsx
```typescript
steps: ["plan", "awaiting_input", "test_plan"]
```

## Test Results

- All 270 backend tests pass
- Lint and type checks clean
- Migration applies cleanly
- Manual verification confirms:
  - Test plans are persisted and posted once
  - Edit ownership is enforced
  - Fix pass correctly routes failures

## Follow-ups

- None

## References

- External: https://linear.app/mnt/issue/MNT-336/split-plan-and-build-into-independent-build-and-test-agents
- Related: [2026-09-14-opencode-agent-prompts-hardening](/pages/2026-09-14-opencode-agent-prompts-hardening.md)
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)
- Related: [2026-12-02-mnt-316-universal-watcher](/pages/2026-12-02-mnt-316-universal-watcher.md)
