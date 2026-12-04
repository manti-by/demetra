---
title: 'MNT-331: Draft state for chats.'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: Implemented a draft state for chat sessions with API endpoints and frontend components, allowing users to edit title, description, and tags before running workflows via new PATCH and POST endpoints while maintaining atomic state transitions.
type: implementation
status: stable
session_id: ses_dc32c1115ffe2dgKWR40RZajRA
services: [api, library, persistence/database, pyproject, App, ChatPanel.test, ChatPanel, SessionStateFlow.test, SessionStateFlow, NewChatPage.test, NewChatPage, StyleGuide, test_chats, test_database, uv, INDEX, 2026-12-03-mnt-331-draft-state-for-chats]
branch: mnt-331-draft-state-for-chats
tickets: [MNT-331]
tags: [wiki, feature, backend, frontend]
related: [2026-11-04-chat-session-list-and-rerun.md, 2026-11-03-ch-2-single-unified-session-view.md, 2026-11-10-mnt-309-chat-template.md]
---

# MNT-331: Draft state for chats.

## TL;DR

Implemented draft state for chat sessions, allowing users to edit title, description and tags before running the workflow. New chats start in draft state and require explicit user action to begin execution. Added API endpoints for editing draft chats and triggering the workflow run.

## Overview

The changes introduce a new `draft` workflow step for chat sessions, with supporting API endpoints and frontend components:

1. New chats start in `draft` state instead of immediately enqueuing a workflow
2. Added `PATCH /api/v1/chats/{task_id}` endpoint for updating draft chat details
3. Added `POST /api/v1/chats/{task_id}/run` endpoint to start workflow execution
4. Frontend updates to support editing and running draft chats

## Step 1 — API Changes

**File:** demetra/api/chats.py

Modified the chat creation endpoint to start in draft state:

```python
async def create_chat_endpoint(
    """Create a chat-mode task in the draft state.
    Creates the chat record and its pending session atomically. The session
    starts in the ``draft`` step and no workflow is enqueued: the chat is only
    started once the user presses Run, which lets them edit the title,
    description and tags first.
```

Added new endpoints for updating and running draft chats:

```python
@router.patch("/{task_id}", response_model=Chat)
async def update_chat_endpoint(
    """Update the editable fields of a draft chat.
    Only chats still in the ``draft`` step can be edited, so a running chat's
    title and description cannot change underneath the workflow.
```

```python
@router.post("/{task_id}/run", response_model=dict)
async def run_chat_endpoint(
    """Start a draft chat's first workflow run.
    The claim moves the session out of ``draft`` atomically, so only one Run
    request can start a workflow; a chat that already started is rejected.
```

## Step 2 — Database Changes

**File:** demetra/library/models.py

Added new `UpdateChat` model for PATCH requests:

```python
class UpdateChat(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[list[str]] = None
```

## Step 3 — Frontend Changes

Added new UI components for:
- Editing draft chat details (title, description, tags)
- Run button to start workflow execution
- Visual indication of draft state

## Test Results

All 1588 tests passed, including new tests for:
- Draft state validation
- Update endpoint behavior
- Atomic state transitions
- Frontend component interactions

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-331/draft-state-for-chats
- Related: [2026-11-04-chat-session-list-and-rerun](/pages/2026-11-04-chat-session-list-and-rerun.md)
- Related: [2026-11-03-ch-2-single-unified-session-view](/pages/2026-11-03-ch-2-single-unified-session-view.md)
- Related: [2026-11-10-mnt-309-chat-template](/pages/2026-11-10-mnt-309-chat-template.md)
