---
title: 'MNT-341: Session flow diagram updates'
generated: {by: demetra, at: '2026-12-11T00:00:00Z'}
description: This session implemented updates to the session flow diagram for MNT-341 to support concurrent agent execution visualization, adding a new active_steps field, parallel agent chips, and a Merged node while maintaining backward compatibility through a SHOW_CONCURRENT_FLOW feature flag.
type: implementation
status: stable
session_id: ses_d9abf6b0fffeb6d99vj3p8lo2W
services: [AGENTS, Dockerfile, docker-entrypoint, api, library, persistence/database, persistence/status_bus, runtime/subprocess, workflows, a5b6c7d8e9f0_add_sessions_active_steps_column, pyproject, App, App.test, ChatPanel.test, ChatPanel, LogConsole.test, LogConsole, SessionStateFlow.test, SessionStateFlow, StyleGuide, sessions, sk, test_api, test_chats, test_database, test_models, test_session_logging, test_status_bus, test_validate_workflow, test_workflows, uv, INDEX, 2026-12-11-mnt-341-session-flow-diagram-updates]
branch: mnt-341-session-flow-diagram-updates
tickets: [MNT-341]
tags: [wiki, feature, frontend]
related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md, 2026-10-12-session-state-flow-feedback-loops.md, 2026-12-11-mnt-340-visual-bugs.md]
---

# MNT-341: Session flow diagram updates

## TL;DR

This session implemented updates to the session flow diagram to reflect the new test plan and test agents, while maintaining backward compatibility through a feature flag. The changes include:
1. Added a new `active_steps` field to track concurrent agent execution
2. Created a concurrent flow variant with parallel agent chips and a new "Merged" node
3. Maintained the existing simple flow through a `SHOW_CONCURRENT_FLOW` flag
4. Added visual connections between related nodes (Test Plan → Tests)

All acceptance criteria were met, with tests passing and visual verification confirming correct arrow rendering.

## Overview

The implementation added support for visualizing concurrent agent execution in the session flow diagram while maintaining backward compatibility. Key changes included:

1. A new `active_steps` JSONB column in the sessions table to track currently running agents
2. Status bus updates to handle concurrent step states
3. Workflow modifications to publish active step sets
4. React component updates for the concurrent visualization
5. Comprehensive test coverage for both backend and frontend changes

## Step 1 — Database Schema Changes

**File:** demetra/library/tables.py:109
```python
Column("active_steps", JSONB(), nullable=False, server_default="[]")
```

Added the new column to track currently active agent steps. The column uses PostgreSQL's JSONB type for efficient storage and querying of the list data.

## Step 2 — Model Updates

**File:** demetra/library/models.py:497
```python
active_steps: list[str] = field(default_factory=list)
```

Added the field to `SessionState` to flow through the system while maintaining backward compatibility with existing status consumers.

## Step 3 — Database Operations

**File:** demetra/services/persistence/database.py:1666-1697
```python
async def update_session_active_steps(*, task_id: str, active_steps: Sequence[str]) -> None:
    """Replace the agent steps a session currently runs concurrently..."""
    try:
        async with get_connection() as connection:
            await connection.execute(
                sessions.update()
                .where(sessions.c.task_id == task_id)
                .values(active_steps=list(active_steps), updated_at=datetime.now(UTC))
            )
            await connection.commit()
    except (SQLAlchemyError, OSError) as e:
        logger.warning(f"Failed to record the active agent steps for {task_id}: {e}")
        return
    await _broadcast_session_state(task_id=task_id)
```

Added a new operation to update active steps while maintaining the existing step transition behavior.

## Step 4 — Status Bus Handling

**File:** demetra/services/persistence/status_bus.py:75-89
```python
def _decode_active_steps(raw: Any) -> list[str]:
    """Coerce a published active-step list..."""
    if not isinstance(raw, list):
        return []
    return [step for step in raw if isinstance(step, str)]
```

Added defensive decoding of the active steps list to handle malformed or missing data from older clients.

## Step 5 — Workflow Integration

**File:** demetra/workflows/build.py:199-222
```python
await update_session_active_steps(task_id=context.task.id, active_steps=["build", "tests"])
```

Modified workflows to publish active step sets when agents run concurrently, with proper cleanup in `finally` blocks.

## Step 6 — React Component Updates

**File:** react/src/components/SessionStateFlow.tsx
Added support for:
- Concurrent flow stages with parallel agent chips
- New "Merged" node after GitHub
- Test Plan → Tests forward edge
- Feature flag to toggle between simple and concurrent views

## Step 7 — CSS Updates

**File:** react/src/App.css
Added styles for:
- Parallel agent chips and their containers
- Stage grouping layouts
- Forward edge rendering
- Responsive behavior

## Test Results

All tests passed, including:
- 1767 backend pytest cases
- Comprehensive React component tests
- Type checking
- Linting
- Visual verification of arrow rendering via Playwright

The implementation meets all acceptance criteria while maintaining backward compatibility through the feature flag.

## Follow-ups

- [MNT-343](https://linear.app/mnt/issue/MNT-343/jev-and-fasttrack) will handle removing the feature flag once the concurrent flow is fully validated

## References
- External: [MNT-341: Session flow diagram updates](https://linear.app/mnt/issue/MNT-341/session-flow-diagram-updates)
- Related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents](/pages/2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md)
- Related: [2026-10-12-session-state-flow-feedback-loops](/pages/2026-10-12-session-state-flow-feedback-loops.md)
- Related: [2026-12-11-mnt-340-visual-bugs](/pages/2026-12-11-mnt-340-visual-bugs.md)
