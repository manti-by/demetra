---
title: 'MNT-171: Docstring MCP search'
generated: {by: demetra, at: '2026-09-08T00:00:00Z'}
description: 'MNT-171 added docstring_search, docstring_get and docstring_list MCP tools backed by an AST-built, fingerprint-cached index and a shared SEARCH config (PR #120); the branch also reworked bump_project_version to explicit major/minor/patch with patch default, leaving its docstring and build.py caller stale, with 45 tests passing.'
type: implementation
status: stable
session_id: '-'
services: [mcp, settings, tools, runtime, workflows]
branch: delta/feature/docstring-mcp-search
tickets: [MNT-171, MNT-176, MNT-116]
tags: [docstrings, search, mcp, settings, version-bump, version, bump, pyproject, bug-fix]
related: [2026-08-21-mnt-176-bump-version-error.md, 2026-08-03-wiki-mcp-tools.md, 2026-10-09-bm25-search-for-mcp-tools.md, 2026-10-15-replace-wiki-mcp-tool-with-wi.md]
---

# MNT-171: Docstring MCP search

## TL;DR

MCP server now exposes `docstring_search`/`docstring_get`/`docstring_list` — ranked qualified names + snippets, full docstring by name, and catalog dump. Index built in-memory from `ast` (`FunctionCollector` at `demetra/tools/docstrings.py:56`, `_FunctionCollector` before the 2026-10-15 refactor) without importing modules, cached via `(path, mtime_ns, size)` fingerprint. Same branch centralizes search config in `SEARCH` dict, hardens dispatcher, and reworks `bump_project_version` to explicit major/minor/patch. PR #120.

---

## Overview

**File:** `demetra/tools/docstrings.py:1` — `docstring_search` returns ranked `qualified_name` + source location + snippet; `docstring_get` returns full docstring; `docstring_list` dumps catalog. Names fully qualified (`module.Class.method`) from module path + scope. Definitions in `AVAILABLE_TOOLS`, registered in `demetra/tools/registry.py` (`list_tools` concatenates database/docstrings/logs; `call_tool` routes by name).

## Cache invalidation — `demetra/tools/docstrings.py:45,125`

`_load_functions` fingerprints every Python source as `(relative path, mtime_ns, size)`; reuses index until fingerprint changes. Additions/removals/edits invalidate; unchanged tree → pure in-memory scan.

## Search config — `demetra/settings.py:59`

Shared `SEARCH` dict: query/result limits, snippet limits, tokenization rules, stop words, wiki + docstring ranking weights (`docstring_name_weight`, `docstring_path_weight`). Both tools tokenize via `demetra/tools/search.py:6` (`tokenize` extracted from wiki tool), so they cannot drift. Wiki scoring in `demetra/tools/wiki.py` reads same dict.

> **Correction (2026-10-26, Consistency Agent):** `demetra/tools/wiki.py` was deleted in the 2026-10-15 tools refactor — the wiki tool is now the external WI MCP server and `SEARCH` holds only the `docstring_*` boosts (`demetra/settings.py:65-80`). `FunctionCollector` is public; the registry aggregates `database`+`docstrings`+`logs`. See [2026-10-15-replace-wiki-mcp-tool-with-wi](/pages/2026-10-15-replace-wiki-mcp-tool-with-wi.md).

> **Superseded (2026-10-09, Consistency Agent):** the `*_weight` keys named above are
> gone. `SEARCH` now carries `bm25_k1` plus per-field `*_boost` / `*_length_norm`
> pairs (`docstring_name_boost`, `docstring_path_boost`, `docstring_text_boost`,
> …), and both tools rank via `score_document` in `demetra/tools/search.py`. The
> line stands as the session record for how the shared `SEARCH` dict was first
> introduced. See [2026-10-09-bm25-search-for-mcp-tools](/pages/2026-10-09-bm25-search-for-mcp-tools.md).

## Review fixes (2026-09-11) — `demetra/tools/docstrings.py:278`, `demetra/settings.py:62`

- `docstring_search` rejects non-string `query` and `len > SEARCH["max_query_length"]` (500) before work; schema advertises same `maxLength`.
- Dispatcher `except` also catches `AttributeError` (non-mapping `arguments` via `.get`) → tool error not propagation.
- New tests in `tests/test_docstring_tools.py`: `test_search_rejects_non_string_query`, `test_search_rejects_overlong_query`.

## Version bump rework (2026-09-11) — `demetra/services/runtime/project.py:328,331`

`bump_project_version` changed from fixed minor-only to explicit axis: `is_major`/`is_minor`/`is_patch` (default `is_patch=True`, so default now increments patch not minor). More significant flag clears lower ones (`is_major → major+1.0.0`, `is_minor → major.minor+1.0`). Renamed `_VERSION_PATTERN` → `PROJECT_VERSION_PATTERN`. Supersedes all-minor contract in [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md) (`1.14.1 → 1.14.2` vs `→ 1.15.0`).

Two consumers **not** updated:

- Docstring (`project.py:334`) still says feature/bugfix bumps minor and patch resets.
- Workflow call site (`demetra/workflows/build.py:167`) still calls without `is_minor=True`, so auto bump silently switched minor→patch.

> Commit `dd4f152` on local branch, not in PR diff — confirm intended axis before merge.

## Test Results

- `ruff check` + `ruff format --check` on `settings.py`, `docstrings.py`, `search.py`, `wiki.py`, `test_docstring_tools.py`, `test_wiki_tools.py` — clean
- `pytest tests/test_docstring_tools.py tests/test_wiki_tools.py tests/test_project.py` — 45 passed (2026-09-11)

---

## Source — [MNT-176: Bump version error fix](/archive/2026-08-21-mnt-176-bump-version-error.md)

Version bumps: major is manual-only. MNT-176 removed the Epic-label major-bump branch (`is_epic`/`EPIC_LABEL`) so auto-bump could never jump `1.x.y → 2.0.0`; the always-minor contract was then superseded by the explicit `is_major`/`is_minor`/`is_patch` flags defaulting to a patch bump (`dd4f152`, Q-001 resolved). Originally decided in [MNT-176: Bump version error fix](/archive/2026-08-21-mnt-176-bump-version-error.md) on 2026-08-21; this page carries the current contract.

## Follow-ups

- Confirm `bump_project_version` default axis (patch vs minor) and whether callers expecting minor still pass `is_minor=True`.

> **Consistency note (2026-09-15, Consistency Agent):** Default bump axis `is_patch=True` verified against `demetra/services/runtime/project.py:331` and `demetra/workflows/build.py:167` (bare call → patch). Docstring at `project.py:334` still says minor — stale per 2026-09-08-docstring-mcp-search self-flag and Q-001 resolved 2026-09-11 (patch intentional). No wiki edit needed beyond this note.

> **Consistency fix (2026-09-18, Consistency Agent):** Mirrored body links into `related:` frontmatter.

## References

- Related: [2026-08-03-wiki-mcp-tools](/archive/2026-08-03-wiki-mcp-tools.md), [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md)
- External: [PR #120](https://github.com/manti-by/demetra/pull/120)

> **Consistency note (2026-11-11, Consistency Agent):** The 2026-10-08 note above says the `SEARCH` dict “holds only the `docstring_*` boosts” — it also carries the shared search limits (`default_limit` 5, `max_results` 20, `max_query_length` 500, `max_snippets` 3, `snippet_length` 200, `bm25_k1` 1.2) at `demetra/settings.py:69-84`. The bump-axis follow-up is closed (**Q-001**): the default axis is patch, and `demetra/services/runtime/project.py:335-338` still carries the stale “bumps the minor version” docstring.
