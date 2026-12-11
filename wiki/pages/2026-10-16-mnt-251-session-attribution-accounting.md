---
title: MNT-251 — Rebuild agent session attribution and token accounting for opencode v2
generated: {by: demetra, at: '2026-10-16T00:00:00Z'}
description: MNT-251 rebuilt agent session attribution and token accounting for opencode v2 with a version-aware CLI, a working compaction guard, an agent_sessions cursor plus exact-delta invocation rows resolved by task_id, and API/UI changes, shipping with 1022 backend and 107 frontend tests passing.
type: implementation
status: stable
session_id: ses_ebb87d8cfffePjoAvLThMh0EBJ
services: [agents, persistence, workflows, api, library, vcs, react, database, alembic, settings, sqlalchemy, opencode, main, sessions]
branch: opencode/feature/mnt-251-agent-session-attribution
tickets: [MNT-251, MNT-246, MNT-241, MNT-245, MNT-234, MNT-228, MNT-181, MNT-122, MNT-151, MNT-99, MNT-51, MNT-62, MNT-84, MNT-59]
tags: [opencode, cli-v2, tokens, sessions, accounting, compaction, session-history, migrations, agent-attribution, alembic, squash, postgres, database, sqlite, sqlalchemy, core, build, error-handling, session-resume, worktree, server-error, react, api, frontend, title, sidebar, websocket]
related: [2026-10-25-session-history-per-invocation-rows.md, 2026-10-27-mnt-260-openrouter-call-history.md, 2026-10-16-opencode-v2-session-token-accounting.md, 2026-07-07-add-context-compaction.md, 2026-07-16-session-history-tokens-null.md, 2026-08-19-build-agent-stale-session-deleted-worktree.md, 2026-07-23-session-tokens-audit-revalidation.md, 2026-09-30-mnt-228-intermediate-history-states.md, 2026-08-25-mnt-181-total-tokens-counter.md, 2026-07-23-session-history-modal.md, 2026-06-03-fix-squash-migrations.md, 2026-03-05-postgres-support.md, 2026-03-13-sqlalchemy-core-support.md]
---

# MNT-251 — Rebuild agent session attribution and token accounting for opencode v2

## TL;DR

Implemented the full MNT-251 build plan in one branch: Phase 1 makes the opencode CLI layer version-aware (`run` no longer passes `--dir`; `session export` on v2 / `export` on 1.x; export stays file-backed), fixes the compaction no-op (`run --command compact` on 1.x, deliberately unsupported on v2 where the flag is gone, with the fork-once build session documented as the only context bound and a test that asserts the measured context actually shrank), persists `info.agent` / serialized `info.model` / `info.cost` / `info.outcome`, adds a one-per-process startup smoke test, and surfaces readable errors from both default and NDJSON streams. Phase 2 adds an `agent_sessions` cursor table plus `session_history.task_id`/`agent_session_id`/`kind`/`cost`/`agent`, migrates and backfills legacy rows, records one exact-delta invocation row per `(session, step)`, forks the build session exactly once, resolves history by `task_id` after worktree deletion, and re-points the API totals at `kind='invocation'`. 1020 Python tests + 107 frontend tests pass; `ruff`/`ty`/`bandit` clean.

---

## Overview

The spike page [2026-10-16-opencode-v2-session-token-accounting](/pages/2026-10-16-opencode-v2-session-token-accounting.md) is the v2 ground truth this build follows; this page records the implementation. Two problems were fixed together because repairing the export path without the delta model just restores MNT-246's 6.4× over-report, and migrating to v2 without the delta model bakes it in.

- **Phase 1 (independently shippable):** v2 CLI compatibility + the compaction no-op that has never worked on either version.
- **Phase 2 (data model):** per-invocation sessions and exact token deltas, migrations, API/UI, tests.

Go/no-go decisions resolved explicitly (the ticket demanded "do not ship a third silent no-op"):

- **`--format json` for `run`: not adopted.** `run` keeps the default output format; the wrapper still defensively parses NDJSON `type=="error"` on stdout so a future switch cannot leak a raw blob.
- **Compaction on v2: deliberately removed, not silently no-op'd.** v2's `run` has no `--command` flag, so `opencode_compact_session` returns a non-zero exit with an explanatory message and `check_and_compact_context` skips it via `opencode_supports_compaction`, logging that the fork-once build session bounds context.
- **Fork cursor: never seeded from the parent** (settled by the spike measurement — a fork's `info.tokens` restarts).
- **Stale pointer: option (b).** History resolves through `agent_sessions`/`session_history` by `task_id`; `sessions.session_id` becomes display-only.

---

## Step 1 — opencode CLI is version-aware

**File:** `demetra/services/agents/opencode.py`

`--dir` was dropped from every `run` invocation — `run_command` already sets `cwd=target_path`, so the flag was redundant on 1.x and rejected by v2. Export is version-aware via a cached `opencode --version` major parse:

```python
def _export_command(major: int, session_id: str) -> list[str]:
    if major >= OPENCODE_V2_MAJOR:
        return [str(OPENCODE["path"]), "session", "export", session_id]
    return [str(OPENCODE["path"]), "export", session_id]
```

- `get_opencode_major_version` caches the parsed major per CLI path; when the version is unknown, `get_opencode_session_export` tries the v2 form then the v1 form so a failed probe cannot silently disable accounting.
- Export stays **file-backed** (`run_command_to_file`): `session export` through a pipe truncates at a 64 KB multiple and yields invalid JSON ([2026-07-16-session-history-tokens-null](/pages/2026-07-16-session-history-tokens-null.md)).
- `opencode_supports_compaction` returns `major is None or major < 2`.
- `opencode_compact_session` returns `(1, "", "compaction is not supported by this opencode version (no 'run --command')")` on v2 and `run --session <id> --command compact` on 1.x.

## Step 2 — Compaction actually shrinks the context, or is reported

**File:** `demetra/workflows/build.py::check_and_compact_context(context, context_tokens)`

The gauge is now passed in (the build invocation's `context_tokens` snapshot) rather than re-derived from the cumulative `length`, so the threshold compares against context size, not a running total. After compaction the session is re-exported and the measured context is compared to the pre-compaction gauge:

```python
if usage.context >= context_tokens:
    print_message(
        f"Compaction did not reduce context ({usage.context:,} tokens, was {context_tokens:,}); "
        "the fork-once build session remains the only context bound.",
        style="warning",
    )
```

Unsupported versions skip compaction with a warning naming the fork-once design as the bound — never a silent full-context turn. This closes the three-month gap where `2026-07-07-add-context-compaction` recorded compaction as "live" while its tests only asserted the subprocess was called.

## Step 3 — Attribution and a startup smoke test

- `_build_session_export` reads `info.agent`, serializes `info.model` (`{providerID, id, variant}` → `provider/model#variant`), and reads `info.cost` / `info.outcome`.
- `_message_role_and_tokens` handles both shapes (`msg["info"]["role"]` on 1.x, `msg["type"]` on 2.x), so `context_tokens` populates on v2 where the old `isinstance(msg_info, dict)` guard failed for every message.
- `format_agent_error` returns a readable message from stderr, or the `error.message` of an NDJSON `type=="error"` event on stdout, or a clear "exited with code N without output" — never a raw blob or "unknown error".
- `verify_opencode_cli` runs once per process at startup: logs `opencode --version`, asserts `run --help` accepts `--model/--agent/--session/--fork/--title`, and that the version-appropriate `export` subcommand exists. Wired into `main.py`.

## Step 4 — Data model: `agent_sessions` + invocation rows

**Files:** `migrations/versions/c8d9e0f1a2b3_create_agent_sessions_table.py`, `d9e0f1a2b3c4_alter_session_history_agent_columns.py`

`agent_sessions` is one row per `(task_id, session_id)` holding the cumulative cursor, attribution, `fork_of` lineage, `is_primary`, and a partial unique index `uq_agent_sessions_primary` on `task_id WHERE is_primary`. `session_history` gains `task_id`, `agent_session_id` (FK → `agent_sessions.id`, `ON DELETE CASCADE` — the FK target MNT-246 had wrong), `kind`, `cost`, `agent`; `session_id` is relaxed to nullable (research never had one).

Backfill preserves every legacy total:

- `kind` defaults to `'step'`, then is set to `'invocation'` where any token column is non-NULL, so populated `plan`/`build`/`completed`/`failed` rows stay in totals while empty markers stay `'step'`.
- `task_id` is backfilled from the `sessions` join on `session_id`.

`record_agent_invocation` computes `delta[f] = max(0, info.tokens[f] - cursor[f])`, advances the cursor, and upserts one `kind='invocation'` row per `(task_id, session_id, step)`. The delta is **accumulated** onto the existing row rather than replacing it: build iterations share one `(session, step)` row and the cursor has already advanced, so each invocation contributes only its own increment and the row ends up holding the step's whole spend (re-capturing the same invocation adds 0, so it is idempotent). `context_tokens` is a snapshot, so it is overwritten, not summed. The previous primary is demoted **before** the insert/update because the partial unique index rejects a second primary row (a real bug found by the tests). A `None` usage records attribution without advancing the cursor.

## Step 5 — One row per invocation across every workflow

- Build forks the plan session exactly once (`fork = is_first_build and context.session_id is not None`); later iterations resume the fork without `--fork`, and the fork's first delta equals its own `info.tokens`.
- Research/resolve/merge/rebase/review_fixes each create their own session resolved by unique title and record an invocation row (`review_fixes.py`, `services/vcs/merge.py`, `services/vcs/rebase.py`, `workflows/merge.py`, `workflows/rebase.py`).
- Review records one row per `(round, model)` via unique titles.
- Step rows use `record_session_step(task_id, step)` (no `session_id`), so `awaiting_input` produces exactly one row; `update_session_step` only advances `sessions.step`.
- `cleanup_workflow` calls `invalidate_agent_sessions(task_id)` after worktree removal (persistence stays out of `services/vcs/git.py`, per layering).

## Step 6 — API / UI resolve by `task_id`

- `GET /{task_id}/history` resolves through `get_session_history(task_id)` (ordered by `created_at, id`) and `_compute_total_tokens` sums only `kind='invocation'` rows, dropping the `row.length` fallback.
- `get_pending_session_task_ids` uses `NOT EXISTS (agent_sessions)` instead of `session_id == ""`, so plan-only/research-only tasks are no longer pending forever.
- `delete_session` deletes both `session_history` (all kinds) and `agent_sessions`, leaving no orphans.
- React `SessionHistory.tsx` / `SessionArtifacts.tsx` drive tokens/attribution from the explicit `kind` field instead of null-sniffing, and `hasHistory` is widened.

---

## Test Results

- `uv run pytest tests/` — **1022 passed**.
- `npx vitest run` — **107 passed** (10 files); `npx tsc --noEmit` clean.
- `uv run ruff check .` / `uv run ruff format --check .` / `uv run ty check` clean.
- `uv run bandit -c pyproject.toml -r demetra main.py` — 0 issues.
- Migrations verified on a scratch DB (`demetra_mnt251`, created then dropped): full `alembic upgrade head` clean, `downgrade -1`/re-upgrade works, and the legacy backfill proven (a token row → `kind='invocation'` with `task_id` backfilled; an empty row → `kind='step'`).

Named tests requested by the ticket:

- `TestAgentSessions` — cursor advance, one row per resumed session, fork lineage without cursor seeding, single primary per task, failed export does not advance the cursor.
- `TestSessionHistoryKind` — step and invocation rows coexist in order.
- `TestRecordAgentInvocation` — first delta = cumulative, second accumulates its delta onto the one row, never negative, failed export keeps cursor, fork restarts, monotonic across a compaction bump.
- `TestAgentAttribution` — agent + serialized model persisted, missing attribution preserves prior values, review rounds/models get distinct rows.
- `TestCompactionReducesContext` — shrink logs at info; unchanged/grown warns; unavailable context does not warn.
- `TestOpencodeSupportsCompaction`, `TestCaptureAgentSession`, `TestContextCompaction` updated for the version-aware paths.

---

## Review fixes (PR #143)

CodeRabbit flagged four issues on PR #143; all four are fixed on the branch:

- `capture_agent_session` now wraps the whole resolve → export → record sequence in its `try` and catches `(SQLAlchemyError, OSError, ValueError, KeyError)`, so a malformed `session list` payload (`JSONDecodeError`, a `ValueError`), a missing `updated` key, or a CLI `OSError` can no longer abort plan/build/validate/review/resolve/research/merge/rebase/review-fixes.
- The invocation upsert **accumulates** the delta onto the shared `(session, step)` row instead of replacing it (see Step 4), so multi-iteration builds no longer under-report earlier iterations' tokens and cost.
- `verify_opencode_cli` moved inside the `try` in `main.py` so `OpenCodeCLIError` is caught by the `DemetraError` handler and `cleanup_workflow` still removes the worktree and resets the ticket.
- The migration downgrade deletes `session_id IS NULL` step rows before restoring `NOT NULL`, so rollback no longer fails partway through.

## Source — [2026-06-03-fix-squash-migrations](/archive/2026-06-03-fix-squash-migrations.md)

MNT-99 (2026-06-03): the drifted Alembic chain was squashed into a single consolidated baseline so `alembic upgrade` stopped erroring; the existing local database was migrated onto it, DB connection init moved to env-driven settings, and `projects.repository_url` became required. The durable choices behind it: PostgreSQL via `psycopg` (not SQLite) and **SQLAlchemy Core** `Table`/`Column` metadata rather than the declarative ORM — originally adopted in [2026-03-05-postgres-support](/archive/2026-03-05-postgres-support.md) and [2026-03-13-sqlalchemy-core-support](/archive/2026-03-13-sqlalchemy-core-support.md) (both archived). New revisions still follow the `add_`/`alter_`/`drop_` naming rule in `AGENTS.md`, and the tests run against `test_demetra`.

> **Consistency note (2026-11-03, Consistency Agent):** two claims in this plan
> were superseded after the build shipped. (1) Step 4 (line 91) and the
> "accumulates onto the shared row" review fix describe the original upsert
> design; since [2026-10-25-session-history-per-invocation-rows](/pages/2026-10-25-session-history-per-invocation-rows.md),
> `record_agent_invocation` inserts a **distinct** `kind='invocation'` row per
> invocation and `agent_sessions` holds only the cumulative cursor, so resumed
> build iterations no longer collapse into the first row (see the docstring at
> `demetra/services/persistence/database.py:942`). (2)
> `_compute_total_tokens` now sums both `kind='invocation'` and `kind='llm_call'`
> rows (`demetra/api/sessions.py:116`), not invocation rows alone — added by
> [2026-10-27-mnt-260-openrouter-call-history](/pages/2026-10-27-mnt-260-openrouter-call-history.md). The `row.length` fallback is
> still gone.

## Source — [2026-07-07-add-context-compaction](/archive/2026-07-07-add-context-compaction.md)

Context compaction originated 2026-07-07 (MNT-122): `session_history` records context length after each step and `CONTEXT_COMPACTION_THRESHOLD` (default 100_000 tokens) triggers compaction via `check_and_compact_context`. It silently no-op'd for three months (`/compact` was passed as the message positional) — this page's `run --command compact` fix on 1.x and the deliberate v2 removal are the correction, and the re-export-and-warn guard exists so a failed compaction can never pass unnoticed again. Originally decided in [2026-07-07-add-context-compaction](/archive/2026-07-07-add-context-compaction.md) on 2026-07-07.

## Source — [Build agent UnknownError — stale opencode session bound to deleted worktree](/archive/2026-08-19-build-agent-stale-session-deleted-worktree.md)

Incident (MNT-151): a `sessions.session_id` bound to a worktree deleted by cleanup makes every retry pass `--session <stale-id>`, and opencode returns a generic `UnknownError` 500 when the session directory is gone — indistinguishable from a spending-limit failure (spending limit ruled out by direct CLI repro; faithful repro: create session in dir A, delete A, continue from dir B). The systemic fix shipped here: `invalidate_agent_sessions(task_id)` after worktree removal plus history resolved by `task_id`, so the display-only pointer can no longer strand a task. Originally recorded in [Build agent UnknownError — stale opencode session bound to deleted worktree](/archive/2026-08-19-build-agent-stale-session-deleted-worktree.md) on 2026-08-19.

## Source — [MNT-181: Total tokens counter](/archive/2026-08-25-mnt-181-total-tokens-counter.md)

Origin of the session-history totals contract (PR #101): `GET /api/v1/sessions/{task_id}/history` returns `{total, history}`, where the total sums input/output/reasoning/cache-read/cache-write with `None`→0 and excludes `context_tokens` (a per-step snapshot, not additive). The summation rule recorded here has since been re-pointed twice — first to `kind='invocation'` rows alone (this page's phase 2), then widened to invocation + `llm_call` rows with cost by MNT-260 — and the legacy `row.length` fallback is gone. Originally decided in [MNT-181: Total tokens counter](/archive/2026-08-25-mnt-181-total-tokens-counter.md) on 2026-08-25.

## Follow-ups

- **Aggregate inflation 1.00–1.05x** is a post-deploy measurement on real data, not something the test suite can assert; the delta model makes it exact at session granularity by construction.
- The opencode version stays **unpinned** (`Dockerfile:14` floats on `opencode.ai/v2/install`), recorded as an accepted risk in MNT-251 §12. The startup smoke test converts the next silent CLI break into a loud deploy-time failure.
- Re-run the compaction monotonicity probe once compaction genuinely rewrites a session (the spike probe compacted nothing); v2 has no CLI path yet — `opencode api` remains the candidate.

## References

- Related: [2026-10-16-opencode-v2-session-token-accounting](/pages/2026-10-16-opencode-v2-session-token-accounting.md) — the v2 ground truth and Phase 0 measurements this build follows
- Related: [2026-07-07-add-context-compaction](/archive/2026-07-07-add-context-compaction.md) — compaction was recorded as "live" while it was a no-op; corrected here
- Related: [2026-07-16-session-history-tokens-null](/pages/2026-07-16-session-history-tokens-null.md) — the file-backed export this build keeps
- Related: [2026-08-19-build-agent-stale-session-deleted-worktree](/archive/2026-08-19-build-agent-stale-session-deleted-worktree.md) — the stale-pointer incident this build closes
- Related: [2026-07-23-session-tokens-audit-revalidation](/pages/2026-07-23-session-tokens-audit-revalidation.md) — cumulative-vs-delta and cache-inclusive totals
- Related: [2026-09-30-mnt-228-intermediate-history-states](/pages/2026-09-30-mnt-228-intermediate-history-states.md) — the two-writer step-row rule this build supersedes
- Related: [2026-08-25-mnt-181-total-tokens-counter](/archive/2026-08-25-mnt-181-total-tokens-counter.md) — the total this build re-points at `kind='invocation'`
- Related: [2026-07-23-session-history-modal](/pages/2026-07-23-session-history-modal.md) — the history endpoint this build re-keys by `task_id`
- External: https://linear.app/mnt/issue/MNT-251

> **Consistency note (2026-11-11, Consistency Agent):** Three corrections. (1) “The opencode version stays unpinned (`Dockerfile:14` floats on `opencode.ai/v2/install`)” is obsolete — the image pins `OPENCODE_VERSION=2.2.5` (`Dockerfile:1`, install `:16-17`) and asserts `opencode --version` at build time (`:43`). (2) “`_compute_total_tokens` sums only `kind='invocation'` rows” was widened by MNT-260 to `invocation` + `llm_call` (`demetra/api/sessions.py:118`). (3) The test counts differ between the TL;DR (1020) and the Test Results (1022) — both are historical. `record_agent_invocation` now lives at `demetra/services/persistence/database.py:1125` and `_export_command` at `demetra/services/agents/opencode.py:979` (`OPENCODE_V2_MAJOR` at `:42`).
