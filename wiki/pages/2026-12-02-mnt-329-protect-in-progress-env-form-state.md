---
title: 'MNT-329: Protect in-progress env form state from background refreshes'
generated: {by: demetra, at: '2026-12-02T00:00:00Z'}
description: The React frontend's environment settings form was enhanced to protect in-progress edits from background refreshes by isolating draft state, adding dirty/focused tracking, and deferring reconciliation, with all tests passing and changes committed in version 1.20.11.
type: implementation
status: stable
session_id: ses_dca04d09cffeB9AMR4K3ASdcNt
services: [pyproject, EnvSettings, EnvSettingsForm, EnvSettingsModal.test, EnvSettingsModal, uv, .sessions, INDEX, 2026-12-02-mnt-329-protect-in-progress-env-form-state, api, persistence, react]
branch: mnt-329-protect-in-progress-env-form-state-from-background-refreshes
tickets: [MNT-329, MNT-192]
tags: [wiki, bug, frontend, env, encryption]
related: [2026-11-30-mnt-256-mobile-template-update.md, 2026-08-31-mnt-192-env-edit-button.md]
---

# MNT-329: Protect in-progress env form state from background refreshes

## TL;DR

This session implemented protection for in-progress environment form edits against background refreshes in the React frontend. The solution separates draft state from server data, adds dirty/focused guards, and defers reconciliation until submission. All tests passed, and the changes were committed with version bump to 1.20.11.

## Overview

Following up on [2026-11-30-mnt-256-mobile-template-update](/pages/2026-11-30-mnt-256-mobile-template-update.md), this change completes the hardening of environment settings form state management by:

1. Physically separating draft state from server data
2. Adding dirty/focused state tracking
3. Implementing deferred reconciliation
4. Preserving edit/cancel functionality

## Step 1 — Extract form component with isolated draft state

**File:** react/src/components/EnvSettingsForm.tsx

```typescript
export interface EnvDraft {
  key: string;
  value: string;
  encrypted: boolean;
  editingKey: string | null;
}

export const EMPTY_DRAFT: EnvDraft = {
  key: "",
  value: "",
  encrypted: false,
  editingKey: null,
};
```

The new `EnvSettingsForm` component encapsulates all draft state and input handling, with clear props interface for parent coordination.

## Step 2 — Add dirty/focused tracking

**File:** react/src/components/EnvSettingsForm.tsx

```typescript
onFocus={() => onFocusChange(true)}
onBlur={handleBlur}
```

The form tracks focus state and bubbles it to the parent modal, which uses this to determine when to defer incoming updates.

## Step 3 — Implement deferred reconciliation

**File:** react/src/components/EnvSettingsModal.tsx

```typescript
const [pendingEntries, setPendingEntries] = useState<EnvEntry[] | null>(null);

useEffect(() => {
  if (!isFocused && !isDirty && pendingEntries) {
    setEntries(pendingEntries);
    setPendingEntries(null);
  }
}, [isFocused, isDirty, pendingEntries]);
```

Incoming updates are stashed in `pendingEntries` when the form is dirty or focused, then applied when the form becomes idle.

## Step 4 — Preserve edit/cancel flow

**File:** react/src/components/EnvSettingsModal.tsx

```typescript
const handleCancel = useCallback(() => {
  if (draft.editingKey) {
    // Preserve existing entry when cancelling edit
    setDraft(EMPTY_DRAFT);
  } else {
    // Clear new entry draft
    setDraft({ ...EMPTY_DRAFT, key: draft.key });
  }
}, [draft]);
```

The cancel flow maintains UX expectations while working with the new state model.

## Test Results

All 1929 tests passed, including new test cases for:
- Draft state preservation during background refreshes
- Dirty/focused state tracking
- Deferred reconciliation behavior
- Edit/cancel flow correctness

## Source — [MNT-192 Add edit button for env settings](/archive/2026-08-31-mnt-192-env-edit-button.md)

Encrypted env values are never blanked by an edit: sending an empty value for an encrypted entry preserves the stored ciphertext (the upsert looks up the current key, then `previous_key` on rename — forgetting `previous_key` wiped the secret on rename), and the frontend refuses to save with encryption unchecked and a blank value. Shared validation constants (`ENV_KEY_RE`, `MAX_ENV_KEY_LENGTH`, `MAX_ENV_VALUE_LENGTH`) live in `demetra/library/env.py`, mirrored in `react/src/utils/envFile.ts`. Originally decided in [MNT-192 Add edit button for env settings](/archive/2026-08-31-mnt-192-env-edit-button.md) on 2026-08-31.

## Follow-ups

- None

## References
- External: [MNT-329](https://linear.app/mnt/issue/MNT-329/protect-in-progress-env-form-state-from-background-refreshes)
- Related: [2026-11-30-mnt-256-mobile-template-update](/pages/2026-11-30-mnt-256-mobile-template-update.md)
- Related: [2026-08-31-mnt-192-env-edit-button](/archive/2026-08-31-mnt-192-env-edit-button.md)
