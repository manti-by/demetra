---
title: 'MNT-343: Jev and FastTrack'
generated: {by: demetra, at: '2026-12-14T00:00:00Z'}
description: Implemented a FastTrack workflow for small changes that uses a session-scoped labels column and LLM decider to skip test planning and testing agents, with verdicts mirrored to Linear tickets and appropriate flow diagrams rendered.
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

Implemented FastTrack flow for small changes (style/text updates) that skips the test-plan and tests agents, using a session-scoped `labels` column and a LangChain/OpenRouter decider model. The verdict (`FastTrack` or `FullFlow`) is decided once per session before planning and mirrored to Linear tickets. FastTrack sessions use a simplified workflow while FullFlow sessions retain the full concurrent agent flow.

## Overview

This implementation adds a FastTrack workflow that:
- Decides the flow type early using a cheap LLM call
- Skips test planning and testing for small changes
- Mirrors the verdict back to Linear tickets
- Shows the appropriate session flow diagram based on the verdict

Key components:
- New `sessions.labels` JSONB column for verdict persistence
- OpenRouter/LangChain decider model (default `openrouter/perplexity/pplx-decider-flash-v1.3`)
- Linear label sync for visibility
- Flow-specific workflow branching

## Step 1 — Session labels schema and model

**File:** demetra/library/tables.py:109
```python
Column("labels", JSONB(), nullable=False, server_default="[]")
```

Added `labels` column to `sessions` table to store flow verdicts. The column defaults to an empty array.

**File:** demetra/library/models.py:332
```python
labels: list[str] = field(default_factory=list)

@property
def is_fasttrack(self) -> bool:
    return any(label.casefold() == FASTTRACK_LABEL.casefold() 
              for label in self.labels)
```

Added labels field and helper property to `Session` model for easy FastTrack detection.

## Step 2 — Decider implementation

**File:** demetra/prompts/decide_fasttrack.md
```markdown
Answer with exactly one word and nothing else: `FASTTRACK` or `FULLFLOW`.

Choose `FASTTRACK` only when the ticket is a small, low-risk change...
```

Added strict prompt template for the decider model to ensure consistent responses.

**File:** demetra/services/llm/openrouter.py
```python
async def decide_fasttrack(task_text: str, *, task_id: str | None = None, 
                          environment: SessionEnvironment | None = None) -> bool:
    # Builds LLM with decider-specific settings
    # Parses response strictly (FASTTRACK vs FULLFLOW)
    # Records call with decider model for pricing
```

Implemented the decider service that classifies tickets as FastTrack candidates.

## Step 3 — Workflow integration

**File:** demetra/workflows/fasttrack.py
```python
async def resolve_fasttrack(context: Context) -> bool:
    # Skips decision if session already labeled
    # Skips if build/test plan exists or step past 'plan'
    # Calls decider for unlabeled sessions
    # Persists verdict and syncs to Linear
```

Main integration point that decides and persists the flow type before planning begins.

**File:** demetra/workflows/plan.py
```python
if context.session and context.session.is_fasttrack:
    # Skip test-plan agent for FastTrack
```

Modified plan workflow to skip test planning for FastTrack sessions.

## Step 4 — Frontend changes

**File:** react/src/components/SessionStateFlow.tsx
```typescript
// Renders simple chain for FastTrack
// Renders complex chain with Test Plan/Tests for FullFlow
```

Updated flow diagram to match the session's workflow type based on labels.

## Test Results

- All backend tests passed after implementation fixes
- Frontend tests verify correct diagram rendering
- Bandit security scanning clean
- Type checking passes on all changes
- Full test suite runs successfully

## Follow-ups

- Update test expectations for default decider model
- Document environment variables for label IDs
- Monitor decider accuracy in production

## References
- External: [MNT-343: Jev and FastTrack](https://linear.app/mnt/issue/MNT-343/jev-and-fasttrack)
- Related: [2026-12-11-mnt-341-session-flow-diagram-updates](/pages/2026-12-11-mnt-341-session-flow-diagram-updates.md)
- Related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents](/pages/2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md)
- Related: [2026-09-01-mnt-177-research-loop](/pages/2026-09-01-mnt-177-research-loop.md)
