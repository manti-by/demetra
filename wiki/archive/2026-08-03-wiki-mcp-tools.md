---
title: Wiki MCP Tools — Search, Read, and List Pages
generated: {by: demetra, at: '2026-08-03T00:00:00Z'}
description: 'Records building the in-repo wiki MCP tools (wiki_search, wiki_get_page, wiki_list_pages) with frontmatter parsing and a weighted scorer, merged as PR #68 with 28 tests — later retired in favor of the external WI MCP server.'
type: implementation
status: deprecated
session_id: ses_unknown
services: [wiki, mcp]
branch: wiki-context-integration
tickets: []
tags: [wiki, mcp, tools, knowledge-base, search]
related: [2026-08-03-agents-md-and-wiki-consistency.md, 2026-10-25-mcp-db-tools-env-sql.md, 2026-10-09-bm25-search-for-mcp-tools.md, 2026-10-15-replace-wiki-mcp-tool-with-wi.md]
---

# Wiki MCP Tools — Search, Read, and List Pages

> **Archived on 2026-12-11.** Useful info merged into [Replace the wiki MCP tool with WI and refactor demetra/tools](/pages/2026-10-15-replace-wiki-mcp-tool-with-wi.md). See `wiki/archive/` for the original.

## TL;DR

Added `demetra/tools/wiki.py` exposing `wiki_search` / `wiki_get_page` / `wiki_list_pages` so agents can consult `wiki/pages/*.md` before answering about past incidents. Parses YAML frontmatter, weighted scorer, line-anchored snippets, path-traversal safe. Wired into `tools/__init__.py`, added `pyyaml`, bumped `1.15.5`→`1.15.6`, 28 tests. Merged as PR #68 (`ea754bc`).

## Overview

Backs AGENTS.md instruction "search the wiki first via `wiki_search`" ([2026-08-03-agents-md-and-wiki-consistency](/pages/2026-08-03-agents-md-and-wiki-consistency.md)). On `wiki-context-integration`, merged to `master` (now at `1.15.7`).

## Step 1 — `demetra/tools/wiki.py` (new)

Follows `async list_tools() -> list[Tool]` / `async call_tool(name, arguments) -> ToolResult` convention, aggregated by `tools/__init__.py`.

- **Frontmatter** (`_parse_page`): strips `---`, coerces bare `-` to `"-"`, `yaml.safe_load`; invalid/non-mapping → skip with warning, no frontmatter → `meta=={}`.
- **Search** (`_search_pages`): tokenizes (stop-word + single-char removal, keeps `mcp_server.py`-like terms), scores `10×title + 5×metadata + 1×body`, sorts descending, limit default 5 max 20.
- **Snippets** (`_extract_snippets`): top 3 body lines by hit count, 200-char truncation, `L<line>:` prefix, re-sorted to doc order.

> **Superseded (2026-10-09, Consistency Agent):** the linear scorer described above
> (`10×title + 5×metadata + 1×body`) is retired. `wiki_search` now ranks with
> BM25F over cached per-field token counts in `demetra/tools/search.py`, and
> `demetra/tools/wiki.py` carries an mtime+size fingerprint cache — the page text
> is still the session record for how the tool was first built. See
> [2026-10-09-bm25-search-for-mcp-tools](/pages/2026-10-09-bm25-search-for-mcp-tools.md).
- **Resolution** (`_resolve_page`): accepts `pages/`-prefixed / extension-less names, rejects traversal outside `PAGES_ROOT`.
- **Tools:** `wiki_search` (ranked name+title+snippets), `wiki_get_page` (full Markdown), `wiki_list_pages` (catalog, no bodies). All failures → `ToolResult(is_error=True)`.

## Step 2 — Aggregate wiring

**`demetra/tools/__init__.py`** — appends wiki tools to db+proj: `return db + proj + wiki`; routes `wiki_*` names to `tools.wiki.call_tool`.

## Step 3 — Deps + version

`pyproject.toml` + `uv.lock`: added `pyyaml>=6.0.3`, version `1.15.6` (from `1.15.5`).

## Step 4 — Tests

**`tests/test_wiki_tools.py`** (217 lines, 28 tests) — temp `pages/` with 2 pages, `monkeypatch PAGES_ROOT`. Covers: frontmatter (valid/absent/invalid/non-mapping/bare-dash), tokenizer, weighted ranking, snippet truncation, traversal rejection, every `call_tool` branch, aggregate registration via `tools.list_tools`/`call_tool`.

## Test Results

- `pytest tests/test_wiki_tools.py` — 28 passed (0.28s)
- `ruff check` clean; no other gates affected.

## Update — 2026-10-15 16:21

The tool this page describes was **removed**. `demetra/tools/wiki.py` and
`tests/test_wiki_tools.py` are deleted and the wiki is now served by the external
**WI** MCP server instead (`opencode.json`); the `SEARCH` wiki weights and the
`AGENTS_DRIFT_ANCHORS` path went with it. See
[2026-10-15-replace-wiki-mcp-tool-with-wi](/pages/2026-10-15-replace-wiki-mcp-tool-with-wi.md).

## Follow-ups

- ~~Commit + PR against `master`~~ **Done** PR #68 (`ea754bc`).
- Consistency/`wiki-*` commands now at `.opencode/skills/wiki-*/SKILL.md` (commit `50755dd` — commands→skills migration).

> **Consistency fix (2026-09-18, Consistency Agent):** Mirrored body links into `related:` frontmatter.
>
> **Consistency note (2026-10-08, Consistency Agent):** the tool aggregate is now
> `db + docstrings + proj + wiki` (`demetra/tools/registry.py:23-25`) —
> docstrings joined after this page was written. Tokenization/stop-words have
> since moved to shared `demetra/tools/search.py` + `demetra/library/constants.py`.

## References

- Related: [2026-08-03-agents-md-and-wiki-consistency](/pages/2026-08-03-agents-md-and-wiki-consistency.md), [2026-10-25-mcp-db-tools-env-sql](/pages/2026-10-25-mcp-db-tools-env-sql.md)
- External: AGENTS.md Wiki section (`wiki_search`/`wiki_list_pages`/`wiki_get_page`)

> **Consistency note (2026-11-11, Consistency Agent):** The tool aggregate quoted in this page is no longer accurate in either variant: `demetra/tools/registry.py:15-19` registers **database + docstrings + logs** — there is no `proj` and no `wiki` module (`demetra/tools/wiki.py` was deleted in the 2026-10-15 tools refactor, see [2026-10-15-replace-wiki-mcp-tool-with-wi](/pages/2026-10-15-replace-wiki-mcp-tool-with-wi.md)). The wiki is served by the external **WI** MCP server instead of an in-repo tool. The scoring described above was replaced by BM25F in [2026-10-09-bm25-search-for-mcp-tools](/pages/2026-10-09-bm25-search-for-mcp-tools.md).
