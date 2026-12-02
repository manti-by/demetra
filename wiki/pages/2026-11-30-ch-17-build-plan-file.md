---
title: 'CH-17: Build plan file'
generated: {by: demetra, at: '2026-12-02T00:00:00Z'}
description: The session implemented a file-based artifact contract for research and plan agent deliverables, replacing the OpenRouter summarization pipeline with deterministic file paths, proper cleanup, and isolation between concurrent runs.
type: implementation
status: stable
session_id: ses_dd2909045ffeuj0zmM5g2vt14l
services: [plan-agent, research-agent, Dockerfile, library, prompts, agents/opencode, llm/__init__, llm/openrouter, runtime/plan_file, settings, workflows, test_models, test_opencode, test_openrouter, test_plan_file, test_workflows, 2026-11-30-ch-17-build-plan-file]
branch: ch-17-build-plan-file
tickets: [CH-17]
tags: [wiki, feature, backend]
related: [2026-08-18-migrate-llm-groq-to-openrouter.md, 2026-08-28-mnt-177-workflow-blocked-openrouter-403.md]
---

# CH-17: Build plan file

## TL;DR

This session implemented a file-based artifact contract for research and plan agent deliverables, replacing the previous stdout + OpenRouter summarization flow. The key changes include adding a `PLAN_FILE_PATH` setting, creating a `plan_file` runtime service, updating agent prompts to write deliverables to files, and modifying workflows to read from these files. The implementation ensures deterministic file paths, proper cleanup, and isolation between concurrent runs.

## Overview

The goal was to replace the OpenRouter-based summarization pipeline with a simpler file-based artifact contract. Research and plan agents now write their deliverables to markdown files under `/tmp/demetra/`, with paths derived from ticket/branch slugs. Workflows read these files directly for Linear comments and database persistence.

## Step 1 — Add PLAN_FILE_PATH setting

**File:** `demetra/settings.py`

Added a new `PLAN_FILE_PATH` setting defaulting to `/tmp/demetra/`:

```python
PLAN_FILE_PATH = env_get_path("PLAN_FILE_PATH", default="/tmp/demetra/")
```

## Step 2 — Create plan_file runtime service

**File:** `demetra/services/runtime/plan_file.py`

Added a new module with functions for generating deterministic file paths and writing plan files:

```python
def plan_file_path(project: Project, task: LinearTask, kind: Literal["plan", "research"], run_id: str) -> Path:
    """Generate deterministic path for plan/research artifact."""
    slug = slugify(task.identifier or task.title)
    return Path(settings.PLAN_FILE_PATH) / f"{slug}-{task.id}-{run_id}-{kind}.md"
```

## Step 3 — Update agent prompts

**File:** `.opencode/agents/plan-agent.md`  
**File:** `.opencode/agents/research-agent.md`

Modified prompts to include file writing instructions:

```markdown
## Required Deliverable
Write the complete `## Implementation Plan` section to the exact absolute file path given in your task prompt.
```

## Step 4 — Modify workflows

**File:** `demetra/workflows/plan.py`  
**File:** `demetra/workflows/research.py`

Updated workflows to pass file paths to agents and read from the files:

```python
plan_file = plan_file_path(context.project, context.task, "plan", context.run_id)
await opencode_plan_agent(..., plan_file=plan_file)
```

## Step 5 — Add cleanup logic

**File:** `demetra/workflows/cleanup.py`

Added cleanup to remove plan files after workflow completion:

```python
def remove_plan_files(context: Context) -> None:
    for kind in ["plan", "research"]:
        path = plan_file_path(context.project, context.task, kind, context.run_id)
        if path.exists():
            path.unlink()
```

## Test Results

All tests passed:

- `uv run pytest tests/` → 1939 passed  
- Linting and type checking clean  
- Pre-commit hooks passed  

## Follow-ups

- None

## References

- External: <linear ticket URL>
- Related: [2026-08-18-migrate-llm-groq-to-openrouter](/pages/2026-08-18-migrate-llm-groq-to-openrouter.md)
- Related: [2026-08-28-mnt-177-workflow-blocked-openrouter-403](/pages/2026-08-28-mnt-177-workflow-blocked-openrouter-403.md)
