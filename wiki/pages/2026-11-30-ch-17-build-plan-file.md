---
title: 'CH-17: Build plan file'
generated: {by: demetra, at: '2026-11-30T00:00:00Z'}
description: The session implemented a file-based artifact contract for research and plan agents, replacing stdout extraction with deterministic Markdown files written to `/tmp/demetra/` and consumed by workflows, including cleanup handling while removing the legacy OpenRouter pipeline.
type: implementation
status: stable
session_id: ses_dd2909045ffeuj0zmM5g2vt14l
services: [.env.docker, plan-agent, research-agent, AGENTS, Dockerfile, README, deployer, api, library, listener.py, prompts, agents/opencode, chat/__init__, chat/tasks, comments, daemons/listener, llm/__init__, llm/openrouter, persistence/database, persistence/queue, runtime/plan_file, vcs/__init__, vcs/github, settings, workflows, d5e6f7a8b9c0_add_messages_answer_link, pyproject, App, App.mobile.test, ChatPanel.test, ChatPanel, CommandPalette, EnvSettings, EnvSettingsModal.test, EnvSettingsModal, Header, LogConsole, SessionArtifacts.test, SessionArtifacts, SessionHistory.test, SessionHistory, SessionList.test, SessionList, SessionSidebar, SessionStateFlow.test, SessionStateFlow, SharedEnvSettings, UserSettings, ChatPage.test, StyleGuide, sessions.test, sessions, test_chat_tasks, test_chats, test_comments_workflow, test_database, test_github, test_listener, test_merge_workflow, test_opencode, test_openrouter, test_plan_file, test_queue, test_rebase_workflow, test_review_fixes_workflow, test_settings, test_workflows, uv, .sessions, INDEX, QUESTIONS, 2026-08-09-apply-code-review-findings, 2026-08-10-docker-compose-deploy, 2026-08-17-docker-setup-review, 2026-08-18-compose-anchors-refactor, 2026-08-24-gh-config-dir-permission-entrypoint, 2026-08-25-mnt-187-wiki-pages-not-generated, 2026-09-02-review-findings-cleanup, 2026-09-08-docstring-mcp-search, 2026-09-14-listener-readline-limit-crash, 2026-09-14-research-plan-artifact, 2026-09-28-compose-langsmith-host-env, 2026-10-06-unify-subprocess-env-on-session-environment, 2026-10-12-session-state-animation, 2026-10-25-mcp-db-tools-env-sql, 2026-10-25-session-history-cost-and-failure-reasons, 2026-10-27-mnt-260-openrouter-call-history, 2026-11-03-mnt-276-econnreset-retry-for-agents, 2026-11-04-chat-session-list-and-rerun, 2026-11-06-ch-5-delete-chat-button, 2026-11-06-mnt-277-do-not-remove-git-worktree-for-chat-sessions, 2026-11-06-mnt-298-research-econnreset-root-cause, 2026-11-10-mnt-308-lint-error-extraction, 2026-11-11-mnt-312-unified-task-model, 2026-11-12-scale-workers-without-recreate, 2026-11-14-mnt-315-auto-deploy-on-master-commits, 2026-11-15-mnt-314-linear-mcp-static-api-key, 2026-11-15-session-history-blocks-and-ui-deploy, 2026-11-17-langsmith-403-multipart-ingest, 2026-11-18-ch-14-langsmitherror, 2026-11-19-ch-15-worktree-management, 2026-11-23-ch-13-wiki-okf-validation, 2026-11-24-mnt-318-classify-agent-failures-into-typed-demetra-errors, 2026-11-24-mnt-320-build-forks-an-empty-session-id-fork-requires-continue-or-session, 2026-11-24-mnt-321-external-providers-prices, 2026-11-25-deploy-deadlock-container-cleanup, 2026-11-25-mnt-323-worker-generation-swap, 2026-11-26-mnt-324-comments-listener, 2026-11-27-fix-followup-workflow-wiki-writes, 2026-11-27-mnt-325-questions-ui-and-context, 2026-11-27-mnt-326-drop-worktree-and-session-delete, 2026-11-27-mnt-327-github-comments-reply, 2026-11-30-ch-17-build-plan-file, 2026-11-30-mnt-256-mobile-template-update, 2026-11-30-wi-page-not-found-state]
branch: ch-17-build-plan-file
tickets: [CH-17]
tags: [wiki, feature, backend]
related: [2026-08-18-migrate-llm-groq-to-openrouter.md, 2026-08-28-mnt-177-workflow-blocked-openrouter-403.md]
---

# CH-17: Build plan file

## TL;DR

This session implemented a file-based artifact contract for research and plan agent deliverables, replacing the previous stdout-based extraction flow. The agents now write their outputs to deterministic Markdown files under `/tmp/demetra/`, which are then consumed by workflows for posting comments and persisting to the database. The implementation includes cleanup handling and removes the legacy OpenRouter extraction pipeline.

## Overview

The changes:
1. Added a new `PLAN_FILE_PATH` setting defaulting to `/tmp/demetra/`
2. Created `demetra/services/runtime/plan_file.py` for path generation and file handling
3. Updated agent prompts to write deliverables to files instead of stdout
4. Modified workflows to read from files instead of extracting from stdout
5. Added cleanup logic for plan files
6. Removed the now-unused OpenRouter extraction pipeline

## Step 1 — Plan file path handling

**File:** demetra/settings.py
Added `PLAN_FILE_PATH` setting resolved via `env_get_path()`:

```python
PLAN_FILE_PATH = env_get_path("PLAN_FILE_PATH", default="/tmp/demetra/")
```

**File:** Dockerfile
Ensured `/tmp/demetra` exists with correct permissions:

```dockerfile
RUN mkdir -p /srv/demetra/src/ /var/log/demetra/ /tmp/demetra \
    && chown -R demetra:demetra /srv/demetra/src/ /var/log/demetra/ /tmp/demetra/
```

## Step 2 — Plan file service

**File:** demetra/services/runtime/plan_file.py
Added new module with:
- Deterministic path generation from ticket/branch names
- File read/write operations
- Cleanup handling

## Step 3 — Agent prompt updates

**File:** .opencode/agents/plan-agent.md
Updated to require writing to file:

```markdown
## Required Deliverable
Write the complete `## Implementation Plan` section [...] to the exact absolute file path given in your task prompt.
```

**File:** .opencode/agents/research-agent.md
Similar update for research reports:

```markdown
## Required Deliverable
Write the complete `## Research Report` section to the exact absolute file path given in your task prompt.
```

## Step 4 — Workflow changes

**File:** demetra/workflows/plan.py
Updated to:
1. Generate plan file path
2. Pass path to agent
3. Read from file instead of extracting from stdout
4. Handle cleanup

**File:** demetra/workflows/research.py
Similar updates for research workflow.

## Step 5 — Cleanup handling

**File:** demetra/workflows/cleanup.py
Added logic to remove plan files when worktree is dropped:

```python
def remove_plan_file(context: Context) -> None:
    if context.task and context.task.kind == "linear":
        plan_file = get_plan_file_path(context.task.identifier)
        if plan_file.exists():
            plan_file.unlink()
```

## Step 6 — Removal of extraction pipeline

Removed:
- OpenRouter summarization code
- Extraction-related prompt templates
- Legacy comment handling workflows
- Related test files

## Test Results

All 1838 tests passed successfully, including new tests for:
- Plan file path generation
- File read/write operations
- Workflow integration with file-based artifacts
- Cleanup handling

## Follow-ups

- None

## References
- External: <linear ticket URL>
- Related: [2026-08-18-migrate-llm-groq-to-openrouter](/pages/2026-08-18-migrate-llm-groq-to-openrouter.md)
- Related: [2026-08-28-mnt-177-workflow-blocked-openrouter-403](/pages/2026-08-28-mnt-177-workflow-blocked-openrouter-403.md)
