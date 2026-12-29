# AGENTS.md

## Project Overview

Demetra is an autonomous coding platform that coordinates multiple AI coding agents to automate software development tasks. It acts as a supervisor that integrates with Linear (issue tracking), OpenCode (feature planning and building), and Cursor (code review) to create a seamless development workflow.

## Project Structure

- `main.py`: CLI entry point and supervisor orchestration
- `demetra/settings.py`: Core configuration and environment variables
- `demetra/library/`: Pure data layer (dataclasses, TypedDicts, exceptions, tables, constants, env validation in `env.py`, `header.py` banner helpers)
- `demetra/services/`: External system and cross-cutting integrations (`agents/`, `auth/`, `chat/`, `daemons/`, `linear/`, `llm/`, `persistence/`, `quality/`, `runtime/`, `vcs/`, `wiki/`, plus `comments.py` for resolving batched CodeRabbit review threads, `pricing.py` for external LLM price lookup and per-invocation cost snapshots, and `utils.py` shared helpers: waitlist-join audit, auth rate limiter). Agent failures are classified in `demetra/services/agents/opencode.py` into typed `AgentFailureError` subclasses declared in `demetra/library/exceptions.py` with signatures in `demetra/library/constants.py`, rendered through per-class `demetra/templates/agent_*_failed.md` and handled in `demetra/workflows/failure.py`
- `demetra/queries/`: GraphQL queries
- `demetra/workflows/`: Workflow orchestration steps (`plan`, `research`, `resolve`, `build`, `validate`, `review`, `lint` (also hosts `run_ci_loop`, called by `merge`/`rebase` to auto-fix and retry lint/test failures up to `MAX_ATTEMPTS["ci"]`), `cleanup`, `merge`/`rebase`, `review_fixes`, `comments`, `setup`, `failure`, `postprocess`, `notifications`, etc.)
- `demetra/api/`: FastAPI REST endpoints (`auth`, `chats`, `chat_templates`, `deploy`, `github`, `projects`, `sessions`, `users`, `watcher`, `webhooks` plus `responses.py` shared helpers: `waitlisted_response`, `delete_cookie_header`, `client_host`)
- `demetra/tools/`: MCP tool definitions (`database`, `docstrings`, `logs` plus shared `config`/`corpus`/`models`/`search`/`registry`/`utils` helpers)
- `demetra/prompts/`: LLM prompt templates (`research_agent`, `validate_agent`, `resolve_questions`, `merge_agent`, `rebase_agent`, `analyze_ticket`, etc.)
- `demetra/templates/`: Linear failure-comment message templates (per-class `agent_*_failed.md` — network, quota, budget-retry, rate-limit, permission, context-overflow, provider, compaction — plus `build_failed`, `pr_creation_failed`, `review_failed`, `wiki_failed`) plus `chat/` — Markdown chat templates (`feature_template.md`, `research_template.md`) served by `demetra/api/chat_templates.py`
- `demetra/app.py`: FastAPI application
- `demetra/mcp_server.py`: MCP server
- `demetra/watcher.py` / `demetra/worker.py`: Thin entrypoints (daemon logic lives in `demetra/services/daemons/`). `watcher.py` is the single universal watcher: it builds the source registry (`demetra/services/daemons/registry.py`, `DaemonSource` name/interval/poll per source) and runs one loop over it, scheduling the Linear TODO source (`poll_todo_issues`, which also revalidates a ticket re-picked from Awaiting Input to `plan` or `build`), the Linear Done status listener (`poll_done_issues`, marks the session `merged`), the GitHub notification listener (`poll_notifications`), the merged-pull-request listener (`poll_merged_pull_requests`, marks the session `merged`) and the deploy source (`enqueue_deploy_cycle`) at their own intervals; every poll only reads its source and enqueues work, so no workflow, subprocess or deploy cycle runs inside the loop. `worker.py` is a self-contained RQ worker consuming `--queues` (default `default`; the privileged deploy worker of the `demetra-deployer` Swarm stack consumes `deploy`) — it subclasses RQ's `Worker` as `ProcessGroupWorker`, which captures the work horse's descendants before `kill_horse` and stops their process groups afterwards, so a cold shutdown (`SIGKILL` to the horse's group) cannot leave agents or the detached shell commands they started running — a descendant reparented before the capture, and a process group an agent starts after the capture, are not in the captured set; in-process cleanup lives in `terminate_process_tree` (`demetra/services/runtime/subprocess.py`), which asks the child to stop first (so OpenCode's exit-time group cleanup can run), stops it so it cannot fork, then kills every captured group (the root's own group included) and polls them until they are gone — a descendant that was reparented before the capture and left the root's group is not found, and the confirmation gives up when its timeout expires, so the cleanup bounds rather than guarantees the stop; the worker process also registers itself as a Linux child subreaper (`_enable_child_subreaper`, `demetra/services/runtime/subprocess.py:707`) with a reaper task that tracks and reaps orphaned descendants after successful runs (commit `33652e2`), so orphans reparented to the worker are collected instead of accumulating as zombies under PID 1; the workflow queue's `default_timeout` is `SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD` (`demetra/services/persistence/queue.py:17`, the stop-grace budget defaulting to 60 s and read from `WORKER_STOP_GRACE_SECONDS`), so raising `SUBPROCESS_TIMEOUT` past the old hardcoded 3600s no longer kills workflow jobs mid-run; the watcher bounds a run at `SUBPROCESS_TIMEOUT` (`demetra/services/daemons/watcher.py`), stops a timed-out run with `terminate_process_tree` and parks it in a new `timed_out` session step with a comment in the existing Awaiting Input column, while a deploy cycle carries its own `deploy_job_timeout`. The deploy cycle (`run_deploy_cycle` in `demetra/services/daemons/deployer.py`) rolls the stack through `deploy_stack` in `demetra/services/daemons/swarm.py`, which renders `docker-stack.yaml` through `docker stack config` and pipes it into `docker stack deploy`; `demetra/deploy_lock.py` wraps the `make deploy`, `make deploy-major` and `make deploy-ui` recipes (`python -m demetra.deploy_lock -- ...`, Makefile:44, 67, 237) in the same Redis lock the deploy cycle takes (`demetra/services/daemons/deploy_lock.py`, using a throwaway `redis-cli` container on `demetra_default`), so a manual deploy cannot overlap an automatic one; `demetra/services/persistence/queue.py` also supplies `requeue_abandoned_jobs()` to recover jobs from force-stopped workers. The deploy cycle also publishes the worker rollout progress to Redis (`publish_worker_deploy_status`, `STATUS_BUS_DEPLOY_CHANNEL`/`DEPLOY_STATUS_KEY`): it counts the `worker` containers still on the previous revision ("busy") against those already on the target ("updated"), which the api service cannot do itself because it has no Docker socket. `GET /api/v1/deploy/status` (`demetra/api/deploy.py`) serves the snapshot and `/ws/v1/watcher/deploy` (`demetra/api/watcher.py`) pushes each change as a `deploy` envelope; the app version is read from `pyproject.toml` by `demetra/services/runtime/version.py`.
- `react/`: React frontend (Vite + TypeScript), including the fixed bottom-right `DeployBadge` that shows the app version and the worker rollout status ("idle" or "N updated / M busy") from the deploy REST snapshot and the `/ws/v1/watcher/deploy` websocket; `SessionStateFlow` picks the concurrent chain (Test Plan/Tests, Merged) for a full-flow session and the simple chain for a session labelled `FastTrack`
- `migrations/`: Alembic database migrations
- `alembic.ini`: Alembic configuration (drives the migration commands)
- `tests/`: Comprehensive test suite (84 `test_*.py` files, 86 total with `__init__.py`/`conftest.py`)
- `configs/`: Docker entrypoint (`configs/docker-entrypoint.sh`), provider-only OpenCode config derivation (`configs/derive-opencode-config.py`) and nginx config (`configs/nginx.conf`, `configs/proxy.params`, `configs/rq-theme.css` — the dark theme nginx injects into the RQ dashboard HTML through `sub_filter`, served from the checkout at `/rq/theme.css`; the dashboard itself ships Bootstrap 4 and is never modified) — `bootstrap.sh` and the systemd units (`configs/services/*.service`) were removed in `f5904d5` (2026-09-11) when `make deploy` moved to Docker, and the temporary host `configs/deployer.service` from `583d19c` is retired in favour of the `demetra-deployer` Swarm stack
- `wiki/audits/`: Dated audit directories (workflow audits, `2026-11-05-security-audit/` with numbered security findings) plus `workflow-state-machine.html` interactive Mermaid diagram (static asset)
- `Dockerfile`, `docker-compose.yaml`, `docker-stack.yaml`, `docker-stack-deployer.yaml`, `.dockerignore`: containerized deploy. Production runs on a single-node Docker Swarm from `docker-stack.yaml` (api, `worker` ×4, the single `watcher` daemon, rq-dashboard, postgres, redis) and `docker-stack-deployer.yaml` (the privileged deploy worker consuming the `deploy` queue, in its own stack on the external `demetra_default` network); `docker-compose.yaml` stays for local development and `make docker-test` (api, `worker` ×4, watcher, `deploy-worker`, rq-dashboard + one-shot migrate and React build; `make docker-up` leaves `deploy-worker` out). See `make deploy` / `make deploy-major` / `make docker-up`. The image also stages `.opencode/agents/` and `.opencode/skills/` in `/opt/demetra/opencode/` (outside the persistent `/home/demetra` volume) and `docker-entrypoint.sh` copies them into `~/.config/opencode/` on every start, so a volume created by an older image cannot shadow the agent definitions shipped with the current one. The image bakes the `opencode`, `wi`, `coderabbit`, `docker` and `docker compose` binaries onto `PATH` — all version-pinned build args (`OPENCODE_VERSION`, `WI_VERSION`, `CODERABBIT_VERSION`, `DOCKER_CLI_VERSION`, `DOCKER_COMPOSE_VERSION`), with final-stage version assertions on `opencode`, `coderabbit`, `docker` and `docker compose` so a stale cached `COPY --from=builder` fails the build instead of shipping an old binary; `wi` is the external MCP server wired into `opencode.json`, so agents can launch it in-container, `coderabbit` is installed by its own installer with `CODERABBIT_INSTALL_DIR=/usr/local/bin` and `CI=1` so the build never prompts for a browser login, and the deployer stack pins `DOCKER_PATH=/usr/local/bin/docker`. The host provider-credential file is mounted read-only as `~/.config/opencode/providers.json`; `configs/derive-opencode-config.py` derives the global `opencode.json` from it at container start, keeping `$schema` + `provider` only so host MCP/agent sections cannot shadow the project config. The Rust toolchain (`/usr/local/cargo`, `/usr/local/rustup` from `rust:1-slim`), the C toolchain (`gcc g++ make libc6-dev pkg-config`) and `bun` are required runtime dependencies even though Demetra itself never calls them: agents build and test the target projects Demetra manages (Rust, native-extension and JS projects) inside the container, so do not drop them to shrink the image. The runtime image carries no dev dependencies or `tests/`; `make docker-test` (`docker-compose.test.yaml`) bind-mounts the repo, installs the dev group into `/opt/venv` of a throwaway container and runs migrations + `pytest` against a disposable Postgres
- `.github/workflows/`: GitHub Actions CI (`checks.yml`)
- `.opencode/`: OpenCode agent definitions in `agents/` (11 `*-agent.md` files: `build`, `build-solo`, `merge`, `plan`, `rebase`, `research`, `resolve`, `review`, `test-plan`, `tests`, `validate` with `description`/`permissions` frontmatter — the ordered v2 rule list `{action, resource, effect}`, last match wins; `test-plan` and `tests` split planning and building into independent agents, with `tests` allowed to edit only test paths and `build` denied them, so the extension point is the rule list, not a rename; `build-solo` is the no-test-plan fallback that implements the feature and its tests together; npm manifest pins `@opencode-ai/plugin`). `.opencode/skills/` is gitignored: skills resolve as installed skills (`wiki-sync`, `wiki-consistency`, `wiki-dedup`, `wiki-archive`, `wiki-agents-file`, `code-review`, plus the release/fix skills)
- `opencode.json`: OpenCode agent toolchain configuration (MCP servers Demetra/WI/Linear; `plugins` list is empty — the `@langchain/langsmith-opencode` plugin was removed in `67d106c`, tracing now flows via env vars, see LangSmith below). The Linear MCP server is authenticated with a static `Authorization: Bearer {env:LINEAR_API_KEY}` header and `oauth: false`, fed from the environment layers; the Demetra MCP command no longer passes a cwd-relative `--env-file`
- `wiki/`: Persistent session knowledge base (pages, `INDEX.md` catalog + `By topic` clusters, `QUESTIONS.md` open discrepancies, `postmortems/` blameless incident postmortems per `postmortems/README.md`, 4 page types per `TEMPLATE.md` — see `wiki/README.md`; `.sessions.json` maps session ids to pages, machine-maintained; `wiki/archive/` holds retired pages preserved for provenance and linked with standard markdown `/archive/...` paths)

## Wiki

The `wiki/` directory is a persistent, compounding knowledge base: one Markdown page per session (debug chase, investigation, code review, or set of changes), cross-linked into a knowledge graph. `wiki/pages/` + `wiki/archive/` are an Open Knowledge Format bundle: each page carries `generated: {by: demetra, at: <ISO 8601 UTC>}` (replacing `date`), a one-sentence `description`, and `status: stable|draft|deprecated` (`deprecated` for archived pages). Cross-links use standard markdown links `[stem](/pages/stem.md)` or `[stem](/archive/stem.md)`, not `[[wikilinks]]`. Conventions and the page template: [wiki/README.md](wiki/README.md); the catalog of all pages: [wiki/INDEX.md](wiki/INDEX.md) (`## Pages` newest-first + `## By topic` clusters auto-maintained by `wiki-consistency`); open discrepancies tracked in [wiki/QUESTIONS.md](wiki/QUESTIONS.md). The one-time validator/migrator runs as `uv run python -m demetra.services.wiki.okf --dry-run`.

- Before planning or building, look for prior sessions on the same subsystem with the WI MCP `wiki_search` tool; do not read `wiki/INDEX.md` whole (about 17K tokens).
- For questions about past incidents, design decisions, or prior investigations, search the wiki first via the WI MCP tools (`wiki_search`, browse the catalog with `wiki_list_pages`, fetch a full page with `wiki_get_page`).
- After a session, record it as a page using `wiki/TEMPLATE.md` and keep the index and cross-links current (see the installed `wiki-sync` skill and `wiki-consistency`/`wiki-dedup`/`wiki-archive`/`wiki-agents-file` skills).

## Git Workflow

This project adheres strictly to the Git Flow branching model. AI agents must follow these guidelines:

### Main Branch:

- The `master` branch always contains production-ready, stable code.
- Never commit directly to `master`.
- Do not use `git push --force` on the `master` branch.
- Do not merge branches into `master` without explicit approval.

### Feature Branches:

- Create feature branches using the naming convention `<agent-name>/feature/<issue-id>-<descriptive-name>` (e.g., `opencode/feature/DEMETRA-10-add-user-authentication`).
- Use the [Conventional Commits](https://www.conventionalcommits.org) specification for commit messages (e.g., `feat:`, `fix:`, `docs:`).
- Ensure all local tests pass before committing.
- Use `git push --force-with-lease` if needed on your feature branch, but never on `master`.

### Pull Requests (PRs):

- Open a Pull Request for every completed feature branch.
- PRs must be reviewed and pass all CI checks before merging.
- The PR title should follow the Conventional Commits specification.

## Linear Workflow

- When starting implementation of any issue from `TODO`, move it to `In Progress` column.
- When feature is completed and PR is created, move it to `In Review` column.
- After approval, merge the feature branch into `master` and move the issue to `Done` column.
- If the feature branch is not merged into `master`, move it back to `In Progress` column.
- If the feature branch is closed without merging, move it to `Closed` column.

## Development Commands

### Package Management

```bash
# Install dependencies (including dev extras)
uv sync --all-extras --dev

# Upgrade dependencies and pre-commit hooks (Makefile:253)
make update                          # uu + uv sync --all-extras --dev + pre-commit autoupdate
```

`uu` is an external CLI, not a project dev dependency; the old `uv-bump` dev dependency was removed in `9625097`.

### Running Modules

From the project root, after creating a virtualenv and installing dependencies:

```bash
uv run main.py --project-name <project_name>
```

### Containerized Deploy

Production runs on a single-node Docker Swarm. `make deploy` renders `docker-stack.yaml` through `docker stack config` and applies it with `docker stack deploy`, building `mantiby/demetra:<commit>` first (the per-commit tag is what makes Swarm replace the tasks; a re-deploy of `:latest` would be a no-op). The app is api, four `worker` replicas, the single `watcher` daemon (Linear TODO and Done, GitHub notifications, merged PRs and the deploy source), rq-dashboard, postgres and redis; the deploy worker runs in its own `demetra-deployer` stack (`docker-stack-deployer.yaml`) on the external `demetra_default` network, so an app roll never kills the cycle that started it. `docker-compose.yaml` stays for local development and `make docker-test`. The old systemd path (`configs/bootstrap.sh`, `configs/services/*.service`, `systemctl restart demetra-*`) was removed in `f5904d5` (2026-09-11).

The rolling update (`deploy.update_config`: `parallelism: 1`, `order: start-first`, `failure_action: rollback`) replaces one worker at a time, starting the new task before the old one is retired; RQ finishes the workflow it holds on SIGTERM, so a running job is drained instead of killed. This is deliberately cheap here: breaking upgrades are always manual (`make deploy-major`, which renders the same file with `parallelism: 0` and `stop-first` so every task is replaced at once), and the automated deploy only ships backward-compatible patches with expand/contract migrations. Agent changes are mostly small patches, so a native rolling update covers them without the state machine the retired two-generation blue/green swap needed.

Prerequisites: Docker Swarm mode (`docker swarm init` on a fresh host) and Compose v2; the `mantiby/demetra:latest` image (built from the local Dockerfile by `make docker-build`), and `docker-build` needs Docker BuildKit. `.env.docker` must carry `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` mirroring `DB_*`, because `docker stack deploy` cannot interpolate them into the stack file the way Compose does.

```bash
cp .env.docker.example .env.docker   # then fill in real values, including POSTGRES_*
make check-compose                   # validate docker-compose.yaml (docker compose --env-file .env.docker config -q)
make check-stack                     # render-validate both Swarm stack files (docker stack config -c ...)
make deploy-major                    # first deploy or a breaking upgrade: build + stack (big-bang) + migrate/react + nginx
make deploy                          # patch deploy: git pull + build + migrate + stack roll + react + deployer stack + nginx
make deploy-ui                       # git pull + react one-shot build + nginx reload (frontend only)
# local development stack (no production stacks):
make docker-build && make docker-up  # build image + docker compose up with 4 workers
```

On a host that still runs the old Compose project, `make docker-down` first: the Compose containers hold 8001 and 9181, and the very first `make deploy-major` creates the Swarm services that publish them. `make deploy-major` fails fast with that instruction when the old Compose project is still running. Postgres publishes one shared host port (`54321:5432` in both `docker-stack.yaml` and `docker-compose.yaml`, added in `87aff2e`) for `psql` access; the stack otherwise reaches it over `demetra_default`.

`make deploy-ui` ships frontend-only changes: it pulls, rebuilds the React bundle through a one-shot `oven/bun` container and reloads nginx, leaving the image, the migrations and the running services untouched — a UI change goes live without restarting the API or interrupting the running workflows. It takes the same Redis deploy lock as `make deploy` and `make deploy-major` (`demetra/deploy_lock.py`, via a throwaway `redis-cli` container on `demetra_default`), so it cannot overlap an automatic deploy cycle, which rebuilds the same bundle.

Upgrading a Swarm host that still runs the pre-MNT-316 `listener` service and `deployer` daemon needs no manual step: the daemon's own automatic deploy of this revision rolls the app stack with `--prune`, which retires the `listener` service (its polls now run in `watcher`), and its self-update re-renders `docker-stack-deployer.yaml` from the new checkout, replacing the daemon loop with the deploy worker. The new `watcher` then enqueues the deploy cycles, and the first cycle the deploy worker runs confirms the self-update. A host still on the Compose project moves to Swarm through the manual `make deploy-major` above.

## Language & Environment

- Python >=3.14.10, <3.15.0 (see `pyproject.toml:6`; the Dockerfile builds on `python:3.14-slim`)
- Follow PEP 8 style guidelines, with Ruff enforcing style and linting (120 char line length)
- Use type hints for public functions and complex code paths
- Use only f-strings for string formatting (never use `.format()` or `%` formatting; sole exceptions: prompt-template substitution in `demetra/services/llm/prompt.py` and message-template substitution in `demetra/services/runtime/template.py`)
- Use list/dict/set comprehensions instead of `map`/`filter` where it improves readability
- Prefer `pathlib.Path` over `os.path` for filesystem paths
- Follow PEP 257 for docstrings where docstrings are used
- Use only named arguments instead of positional arguments in function and method calls

## Code Style & Tooling

Configured in `pyproject.toml`:

- **Ruff** for linting and import management (`[tool.ruff]`, `[tool.ruff.lint]`)
- **Bandit** for basic security checks (`[tool.bandit]`)
- **pre-commit** is used to run the tools before commits
- **ty** for type checking

Run manually:

```bash
uv run pre-commit run --all-files
uv run ruff check .
uv run ty check
uv run bandit -c pyproject.toml .
```

## Code Conventions

**Naming** (ruff N enforces most):
- Modules: `snake_case.py`; tests mirror at `tests/test_<module>.py`
- Classes: `PascalCase`; dataclasses in `library/models.py`, TypedDicts in `library/types.py`, env validation in `library/env.py`
- Functions: `snake_case`; module-level private helpers use a leading `_` (e.g. `demetra/tools/database.py`, `demetra/tools/docstrings.py`); external-CLI wrappers prefix the system name (`opencode_*`, `git_*`, `cursor_*`)
- Constants: `UPPER_SNAKE_CASE`; env-driven ones live in `demetra/settings.py`

**Architecture** (strict layering, no skipping):
- `demetra/library/` — pure: dataclasses, TypedDicts, exceptions, tables. No I/O.
- `demetra/services/<system>/` — one external system or cross-cutting area per subpackage (`agents/`, `auth/`, `chat/`, `daemons/`, `linear/`, `llm/`, `persistence/`, `quality/`, `runtime/`, `vcs/`, `wiki/`); `auth/`, `chat/`, `linear/`, `llm/`, `vcs/`, `wiki/` re-export through a facade `__init__.py`, while `agents/`, `daemons/`, `persistence/`, `quality/`, `runtime/` are plain packages imported by submodule path (e.g. `demetra.services.runtime.tui`). Subprocess wrappers return `tuple[int, str, str]` (`exit_code, stdout, stderr`).
- **Task model** — `demetra/library/models.py` defines the generic `Task` base (`kind: "linear" | "chat"`, `identifier`, `title`, `description`, `priority`, `state`, `url`, `tags`, `project_id`, `project_name`, `user_id`, `messages`) and the generic `Message` base (`task_id`, `parent_id`, `related_id`, `source`, `external_id`, `author_id`, `author_name`, `is_system`, `is_added_to_context`, `kind`, `body`). `LinearTask(Task)` / `Chat(Task)` and `LinearComment(Message)` / `ChatMessage(Message)` are the subtypes; the dataclasses are `kw_only=True` so subtypes can add defaulted fields. `Context.task` is the task of a workflow (it was `Context.linear_task`). Persistence: `tasks` (generic identity, `kind` discriminator), `linear_tasks` (Linear subtype), `messages` (unified history, including `kind='answer'` messages linked to `question` messages via `related_id` and tracked by `is_added_to_context`), `chats` (chat subtype row: `id` + `task_id`), `sessions` (workflow state, `task_id` FK → `tasks.id`; its `labels` column holds the decided `FastTrack`/`FullFlow` flow). Linear issues and their comments are mirrored locally by `demetra/services/linear/mirror.py`; the backfill CLI is `main.py --linear-sync [--dry-run]` (`demetra/services/linear/sync.py`).
- `demetra/workflows/<step>.py` — orchestrators; receive `Context`, call services. Entry points typically `run_<step>_*` (includes `review_fixes.py` for the `@demetra-ai fix review findings` listener flow, `comments.py` for applying Redis-batched CodeRabbit review comments and resolving their threads, and `research.py` for the `Research` label loop — creates related Linear ticket, persists `research_report`, uses `research` → `researched` steps (source ticket moved to In Review; step stays `research` if the Linear move fails)). `test_plan.py` runs the independent test-plan agent from a fresh session, persists `sessions.test_plan` and posts it once as a ticket comment; `fasttrack.py` (`resolve_fasttrack`, called from `main.py` before the plan step) asks the decider model whether the ticket is a small change, stores the `FastTrack` or `FullFlow` verdict in `sessions.labels`, mirrors it onto the Linear ticket and skips the decision for a session that already has a flow label, a build/test plan or a step past `plan`; a FastTrack session skips the test-plan and tests agents and builds with `build-solo-agent`. `build.py` runs the `build` and `tests` agents concurrently in one worktree when a test plan exists (neither stages nor runs the suite; the workflow stages with `git_add_all` after both) and then a `fix` pass that re-invokes the feature agent with extracted test errors; with no test plan it falls back to a single feature agent. Workflows read env via `Context.environment` (`SessionEnvironment` in `demetra/library/models.py`: project → user-shared → settings fallback, `EnvironmentConfigError` on missing key; see `wiki/pages/2026-09-16-mnt-205-revise-merged-environment.md`).
- `demetra/api/<resource>.py` — FastAPI `router = APIRouter(...)`; thin, delegates to services.
- `demetra/tools/<system>.py` — MCP tool modules (`database.py`, `docstrings.py`, `logs.py`) exposing `async def list_tools()` and `async def call_tool(name, arguments)`; dispatchers return a shared `ToolResult` (`demetra/tools/models.py`) carrying `content` + `is_error`. Shared helpers: `demetra/tools/config.py` (filesystem roots), `demetra/tools/models.py` (dataclasses), `demetra/tools/corpus.py` (frozen `Corpus`/`Ranked` snapshot + `CorpusCache` mtime/size cache, replacing per-module globals), `demetra/tools/search.py` (BM25F tokenization and scoring), `demetra/tools/utils.py` (`resolve_limit`). `demetra/tools/registry.py` aggregates them via a `MODULES`/`HANDLERS` table, re-exported through `demetra/tools/__init__.py`; `mcp_server.py` calls the package-level `list_tools` / `call_tool` and closes the DB pool on shutdown. The project wiki is no longer an MCP tool — it is served by the external WI MCP server (see `opencode.json`).

**Do NOT use**: `print()` (use `print_message` from `demetra.services.runtime.tui`; sole exception: `mcp_server.py` startup banner to stderr), PEP 585 typing (`Tuple[X]/Optional[X]/List[X]/Dict[X]` — use PEP 604 `X | None` / `list[X]`), mutable default arguments (use `field(default_factory=...)`), inline comments and emojis in code, bare `except Exception:` (catch specific `OSError`/`RuntimeError` instead; the accepted uses are MCP `call_tool` dispatchers that `logger.exception`, workflow cleanup paths carrying `# noqa: BLE001`, daemon poll-loop guards (`demetra/watcher.py`, the merged daemon's per-source guard), LLM-call boundary guards that `logger.exception` and raise a typed error (`demetra/services/llm/openrouter.py`), and best-effort copy/cleanup guards that `logger.exception` (`demetra/services/auth/copy.py`, `demetra/services/runtime/project.py:312,323`)) and `# noqa` suppressions — check `pyproject.toml` (`[tool.ruff]`, `[tool.ruff.lint]`, `[tool.ruff.lint.per-file-ignores]`, `[tool.bandit]`, `[tool.ty.src]`) for the canonical list of allowed ignores/exclusions for `ruff`, `ty` and `bandit`; do not add new suppressions without updating config.

**Imports**: Always place imports at the top of the file (global scope). Local imports inside functions are permitted only in rare cases where they are necessary to resolve circular import dependencies (e.g. the lazy workflow imports in `demetra/services/vcs/github.py:695,714` and the lazy encryption/model imports in `demetra/services/persistence/database.py:3078`).

**Feature flags**: `demetra/settings.py` defines `FEATURES` (`is_ruff_enabled`, `is_pytest_enabled`, `is_type_check_enabled` from `IS_RUFF_ENABLED` / `IS_PYTEST_ENABLED` / `IS_TYPE_CHECK_ENABLED`, all default `False` — `demetra/workflows/lint.py` only runs `ruff`/`ty`/`pytest` when package installed *and* flag `True`; plus `is_worktree_cleanup_enabled` from `WORKTREE_CLEANUP`, default `False` — when enabled a session drops its worktree and branch, pulls master and creates a fresh worktree at start, and removes the worktree at end; when disabled an existing worktree is reused and kept, though `delete_session` always force-removes any surviving session worktree), `SEARCH` (docstring weights and limits; stop words live as `SEARCH_STOP_WORDS` in `demetra/library/constants.py`, consumed by `demetra/tools/search.py`), `WIKI` budgets (`WIKI_DIFF_HUNK_CAP` (max lines of unified diff passed to the page author as its only source of real code) /`_BUILD_PLAN_CAP`, `WIKI_REVALIDATION_ENABLED`; wiki pages are always LLM-authored via `compose_wiki_page`, there is no budget gate — a body missing any `WIKI_REQUIRED_SECTIONS` heading in `demetra/library/constants.py` raises `WikiError` and no page is written), `MAX_ATTEMPTS` (per-step retry budgets keyed by workflow — `run`/`plan`/`build`/`review`/`merge`/`rebase`/`listener`/`research`/`ci`/`test_plan`/`build_fix`, each read from its `MAX_*_ATTEMPTS` env var; `test_plan` budgets the independent test-plan agent and `build_fix` the post-build fix pass; the review budget is persisted durably in `sessions.review_attempts` and survives worker restarts — commit `8749154`, wiki `durable-review-attempts-budget`), `PENDING_COMMENTS_TTL` (default `86400`s, Redis claim window for a saved CodeRabbit comment batch, MNT-324), the `DEPLOY` config for the deploy source (`DEPLOYER_POLL_INTERVAL` 60, `DEPLOY_MIN_INTERVAL` 300, `DEPLOY_STEP_TIMEOUT` 15000, `DEPLOY_HOST_CHECKOUT` default `/home/manti/www/demetra`, `DEPLOY_REPOSITORY`, `DEPLOY_STATE_PATH` (unset by default; `demetra/services/daemons/deploy_support.py:17` resolves it to `/var/lib/demetra/deployer-state.json`, shared by the deploy cycle and the manual deploy lock), `DEPLOY_NGINX_RELOAD_COMMAND` (executed from a throwaway privileged `--pid host` container, since Swarm cannot put a task in the host PID namespace), and `docker_path`/`git_path`/`github_path` for the deploy cycle's CLI calls), the agent network-retry pair (`MAX_AGENT_NETWORK_ATTEMPTS` default 5, `AGENT_NETWORK_BACKOFF_BASE` default 1.0 — exponential-backoff retries of transient opencode agent network errors such as `ECONNRESET`/`ETIMEDOUT`, set up by MNT-276), and `MAX_AGENT_FAILURE_ATTEMPTS` default 5 (retries of classified typed agent failures, MNT-318). Lint/tests are opt-in.

## Testing Guidelines

- Use `pytest` for tests
- Tests live in `tests/` directory
- Run with `make test` or `uv run pytest tests/`
- Group test cases in classes named `Test<Feature>` (e.g. `TestWaitlistCliList`); do not use module-level `def test_*` functions for new tests (legacy module-level tests remain in `tests/test_allowlist_cli.py` and `tests/test_migrations.py`)
- When testing OpenCode invocations (validating output format, extracting token usage, checking `--help`, smoke runs, etc.), use free models whenever possible instead of paid ones — pick a free-tier model for throwaway verification runs and reserve paid models for the real pipeline

## Database Migrations

When creating Alembic migrations:

- Use descriptive names in snake_case (e.g., `add_users_table`, `drop_sessions_column`, `create_oauth_tokens_index`)
- Prefix with operation type: `add_`, `create_`, `drop_`, `alter_`, `remove_`, `rename_`
- Include the table name and what changed
- Example: `uv run alembic revision --autogenerate -m "add_user_keys_column"`

## Environment & Configuration

Environment is controlled primarily via `demetra/settings.py` and `.env`. Agent subprocesses inherit `DB_HOST`/`DB_PORT`/`DB_USER`/`DB_NAME` (project → user-shared → system) but not a system `DB_PASSWORD`: the Demetra MCP server reads the encrypted project/user `DB_PASSWORD` entry and exits at startup when it is missing.

## Dependencies

Declared in `pyproject.toml` (core under `dependencies`, dev tooling under `[dependency-groups] dev`) and locked in `uv.lock`.

## External Dependencies

Demetra coordinates the following external tools:

- **OpenCode**: AI coding assistant for planning and building features; agent runs use the `--standalone` flag when the CLI advertises it — support is probed from `run --help` and cached per CLI path (`opencode_supports_standalone`, `demetra/services/agents/opencode.py:1021-1053`)
- **Cursor**: AI-powered code review tool
- **CodeRabbit**: Alternative AI code review tool. The CLI (version-pinned `CODERABBIT_VERSION`) is baked into the image at `/usr/local/bin/coderabbit` and run by `demetra/services/agents/coderabbit.py::coderabbit_review_agent` in `review --agent` mode; its NDJSON `finding` events are parsed into `CodeRabbitFinding` records and fed into the same LLM-summarized review output as the OpenCode reviewers, so the build agent receives them on the next turn. Authentication is headless via the inline `--api-key` flag using `CODERABBIT_API_KEY` resolved through the project → user-shared → settings layers (never written to disk); `CODERABBIT_REGION` selects `eu`. It runs only when `IS_CODERABBIT_ENABLED` is true and a key resolves, on the first review round by default (`CODERABBIT_REVIEW_EVERY_ROUND` widens it to every round), and a non-zero exit is a soft warning that never aborts the round
- **Linear**: Issue tracking via GraphQL API; issues and their comments are mirrored into the local `tasks`/`messages` tables (`demetra/services/linear/mirror.py`), backfilled with `main.py --linear-sync`. The Linear MCP server (`https://mcp.linear.app/mcp`) authenticates with `LINEAR_API_KEY` as a static Bearer header resolved project → user-shared → system (`SessionEnvironment.system_env`). The flow verdict is mirrored back as the `FastTrack`/`FullFlow` ticket label, resolved by name through the team's labels (`demetra/services/linear/labels.py`) with `LINEAR_FASTTRACK_LABEL_ID` / `LINEAR_FULLFLOW_LABEL_ID` as the fallback ids
- **GitHub**: PR creation and notification-driven merge, rebase, `fix review findings` and CodeRabbit review-comment batching triggers, with immediate `"eyes"` comment reactions (`react_to_comment`) on command pickup (`demetra/watcher.py` → `demetra/services/daemons/listener.py::poll_notifications` → `demetra/workflows/{merge,rebase,review_fixes,comments}.py`)
- **OpenRouter**: LLM API for plan-question extraction (`extract_questions`), lint/test error extraction (`extract_errors`, MNT-308), review and wiki summarisation, PR description generation, and the per-session flow decider (`decide_fasttrack`, model from `OPENROUTER_DECIDER_MODEL`, default `openai/gpt-oss-20b`, MNT-343) (`demetra/services/llm/openrouter.py`)
- **WI**: project wiki search/read/list via MCP (`opencode.json` `mcp.servers.WI`, `wi` command) — the in-repo `wiki_*` MCP tools were removed in favour of it
- **LangSmith**: tracing via environment variables, not an OpenCode plugin (`plugins: []` since `67d106c`). Tracing is one platform-wide configuration: `docker-compose.yaml` forwards host `LANGSMITH_*` into containers with tracing opt-in (default `false`), and `settings.LANGSMITH` gates tracing on a configured API key (a whitespace-only key counts as missing) and forces in-process tracing off when there is none. `SessionEnvironment.system_env` derives the same flags from that single source — project/user layer overrides are ignored — so all sessions share the configured platform project, `LANGSMITH_PROJECT` (default `Demetra`); the platform API key must be authorized for that project. The shared key itself is kept out of `system_env`: only the agent run that emits traces receives it, via `SessionEnvironment.tracing_env` and `forward_tracing=True` (`demetra/library/models.py:935,964`, `demetra/services/runtime/subprocess.py:64,102`, `demetra/settings.py:268-281`)

## Security Guidelines

- Never commit secrets, passwords, or API tokens
- Configure sensitive values via environment variables
- Run `bandit` periodically or in CI
- Validate any external input before using it in system calls or network operations

## AI Behavior

Response style — concise and minimal: working code without boilerplate or unnecessary explanation, clear naming over comments, no tangential suggestions.
