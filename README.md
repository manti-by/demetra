# Demetra

![CodeRabbit Pull Request Reviews](https://img.shields.io/coderabbit/prs/github/manti-by/demetra?utm_source=oss&utm_medium=github&utm_campaign=manti-by%2Fdemetra&labelColor=171717&color=FF570A&link=https%3A%2F%2Fcoderabbit.ai&label=CodeRabbit+Reviews)
[![Code style: ruff](https://img.shields.io/badge/ruff-enabled-informational?logo=ruff)](https://astral.sh/ruff)

Demetra - it's a bureaucracy for agents, context and artifacts management runtime over harness. 

An autonomous software factory to coordinate multiple AI agents around ADLC - from a Linear issue or interactive web chat to a reviewed, CI-checked pull request. Integrates Linear, GitHub, OpenCode, OpenRouter, CodeRabbit, WI, and optional Ruff/pytest CI loops.

[![Demetra](/media/web.jpg)](/media/web.png)

## Features

- **Unified Task & Chat Orchestration**: Run autonomous workflows from Linear (`TODO` poller + `--linear-sync` local mirror) or web chats (Markdown templates, per-question inline answers compiled on rerun, and a read-only `Research` loop that persists reports and creates related Linear tickets).
- **Multi-Agent Pipeline & Typed Recovery**: OpenCode (`--standalone`) drives `plan`, `resolve`, `build`, post-build plan-coverage `validate`, `merge`, and `rebase` steps; Cursor, CodeRabbit, and multi-model OpenCode agents run code review in parallel; transient network, rate-limit, and in-flight budget failures retry with backoff and classify into redacted typed `AgentFailureError` comments (`Awaiting Input`).
- **GitHub PR Automation & CI Loops**: The `watcher` daemon's GitHub notification source and the webhooks process `@demetra-ai merge` and `@demetra-ai rebase` (each followed by an automated `run_ci_loop` repair cycle), `@demetra-ai fix review findings`, and Redis-batched CodeRabbit review comments (`comments` workflow + thread resolution), posting immediate `"eyes"` reactions on command pickup.
- **Session History, Token Accounting & Pricing**: Exact per-invocation token deltas, nested MCP tool-usage stats, persisted failure reasons, and USD cost tracking across vendor-priced OpenCode runs and external providers (`OpenRouter`, `MiniMax`, and `DeepSeek` rate-card snapshots).
- **Git Worktree Management**: Isolated per-task worktrees reused across reruns by default (or recreated fresh via `WORKTREE_CLEANUP=true`) and automatically force-removed when a session is deleted.
- **MCP Tooling, OKF Wiki & Tracing**: Built-in Demetra MCP server (`database`, `docstrings`, `logs`), external `wi` MCP server over the Open Knowledge Format `wiki/` bundle, static Bearer-authenticated Linear MCP, and opt-in platform-wide LangSmith tracing (`SessionEnvironment.tracing_env`).

## Workflow

[![Dark Factory](/media/dark-factory.jpg)](/media/dark-factory.png)

## Quick Start

```bash
# Install dependencies
uv sync --all-extras --dev

# Run migrations, frontend and backend apps
uv run alembic upgrade head
uv run fastapi dev demetra/app.py --host 0.0.0.0 --port 8081
cd react && bun run dev --host

# Add shared env and project via frontend app
# And run the project (auto mode enabled by default)
uv run main.py --project-name <project_name>
```

See [AGENTS.md](AGENTS.md), [HOWTO.md](wiki/HOWTO.md), [Wiki Readme](wiki/README.md), and the [Wiki Index](wiki/INDEX.md) for architecture, conventions, and session history.
