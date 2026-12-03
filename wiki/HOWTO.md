# Demetra HOWTO

## Configuration

Set system defaults via `.env` (local) or `.env.docker` (Docker Compose); see [demetra/settings.py](demetra/settings.py) and [.env.docker.example](.env.docker.example) for all options, including opt-in `IS_RUFF_ENABLED` / `IS_PYTEST_ENABLED`, `WORKTREE_CLEANUP`, `MAX_*_ATTEMPTS` budgets, `PENDING_COMMENTS_TTL`, and platform-wide `LANGSMITH_*` tracing. Per-project and user-shared overrides (including encrypted `DB_PASSWORD`, `LINEAR_API_KEY`, and `OPENROUTER_API_KEY` entries) are resolved through `SessionEnvironment` and managed in the web UI.

## Deployment

Production runs on a single-node Docker Swarm. `docker-compose.yaml` stays for local development and `make docker-test`; `docker-stack.yaml` (the app) and `docker-stack-deployer.yaml` (the deploy worker) are the production stacks:

```bash
cp .env.docker.example .env.docker   # then fill in real values (POSTGRES_* must mirror DB_*)
make check-compose                   # validate docker-compose.yaml
make check-stack                     # render-validate both Swarm stack files
make deploy-major                    # first deploy or a breaking upgrade: recreate every task at once
make deploy                          # patch deploy: build, migrate, roll the stack, deployer stack, nginx
make deploy-ui                       # pull + react-build + nginx reload (frontend-only, no API/worker restart)
make docker-build && make docker-up  # local Compose stack for development
```

Every deploy builds `mantiby/demetra:<commit>` and re-renders the stack with that tag, because Swarm compares service specs and would otherwise treat a re-deploy of `:latest` as a no-op. `make deploy` and the deploy cycle apply `docker-stack.yaml`, which rolls the four workers one replica at a time with a new task started before the old one is retired; RQ drains the workflow it holds on `SIGTERM` within the configured stop grace period (`WORKER_STOP_GRACE_PERIOD`, derived from `SUBPROCESS_TIMEOUT` plus a minute), while workflows that exceed that grace period may be forcibly terminated (and requeued once their started-job registry entry expires, if retries remain). The automatic deploy only ever ships backward-compatible patches — migrations are expand/contract — while breaking upgrades (a contract migration, a breaking dependency, a manual data fix) stay manual via `make deploy-major`, which stops application consumers while migrations run and then starts the updated tasks with `parallelism: 0` and `stop-first`. For agentic development this is a cheap trade-off: agent changes are mostly small patches, and a native rolling update replaced the hand-rolled two-generation swap.

`make deploy`, `make deploy-major`, and `make deploy-ui` all acquire the same Redis deploy lock (`python -m demetra.deploy_lock`) as the automatic deploy cycle, preventing overlapping manual and automatic deploys. The `watcher` daemon is the single universal watcher: one poll loop over a source registry (`demetra/services/daemons/registry.py`) drives the Linear TODO watcher, the GitHub notification listener, the Linear Done status listener (which marks a session `merged` once its ticket reaches Done) and the deploy source, each at its own interval, and every source only enqueues work. The deploy source hands a deploy cycle to the dedicated `deploy` queue whenever none is pending, and the privileged deploy worker in its own `demetra-deployer` stack runs the cycle, so updating the app never kills it: the cycle reads `origin/master`, deploys a commit only when its GitHub check runs have all passed, at most once per `DEPLOY_MIN_INTERVAL`, and updates its own stack from the new image once the app deploy succeeded. It runs against the host checkout (`DEPLOY_HOST_CHECKOUT`, bind-mounted at itself) and the baked Docker CLI (`DOCKER_PATH=/usr/local/bin/docker`), logging to `/var/log/demetra/deploy-worker.log`. A Swarm host still running the pre-MNT-316 `listener` service and `deployer` daemon upgrades itself: the daemon's deploy of this revision prunes `listener` and re-renders its own stack as the deploy worker. See [the Swarm rolling deploy page](wiki/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md), [the deploy daemon page](wiki/pages/2026-11-14-mnt-315-auto-deploy-on-master-commits.md), [the deploy deadlock recovery page](wiki/pages/2026-11-25-deploy-deadlock-container-cleanup.md) and [the universal watcher page](wiki/pages/2026-12-01-mnt-316-universal-watcher.md).

## Development

```bash
make check         # Type checking (ty) + pre-commit (Ruff, Bandit)
make test          # Run pytest suite locally
make docker-test   # Run migrations + pytest against disposable Postgres in Docker
make ci            # Run a full CI pipeline
make docs          # Generate API documentation in docs/
uv run python -m demetra.services.wiki.okf --dry-run  # Validate the OKF wiki bundle
```
