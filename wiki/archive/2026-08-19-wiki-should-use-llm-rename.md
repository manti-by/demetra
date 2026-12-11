---
title: Rename wiki budget_exceeded to should_use_llm
generated: {by: demetra, at: '2026-08-19T00:00:00Z'}
description: 'Records the purely nominal wiki rename of budget_exceeded() to should_use_llm() so the predicate reads as a significance threshold rather than a cost ceiling, leaving the WIKI_LLM_BUDGET_* env vars untouched; outcome: 64 wiki tests passed, later fully superseded when all pages became LLM-authored by compose_wiki_page.'
type: implementation
status: deprecated
session_id: opencode
services: [wiki]
branch: master
tickets: []
tags: [wiki, naming, refactor, llm]
related: [2026-08-07-split-wiki-service-into-subpackage.md, 2026-08-18-migrate-llm-groq-to-openrouter.md, 2026-10-08-llm-authored-wiki-pages.md, 2026-08-07-mnt-147-wiki-processes-pr70-review.md]
---

# Rename wiki budget_exceeded to should_use_llm

> **Archived on 2026-12-11.** Useful info merged into [LLM-authored wiki pages and normalized frontmatter](/pages/2026-10-08-llm-authored-wiki-pages.md). See `wiki/archive/` for the original.

## TL;DR

Renamed wiki gate `budget_exceeded()` → `should_use_llm()` across `demetra/services/wiki/` and `tests/test_wiki.py`. Behavior unchanged: LLM polish (`summarize_session`) runs only when `WIKI_LLM_BUDGET_FILES` (8) or `WIKI_LLM_BUDGET_LINES` (200) exceeded. All 64 wiki tests pass, ruff clean.

## Overview

Wiki pages are deterministic scaffold (`render_wiki_page`); LLM generates only TL;DR/Overview for large sessions. `budget_exceeded` read like a cost ceiling ("skip LLM when overspent") while the call site is a significance threshold ("session warrants LLM spend"), so `render.py` read backwards. Env var names (`WIKI_LLM_BUDGET_FILES`/`WIKI_LLM_BUDGET_LINES`) kept — only predicate renamed.

## Changes

- `demetra/services/wiki/facts.py:122` — `def should_use_llm(facts: dict) -> bool: return len(facts["files"]) > service.WIKI["llm_budget_files"] or facts["changed_lines"] > service.WIKI["llm_budget_lines"]`
- `demetra/services/wiki/render.py:194` — `if service.should_use_llm(facts=facts): polished_summary = await service.summarize_session(...)`
- `demetra/services/wiki/__init__.py` — facade import/`__all__` updated (alphabetical)
- `tests/test_wiki.py` — `TestBudgetExceeded` → `TestShouldUseLlm`; methods renamed to new semantics

## Test Results

- `uv run pytest tests/test_wiki.py -q` — 64 passed
- `uv run pytest tests/ -q -k "wiki or render"` — 96 passed
- `uv run ruff check demetra/services/wiki/ tests/test_wiki.py` — pass

## Follow-ups

- None

> **Consistency fix (2026-09-18, Consistency Agent):** Mirrored body links into `related:` frontmatter.
>
> **Consistency note (2026-10-08, Consistency Agent):** Superseded by
> [2026-10-08-llm-authored-wiki-pages](/pages/2026-10-08-llm-authored-wiki-pages.md) — `should_use_llm`,
> `WIKI_LLM_BUDGET_*`, `render_wiki_page` and `summarize_session` are deleted;
> every session page is now authored by `compose_wiki_page`. Kept as the
> session record.

## References

- Related: [2026-08-07-split-wiki-service-into-subpackage](/archive/2026-08-07-split-wiki-service-into-subpackage.md), [2026-08-18-migrate-llm-groq-to-openrouter](/pages/2026-08-18-migrate-llm-groq-to-openrouter.md), [2026-10-08-llm-authored-wiki-pages](/pages/2026-10-08-llm-authored-wiki-pages.md)
- See also: [2026-08-07-mnt-147-wiki-processes-pr70-review](/archive/2026-08-07-mnt-147-wiki-processes-pr70-review.md) — earlier wiki-service session (PR #70 CI regression in `env_get_list`).
