---
title: 'MNT-343: Jev and FastTrack'
generated: {by: demetra, at: '2026-12-11T00:00:00Z'}
description: Implemented a FastTrack flow for small changes that skips test planning and testing agents, using a decider model to classify tickets and storing verdicts in sessions.labels while mirroring to Linear, with UI updates to show different flow diagrams.
type: implementation
status: stable
session_id: ses_d9a15d330ffegpAao4Q107Qz8Y
services: [AGENTS, library, prompts, queries, linear/__init__, linear/labels, linear/mutations, llm/__init__, llm/factory, llm/openrouter, persistence/database, persistence/status_bus, settings, workflows, main, b6c7d8e9f0a1_add_sessions_labels_column, pyproject, App.test, App, ChatPanel.test, ChatPanel, LogConsole.test, LogConsole, SessionStateFlow.test, SessionStateFlow, StyleGuide, api, sessions, test_api, test_chats, test_database, test_entrypoints, test_fasttrack, test_migrations, test_models, test_status_bus, test_wiki, test_workflows, uv, INDEX, 2026-12-11-mnt-343-jev-and-fasttrack]
branch: mnt-343-jev-and-fasttrack
tickets: [MNT-343]
tags: [wiki, feature, backend]
related: [2026-12-11-mnt-341-session-flow-diagram-updates.md, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md, 2026-09-01-mnt-177-research-loop.md]
---

# MNT-343: Jev and FastTrack

## TL;DR

Implemented FastTrack flow for small changes, allowing sessions to skip test planning and testing agents when only minor updates are needed. Added a decider model to classify tickets as FastTrack (style/text changes) or FullFlow (behavioral changes), with verdicts stored in `sessions.labels` and mirrored to Linear. The UI now shows different flow diagrams based on the session type.

## Overview

The FastTrack flow optimizes small changes by skipping the test-plan and tests agents, running only the plan and build agents. A decider model (`openrouter/perplexity/pplx-decider-flash-v1.3` by default) classifies tickets before planning, storing the verdict in a new `sessions.labels` JSONB column and mirroring it to Linear as `FastTrack`/`FullFlow` labels.

## Step 1 — Add session labels storage

**File:** demetra/library/models.py:353
```python
class Session:
    labels: list[str] = field(default_factory=list)

    @property
    def is_fasttrack(self) -> bool:
        return any(label.casefold() == FASTTRACK_LABEL.casefold() for label in self.labels)
```

**File:** demetra/library/tables.py:110
```python
sessions = Table(
    Column("labels", JSONB(), nullable=False, server_default="[]"),
)
```

Added a `labels` field to `Session` and the corresponding database column to store the flow verdict.

## Step 2 — Implement decider model

**File:** demetra/prompts/decide_fasttrack.md
```markdown
Decide whether a software ticket is a small change that can skip the dedicated test-plan and test agents.

Answer with exactly one word and nothing else: `FASTTRACK` or `FULLFLOW`.

Choose `FASTTRACK` only when the ticket is a small, low-risk change...
```

**File:** demetra/services/llm/openrouter.py
```python
async def decide_fasttrack(
    model: str, task: Task
) -> Literal["FASTTRACK", "FULLFLOW"]:
    """Ask the decider model whether the task is a small change."""
```

Added the prompt and LLM integration for classifying tickets as FastTrack (style/text changes) or FullFlow (behavioral changes).

## Step 3 — Add FastTrack workflow

**File:** demetra/workflows/fasttrack.py
```python
async def resolve_fasttrack(context: Context) -> None:
    """Resolve the session flow, skipping when already decided."""
    if context.session.labels or context.session.test_plan or context.session.step != "plan":
        return

    verdict = await decide_fasttrack(context.environment.openrouter_decider_model, context.task)
    await set_session_labels(context, [verdict])
    await mirror_labels_to_linear(context, verdict)
```

The workflow decides the flow type once per session, skipping if already decided or past planning.

## Step 4 — Update build flow

**File:** demetra/workflows/build.py
```python
if session.is_fasttrack or not session.test_plan:
    # FastTrack or legacy single-agent build
    await run_build_solo_agent(context)
else:
    # Full flow with concurrent build and test agents
    await run_build_and_test_agents(context)
```

Modified the build flow to use the appropriate agent configuration based on the session type.

## Step 5 — Update UI flow diagram

**File:** react/src/components/SessionStateFlow.tsx
```typescript
const showConcurrentFlow = !session.labels.includes("FastTrack");
```

The UI now shows different flow diagrams based on the session type - simple chain for FastTrack, concurrent chain for FullFlow.

## Test Results

All 1835 tests passed, including new tests for:
- Session labels round-trip over status bus
- FastTrack wiki page validation
- Decider model integration
- Label mirroring to Linear
- Flow diagram rendering

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-343/jev-and-fasttrack
- Related: [2026-12-11-mnt-341-session-flow-diagram-updates](/pages/2026-12-11-mnt-341-session-flow-diagram-updates.md)
- Related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents](/pages/2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md)
- Related: [2026-09-01-mnt-177-research-loop](/pages/2026-09-01-mnt-177-research-loop.md)
