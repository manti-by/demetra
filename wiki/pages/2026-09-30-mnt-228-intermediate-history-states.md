---
title: 'MNT-228: Intermediate history states'
generated: {by: demetra, at: '2026-09-30T00:00:00Z'}
description: MNT-228 captured intermediate workflow step transitions in session history by passing session_id into update_session_step to write step-only rows, and showed localized clock times in the frontend; resolved, but the history approach was superseded by MNT-251's task_id-keyed record_session_step, while the clock change remains.
type: implementation
status: stable
session_id: 8a73875f-33bb-4c95-807d-570bbb05540b
services: [persistence, workflows, api, react]
branch: mnt-228-intermediate-history-states
tickets: [MNT-228]
tags: [wiki, feature, backend, frontend]
related: [2026-07-23-session-history-modal.md, 2026-08-25-mnt-181-total-tokens-counter.md, 2026-07-23-session-tokens-audit-revalidation.md, 2026-10-16-mnt-251-session-attribution-accounting.md, 2026-10-27-mnt-260-openrouter-call-history.md]
---

# MNT-228: Intermediate history states

## TL;DR

Session history now captures intermediate step transitions across all workflow stages rather than only steps with token metrics. Passing session identifiers into step update operations enables automatic recording of timestamped history entries without requiring database schema changes. Additionally, the frontend history UI now displays localized clock times instead of relative dates.

---

## Overview

The database persistence layer (`demetra/services/persistence/database.py`) was updated to insert step-only rows into `session_history` when `update_session_step` receives a `session_id`. Workflow modules (`demetra/workflows/plan.py`, `build.py`, `lint.py`, `research.py`, and `cleanup.py`) were updated to pass `session_id` across intermediate transitions, fixing missing history for review and validation steps. In the frontend, `react/src/components/SessionHistory.tsx` was modified to format entries with localized clock times while retaining full timestamps in tooltip attributes.

## Build plan

Here is the summary of the implementation plan:

### Key Technical Decisions
- **Extend `update_session_step`**: Instead of adding ~15 duplicate `record_session_step_history` calls across workflows, add an optional `session_id` parameter directly to `update_session_step`. When provided, it inserts a `session_history` row (step + timestamp only) in the same transaction.
- **No Database Migration**: The token usage and `model` columns in `session_history` are already nullable, so step-only history rows can be inserted without schema changes.
- **Skip `session_id` on Terminal Steps**: In `cleanup.py`, `completed` and failure updates will omit `session_id` to prevent duplicate history rows, as `record_session_step_history` already writes token rows immediately following those steps.
- **Frontend**: show localized clock times for the step rows in the history UI, with the full timestamp in the tooltip.

## Test Results

- Session status: `resolved`
- OpenCode session id: `8a73875f-33bb-4c95-807d-570bbb05540b`

---

## Update — 2026-10-16 15:08

**Superseded by MNT-251.** The design here — pass `session_id` into `update_session_step` so it inserts a step-only history row in the same transaction — was replaced in [2026-10-16-mnt-251-session-attribution-accounting](/pages/2026-10-16-mnt-251-session-attribution-accounting.md) because keying step rows off `sessions.session_id` left research (which never sets that column) with zero rows and produced an `awaiting_input` double-write.

- `update_session_step(task_id, step)` now only advances `sessions.step`; it no longer writes history.
- Step rows come from `record_session_step(task_id, step)`, keyed by `task_id` and written with `kind='step'` — so a research-only task gets history without a session id.
- `kind` is now explicit on every row (`'step'` vs `'invocation'`), and the UI drives tokens/attribution from it instead of null-sniffing. (MNT-260 later added a third kind, `kind='llm_call'`, for OpenRouter calls — see [2026-10-27-mnt-260-openrouter-call-history](/pages/2026-10-27-mnt-260-openrouter-call-history.md).)

The localized-clock-time frontend change from this page remains in effect.

---

## Follow-ups

- None

## References

- Related: [2026-07-23-session-history-modal](/pages/2026-07-23-session-history-modal.md)
- Related: [2026-08-25-mnt-181-total-tokens-counter](/archive/2026-08-25-mnt-181-total-tokens-counter.md)
- Related: [2026-07-23-session-tokens-audit-revalidation](/pages/2026-07-23-session-tokens-audit-revalidation.md)
- Related: [2026-10-27-mnt-260-openrouter-call-history](/pages/2026-10-27-mnt-260-openrouter-call-history.md)
- External: https://linear.app/mnt/issue/MNT-228/intermediate-history-states

> **Consistency fix (2026-11-11, Consistency Agent):** the truncated `- **Fronte…` plan bullet was completed from the shipped frontend behaviour (localized clock times, full timestamp in the tooltip); the 2026-10-16 update's `kind` list was extended with MNT-260's third kind (`llm_call`), and the matching `related:` entry was added.
