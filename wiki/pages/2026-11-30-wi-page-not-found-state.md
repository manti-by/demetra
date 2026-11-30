---
title: 'WI page-not-found is not a transport failure'
generated: {by: demetra, at: '2026-11-30T00:00:00Z'}
description: Every recorded WI MCP failure was a genuine missing page under wiki/pages/ (README.md, QUESTIONS.md, renamed and archived pages), not a transport fault; the fused "page not found or path outside wiki directory" error made a wrong guess look like a server error, so WI and the Python reference now report absence and path escape as separate messages.
type: debug
status: stable
session_id: ses_dd3d5d6c6ffeaMbWkO5dgp2WQ1
services: [tools, agents]
branch: opencode/feature/distinguish-page-not-found
tickets: []
tags: [mcp, wiki, wi, errors, not-found, path-resolution]
related: [2026-10-15-replace-wiki-mcp-tool-with-wi.md]
---

# WI page-not-found is not a transport failure

## TL;DR

All 19 recorded `wiki_get_page` failures were genuine missing pages, not server
faults: `README.md` (10), `QUESTIONS.md` (5), one stale date and two archived
pages (6 total). WI never failed to connect. The single error string
`Error: page not found or path outside wiki directory: <name>` fused two
different conditions, so a wrong guess read like a broken server. Both WI
([manti-by/wi#2](https://github.com/manti-by/wi/pull/2)) and the Python
reference ([manti-by/odin#52](https://github.com/manti-by/odin/pull/52)) now
report `Error: page not found: <name>` separately from
`Error: path outside wiki directory: <name>`.

---

## Symptom

Agents reported WI MCP calls "sometimes failing", and `opencode.log` carried
`WARN mcp transport error ... Received a response for an unknown message ID`
for `server=WI`. That combination suggests a flaky server, so the first task was
to establish whether anything was actually flaky.

## Step 1 — Census the failures instead of trusting the impression

**Source:** `/home/demetra/.local/share/opencode/opencode.db`, table
`session_part`, parts of `type='tool'` whose name is `execute` and whose state
input mentions `tools.WI` (189 parts).

Failing calls, by page name passed to `wiki_get_page`:

- `README.md` — 10. A real file, but at `wiki/README.md`, outside the pages root.
- `QUESTIONS.md` — 5. Real file at `wiki/QUESTIONS.md`, same reason.
- `2026-11-12-session-state-flow-feedback-loops.md` — 4. Wrong month; the page is `2026-10-12-...`.
- `2026-02-23-plan-agent-output-triggers.md` — 2. Lives in `wiki/archive/`.
- `2026-06-02-delete-session-button.md` — 2. Also in `wiki/archive/`.

Every failure was a missing page. There were no traversal attempts, so the
second half of the fused message described a rejection that never happened.

## Step 2 — Rule out the transport

- `mcp connected server=WI tools=3` appears 844 times in `opencode.log` with
  zero connection failures, no restarts, no auth errors, no `ECONNRESET`.
- WI is stdio, so there is no HTTP 404 in play; the "404" is tool-level only.
- The Demetra MCP does fail on startup (`process exited with code 2`); WI never
  does, which is why the two should not be diagnosed together.

## Step 3 — The `unknown message ID` warnings are fallout, not a cause

Nine warnings, at two timestamps, each immediately after an aborted batch:

- 2026-11-26 10:10 — two batches failed on the stale page name, four orphaned responses.
- 2026-11-27 09:27 — one six-call batch failed on the archived page, five orphaned responses.

The mechanism: an agent issued several WI calls in one `execute` with
`Promise.all`, one `wiki_get_page` returned `isError: true`, the rejected
promise aborted the batch, and the sibling requests still in flight replied to
message IDs opencode no longer tracked. 4 of the 19 failing calls aborted their
batch this way; the other 15 were wrapped so only that one call was lost.

## Root cause

Two defects compounded.

1. **The reason was discarded before the tool could report it.**
   `resolve_page` returned `Option<PathBuf>`, and `tools.rs` mapped `None` to
   `ToolError::PageNotFound`, whose message was
   `Error: page not found or path outside wiki directory: {0}`. Absence and a
   security rejection therefore shared one string — indistinguishable to the
   agent and to anyone reading logs.
2. **WI only serves `wiki/pages/`, while the docs point elsewhere.**
   `wiki/INDEX.md`, `wiki/AGENTS.md` and page prose link to `/archive/...` and
   to root docs (`README.md`, `INDEX.md`, `QUESTIONS.md`, `TEMPLATE.md`). None
   of those are resolvable by `wiki_get_page`, so the documentation itself
   steered agents into not-found calls.

The "sometimes" was neither random nor server-side: it was the frequency with
which a missing name got typed.

## Resolution / Fix

**WI — `src/page.rs`.** `resolve_page` now returns
`Result<PathBuf, ResolveError>` with `ResolveError::{NotFound, OutsideRoot}`.
Containment is checked twice, and the order is the fix:

1. A lexical fold of `..`/`CurDir` rejects an escape even when the target does
   not exist, which is the only way `../secret.md` can still report as an
   escape rather than degrading into "not found".
2. The existing canonicalized check keeps the symlink guarantee.

**WI — `src/error.rs`.** Two variants instead of one:

```rust
#[error("Error: page not found: {0}")]
PageNotFound(String),

#[error("Error: path outside wiki directory: {0}")]
PageOutsideRoot(String),
```

**Odin — `mcp_server/tools/wiki.py`.** The Python reference gets the same split:
`resolve_page` raises `PageOutsideWikiError` on an escape and returns `None`
only for absence, so `wiki_get_page` reports the two messages separately.

Because that repo's `AGENTS.md` requires error strings to match the reference
byte-for-byte, the intentional divergence is documented in both `AGENTS.md`
files, with an open question (Q-003) in the WI wiki about updating the
reference.

## Test Results

- WI: `make ci` — `cargo fmt --check`, `clippy --all-targets -D warnings`, 81 tests passed. `make smoke` — stdio and HTTP sessions passed, including traversal rejection. New tests: missing page, escaping name, traversal through a non-existent target, absolute path, empty name.
- Odin: `uv run pytest mcp_server/tests -q` — 252 passed; `ruff check` and `ruff format --check` clean.
- GitHub Actions: `check` and `mcp` green on wi#2; Django and frontend checks green on odin#52.

## Known follow-up (not fixed this session)

- **The 19 failures still happen.** The message is now honest, but `README.md`
  and archive pages remain unresolvable. Making root docs and `wiki/archive/`
  reachable by bare name would remove every observed failure; that is a
  semantic change to the tool, deliberately deferred.
- **Demetra still counts a not-found as a generic failure.**
  `_extract_tool_usage` (`demetra/services/agents/opencode.py:218`) records an
  `isError` tool result as `failed`, so session history will not show "not
  found" as its own state until the Demetra side is changed too.

---

## Follow-ups

- Decide whether `wiki_get_page` should resolve root docs and archive pages, or whether `AGENTS.md` guidance is enough.
- Optionally classify not-found tool results separately in Demetra session usage.
- Apply the same error split wherever the wiki tool is vendored.

## References

- Related: [2026-10-15-replace-wiki-mcp-tool-with-wi](/pages/2026-10-15-replace-wiki-mcp-tool-with-wi.md)
- External: https://github.com/manti-by/wi/pull/2
- External: https://github.com/manti-by/odin/pull/52
