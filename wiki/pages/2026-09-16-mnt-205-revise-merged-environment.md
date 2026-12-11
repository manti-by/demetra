---
title: 'MNT-205 — Revise merged environment: context.environment resolver'
generated: {by: demetra, at: '2026-09-16T00:00:00Z'}
description: MNT-205 introduced a single SessionEnvironment resolver exposed as Context.environment that looks up workflow keys through project, user-shared and settings layers, raising EnvironmentConfigError when absent, and deleted the duplicate linear and llm config resolvers; all tests passed and the wiki pages were updated.
type: implementation
status: stable
session_id: ses_f55832b3effeWJy0LClcVV2V83
services: [library, workflows, settings, wiki, utils]
branch: mnt-205-revise-merged-environment
tickets: [MNT-205, MNT-147, MNT-155]
tags: [wiki, backend, feature, code-review, env, ci, regression]
related: [2026-08-10-process-environment-3-layers-encryption-uv-venv.md, 2026-08-18-categorize-settings-env-vars-by-layer.md, 2026-08-07-mnt-147-wiki-processes-pr70-review.md]
---

# MNT-205 — Revise merged environment: context.environment resolver

## TL;DR

The implementation standardized methods for resolving agent models, Linear settings, and OpenRouter settings by introducing a single SessionEnvironment resolver. This resolver is exposed as the environment property on the Context object, allowing all workflow steps and helpers to read from the same place. The outcome is a more streamlined and efficient way of managing environment settings. All tests have passed, and the necessary wiki pages have been updated.

---

## Overview

The SessionEnvironment resolver was implemented in demetra/library/models.py, which looks up workflow environment keys through three layers: project environment, user-shared environment, and settings defaults. Key files and components updated include demetra/library/exceptions.py and demetra/services/agents/opencode.py. The changes aim to provide a unified way of accessing environment settings across the application.

## Build plan

## Implementation Plan
The implementation plan involves standardizing the methods for resolving agent models, Linear settings, and OpenRouter settings by introducing a single `SessionEnvironment` resolver. This resolver will be exposed as the `environment` property on the `Context` object, allowing all workflow steps and helpers to read from the same place.

### Key Technical Decisions
- Introduce a `SessionEnvironment` resolver in `demetra/library/models.py` that looks up workflow environment keys through three layers: project environment, user-shared environment, and settings defaults.
- Raise an `EnvironmentConfigError` when a key is not found in any of the layers.
- Expose the `SessionEnvironment` resolver as the `environment` property on the `Context` object.
- Delete duplicate resolvers in `demetra/services/linear/config.py` and `demetra/services/llm/config.py` (both deleted in `68e53b7` and folded into the resolver).

## Test Results

- Session status: `resolved`
- OpenCode session id: `ses_f55832b3effeWJy0LClcVV2V83`

---

## Source — [MNT-147 Wiki processes PR #70 — branch check and CI failure root cause](/archive/2026-08-07-mnt-147-wiki-processes-pr70-review.md)

`env_get_list` must return its default when the env var is unset: `os.environ.get(name, "").split(",")` yields `[]`, silently discarding the default — this emptied `OPENCODE_REVIEW_MODELS` in CI (no review agents, empty summarizer output) and would have blocked all CORS origins (MNT-147). The fix returns the default when the variable is absent. Originally decided in [MNT-147 Wiki processes PR #70 — branch check and CI failure root cause](/archive/2026-08-07-mnt-147-wiki-processes-pr70-review.md) on 2026-08-07.

## Follow-ups

- None

> **Consistency fix (2026-09-18, Consistency Agent):** Quoted `title` containing `:` for valid YAML.

## References

- Related: [2026-08-10-process-environment-3-layers-encryption-uv-venv](/pages/2026-08-10-process-environment-3-layers-encryption-uv-venv.md), [2026-08-18-categorize-settings-env-vars-by-layer](/pages/2026-08-18-categorize-settings-env-vars-by-layer.md)
- External: https://linear.app/mnt/issue/MNT-205/revise-merged-environment

> **Consistency fix (2026-09-28, Consistency Agent):** `related:` was empty and `services:` was a ~150-entry dump of filenames/wiki slugs from the wiki generator (since trimmed to subsystem tags). The `Changed files`/`Stat` sections were a whole-tree diff, not this ticket's changeset: they correctly included the ticket's real deletions (`demetra/services/linear/config.py`, `demetra/services/llm/config.py`, both deleted in `68e53b7` and folded into the resolver) but also swept in unrelated churn — e.g. `wiki/pages/2026-09-10-mnt-200-update-research-loop.md`, `2026-09-11-mnt-203-create-related-ticket-for-research.md` and `2026-09-14-research-plan-artifact.md` shown as deleted although all three exist on HEAD, plus the never-committed duplicate `2026-09-16-mnt-205-context-environment.md`. Those sections have since been removed from this page, so no per-file counts remain below; the ticket's substance is the `SessionEnvironment` resolver in the TL;DR/Overview.

> **Consistency fix (2026-11-11, Consistency Agent):** the truncated plan bullet above was completed from the 2026-09-28 note (the two deleted config modules), and the note's present-tense reference to the removed `Changed files`/`Stat` sections was reworded to past tense.
