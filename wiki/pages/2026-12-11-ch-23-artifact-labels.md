---
title: 'CH-23: Artifact labels'
generated: {by: demetra, at: '2026-12-11T00:00:00Z'}
description: Removed the redundant "View" prefix from all session artifact link labels in the UI by updating the JSX in SessionArtifacts.tsx and corresponding test assertions, with all tests passing successfully.
type: implementation
status: stable
session_id: ses_d9b491722ffeotIijrs47lLxiN
services: [wiki/index, App, ChatPanel.test, ChatPanel, SessionArtifacts.test, SessionArtifacts, SessionList.test, SessionList, SessionStateFlow.test, SessionStateFlow, StyleGuide.test, StyleGuide, sessions.test, sessions, test_react_styles, INDEX, 2026-12-11-mnt-340-visual-bugs]
branch: ch-23-artifact-labels
tickets: [CH-23]
tags: [wiki, feature, frontend]
related: []
---

# CH-23: Artifact labels

## TL;DR

Removed the "View" prefix from all session artifact link labels in the UI, including Linear Issue, Pull Request, Build Plan, Research Report, Test Plan and History. The change was implemented by directly editing the JSX text nodes in `SessionArtifacts.tsx` and updating corresponding test assertions. All tests pass with the new label format.

## Overview

The session artifacts component previously prefixed every link label with "View" (e.g. "View Linear Issue"). This was deemed redundant since the links are clearly interactive elements. The change:

1. Removes the "View " prefix from all six artifact link labels
2. Updates test assertions to match the new text
3. Maintains the same component structure and behavior

## Step 1 — Update SessionArtifacts component

**File:** react/src/components/SessionArtifacts.tsx

Changed all artifact link labels from "View <Type>" to just "<Type>". For example:

```tsx
- <a href={linearUrl}>View Linear Issue</a>
+ <a href={linearUrl}>Linear Issue</a>
```

## Step 2 — Update StyleGuide demo

**File:** react/src/pages/StyleGuide.tsx

Mirrored the same label change in the static demo section of the style guide to maintain consistency.

## Step 3 — Update test assertions

**File:** react/src/components/SessionArtifacts.test.tsx

Updated all test queries and assertions to match the new label format. This included:

- 29 test cases checking various artifact combinations
- Fixed ambiguous assertions where link text matched modal titles
- Updated snapshot tests

**File:** react/src/pages/StyleGuide.test.tsx

Updated the style guide tests to verify the demo links show the new label format.

## Test Results

All tests passed:

```
✓ src/pages/StyleGuide.test.tsx (2 tests) 786ms
✓ src/components/SessionArtifacts.test.tsx (29 tests) 1250ms
Test Files  2 passed (2)
Tests  31 passed (31)
```

TypeScript type checking also passed with no errors.

## Follow-ups

- None

## References

- External: <linear ticket URL>
