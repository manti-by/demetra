---
title: 'MNT-344: Worker timeout'
generated: {by: demetra, at: '2026-12-28T00:00:00Z'}
description: Fixed a root cause where the watcher was killing workflows after a hardcoded 1-hour timeout (3600s) while the RQ queue allowed 4 hours (SUBPROCESS_TIMEOUT), leaving sessions stranded without proper state updates, by aligning timeouts, adding proper timeout handling that parks sessions in a timed_out state, ensuring RQ's timeout is always longer, and making timed-out sessions recoverable through existing flows.
type: implementation
status: stable
session_id: ses_d430e5f67ffei0EYq8bBekKZCK
services: [.env.docker, build-agent, build-solo-agent, merge-agent, rebase-agent, research-agent, resolve-agent, review-agent, tests-agent, validate-agent, AGENTS, Makefile, api, library, prompts, agents/coderabbit, agents/opencode, chat/notifications, comments, daemons/swarm, daemons/watcher, linear/__init__, linear/labels, linear/tasks, llm/openrouter, llm/parser, llm/prompt, persistence/database, persistence/queue, quality/errors, quality/lint, runtime/filesystem, runtime/project, runtime/utils, vcs/git, vcs/github, vcs/merge, vcs/rebase, wiki/render, settings, strings, templates, workflows, docker-compose, docker-stack, main, ChatPanel.test, ChatPanel, conftest, test_api_coverage, test_chats, test_coderabbit, test_comments_workflow, test_database, test_deploy_lock, test_deployer, test_entrypoints, test_failure, test_filesystem, test_linear, test_merge_service, test_merge_workflow, test_more_coverage, test_opencode, test_openrouter, test_project, test_queue, test_rebase_service, test_rebase_workflow, test_review_fixes_workflow, test_services, test_status_listener, test_swarm, test_test_plan, test_validate_workflow, test_watcher_timeout, test_wiki, test_workflow_statuses, test_workflows, INDEX, BRIEF, GEMINI-4-CARBON, GPT-6.3-ASTRA, MUSE-SPARK-1.3, OPUS-5.5, REPORT, 2026-10-08-llm-authored-wiki-pages, 2026-11-10-ch-10-pr-description-for-chat-sessions, 2026-11-12-ch-11-failed-status-for-awaiting-input-tickets, 2026-11-12-ch-12-session-list-order, 2026-11-19-ch-15-worktree-management, 2026-11-30-ch-17-build-plan-file, 2026-12-05-ch-19-coderabbit-review-agent, 2026-12-11-ch-23-artifact-labels, 2026-12-17-ch-24-cargo-toml-version-bump]
branch: mnt-344-worker-timeout
tickets: [MNT-344]
tags: [wiki, bug, infrastructure]
related: []
---

# MNT-344: Worker timeout

## TL;DR

Fixed a root cause where the watcher was killing workflows after a hardcoded 1-hour timeout (3600s) while the RQ queue allowed 4 hours (SUBPROCESS_TIMEOUT). The session would appear "dead" with no failure state because the watcher's TimeoutError handler only logged and killed the process without updating the session or Linear ticket. The fix:

1. Makes the watcher use SUBPROCESS_TIMEOUT (14400s) instead of the hardcoded 3600s
2. Adds proper timeout handling that parks the session in a new `timed_out` state
3. Ensures RQ's timeout is always longer than the watcher's to prevent races
4. Makes timed-out sessions recoverable through existing rerun/resume flows

## Overview

The session was failing because of a mismatch between two timeout mechanisms:

1. The RQ queue's `default_timeout` was correctly set to `SUBPROCESS_TIMEOUT` (14400s)
2. The watcher had a hardcoded `TIMEOUT = 60 * 60` that killed workflows at exactly 1 hour

When the watcher hit its timeout, it would:
- Log "Workflow timed out"
- Kill the process with SIGKILL
- Return False (causing RQ to log "Job OK")
- But not update the session state or Linear ticket

This left sessions stranded at `step='build'` with no way to recover them.

## Step 1 — Align timeouts

**File:** demetra/services/daemons/watcher.py:42-43
```python
-TIMEOUT = 60 * 60          # line 43
+TIMEOUT = SUBPROCESS_TIMEOUT
```

The watcher now uses the same timeout as the RQ queue (14400s by default).

## Step 2 — Add timeout parking

**File:** demetra/services/daemons/watcher.py
```python
+TIMED_OUT_STEP = "timed_out"
+
+async def handle_timed_out_workflow(...):
+    # Posts Linear comment, moves ticket to Awaiting Input
+    # Updates session step to "timed_out"
+    # Never marks attempts_exhausted
```

New handler ensures timed-out sessions are properly parked and can be recovered.

## Step 3 — Update queue timeout

**File:** demetra/services/persistence/queue.py:17
```python
-queue = Queue(connection=connection, default_timeout=SUBPROCESS_TIMEOUT)
+queue = Queue(connection=connection, default_timeout=SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD)
```

Ensures RQ's timeout is always longer than the watcher's to prevent races.

## Step 4 — Make recoverable

**File:** demetra/api/chats.py:43
```python
+RESUMABLE_MESSAGE_STEPS = ("awaiting_input", "timed_out")
```

Timed-out chat sessions can now be resumed by posting a message.

## Test Results

- All 1875 tests pass (including new timeout handling tests)
- Manual verification shows proper timeout derivation:
  - Watcher: 14400s (SUBPROCESS_TIMEOUT)
  - RQ queue: 14460s (SUBPROCESS_TIMEOUT + 60s grace)
  - Worker grace: 14520s (SUBPROCESS_TIMEOUT + 120s)

## Follow-ups
- None

## References
- External: https://linear.app/mnt/issue/MNT-344/worker-timeout
- Related: None
