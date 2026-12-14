---
title: 'MNT-343: Jev and FastTrack'
generated: {by: demetra, at: '2026-12-14T00:00:00Z'}
description: The FastTrack flow was implemented to optimize small changes by classifying tickets with a decider model, skipping test-plan and tests agents, and updating the UI and Linear labels accordingly.
type: implementation
status: stable
session_id: ses_d9a15d330ffegpAao4Q107Qz8Y
services: [AGENTS, api, library, prompts, queries, linear/__init__, linear/labels, linear/mutations, llm/__init__, llm/factory, llm/openrouter, persistence/database, persistence/status_bus, settings, workflows, main, b6c7d8e9f0a1_add_sessions_labels_column, pyproject, App.test, App, ChatPanel.test, ChatPanel, LogConsole.test, LogConsole, SessionStateFlow.test, SessionStateFlow, StyleGuide, sessions, test_api, test_chats, test_database, test_entrypoints, test_fasttrack, test_migrations, test_models, test_status_bus, test_wiki, test_workflows, uv, INDEX, 2026-12-11-mnt-343-jev-and-fasttrack]
branch: mnt-343-jev-and-fasttrack
tickets: [MNT-343]
tags: [wiki, feature, backend]
related: [2026-12-11-mnt-341-session-flow-diagram-updates.md, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md, 2026-09-01-mnt-177-research-loop.md]
---

# MNT-343: Jev and FastTrack

## TL;DR

This session implemented the FastTrack flow for small changes (style/text updates) that skip the test-plan and tests agents, using a decider model to classify tickets before planning. The verdict is stored in a new `sessions.labels` JSONB column and mirrored to Linear as `FastTrack`/`FullFlow` labels. The UI shows the appropriate flow diagram based on the session label.

## Overview

The FastTrack flow optimizes small changes by:
1. Adding a session-scoped `sessions.labels` column
2. Using a decider model (`openai/gpt-oss-20b` by default) to classify tickets
3. Skipping test-plan and tests agents for FastTrack sessions
4. Mirroring the verdict to Linear tickets
5. Showing the appropriate flow diagram in the UI

## Step 1 — Session labels schema and persistence

**File:** demetra/library/tables.py:109
```python
Column("labels", JSONB(), nullable=False, server_default="[]")
```

Added a JSONB column to store session labels, with model support in `Session` and `SessionState`.

## Step 2 — Decider implementation

**File:** demetra/prompts/decide_fasttrack.md
```markdown
Answer with exactly one word and nothing else: `FASTTRACK` or `FULLFLOW`.

Choose `FASTTRACK` only when the ticket is a small, low-risk change...
```

The decider uses a strict prompt to classify tickets before planning.

## Step 3 — Workflow integration

**File:** demetra/workflows/fasttrack.py
```python
async def resolve_fasttrack(context: Context) -> bool:
    # Skip if already decided or past planning
    if context.session.labels or context.session.step not in ("initial", "draft", "plan"):
        return False
    # Call decider and persist verdict
```

The workflow skips test-plan and tests agents for FastTrack sessions.

## Step 4 — UI integration

**File:** react/src/components/SessionStateFlow.tsx
```typescript
default concurrent={!isFastTrack(labels)}
```

The UI shows the simple chain for FastTrack and complex chain for FullFlow.

## Test Results

- Backend tests: 1833 passed, 2 failed (expected test updates for model default change)
- Frontend tests: All passed
- Linting/formatting: Clean
- Type checking: Only test file diagnostics

## Follow-ups

- Update test expectations for new default decider model
- Document the FastTrack flow in AGENTS.md

## References
- External: https://linear.app/mnt/issue/MNT-343/jev-and-fasttrack
- Related: [2026-12-11-mnt-341-session-flow-diagram-updates](/pages/2026-12-11-mnt-341-session-flow-diagram-updates.md)
- Related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents](/pages/2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md)
- Related: [2026-09-01-mnt-177-research-loop](/pages/2026-09-01-mnt-177-research-loop.md)
