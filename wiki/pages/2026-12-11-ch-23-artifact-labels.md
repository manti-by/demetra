---
title: 'CH-23: Artifact labels'
generated: {by: demetra, at: '2026-12-11T00:00:00Z'}
description: Removed redundant "View" prefix from session artifact link labels in SessionArtifacts.tsx, updating UI text, style guide, and tests while maintaining all functionality.
type: implementation
status: stable
session_id: ses_d9b491722ffeotIijrs47lLxiN
services: [wiki/index, App, ChatPanel.test, ChatPanel, SessionArtifacts.test, SessionArtifacts, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide.test, StyleGuide, sessions.test, sessions, test_react_styles, INDEX, 2026-12-11-ch-23-artifact-labels, 2026-12-11-mnt-340-visual-bugs]
branch: ch-23-artifact-labels
tickets: [CH-23]
tags: [wiki, feature, frontend]
related: [2026-09-27-mnt-225-add-copy-button.md]
---

# CH-23: Artifact labels

## TL;DR

Removed the redundant "View" prefix from all session artifact link labels in the UI by updating the JSX in `SessionArtifacts.tsx` and corresponding test assertions. The change simplifies link text (e.g. "View Linear Issue" → "Linear Issue") while maintaining all existing functionality. All tests pass with the updated label expectations.

## Overview

The change involved:
1. Removing the "View " prefix from six artifact link labels in `SessionArtifacts.tsx`
2. Updating the style guide demo to match
3. Modifying test assertions to expect the new labels

## Step 1 — Update artifact link labels

**File:** react/src/components/SessionArtifacts.tsx

Removed the "View " prefix from all artifact link labels:

```tsx
- <a href={linearUrl}>View Linear Issue</a>
+ <a href={linearUrl}>Linear Issue</a>
```

Similar changes were made for:
- Pull Request
- Build Plan
- Wiki Page
- Session Log
- Git Diff

## Step 2 — Update style guide

**File:** react/src/pages/StyleGuide.tsx

Updated the static demo to match the new labeling convention:

```tsx
- <a href="#">View Linear Issue</a>
+ <a href="#">Linear Issue</a>
```

## Step 3 — Update test assertions

**File:** react/src/components/SessionArtifacts.test.tsx

Modified all test assertions to expect the new label format:

```tsx
- expect(screen.getByText('View Linear Issue')).toBeInTheDocument();
+ expect(screen.getByText('Linear Issue')).toBeInTheDocument();
```

## Test Results

All tests passed with the updated label expectations. The changes were verified to:
- Maintain all existing link functionality
- Not affect any other component behavior
- Pass both unit and integration tests
- Pass TypeScript type checking

## Follow-ups

- None

## References

- Related: [2026-09-27-mnt-225-add-copy-button](/pages/2026-09-27-mnt-225-add-copy-button.md)
- External: <linear ticket URL>
