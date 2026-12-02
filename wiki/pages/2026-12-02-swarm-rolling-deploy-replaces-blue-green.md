---
title: Swarm rolling updates replace the Compose blue/green worker swap
generated: {by: demetra, at: '2026-12-02T07:18:26Z'}
description: Production deploy moved from the hand-rolled Compose blue/green worker swap to two Docker Swarm stacks, with per-commit image tags, a rolling worker update and a manual big-bang path for breaking upgrades.
type: implementation
status: stable
session_id: ses_dcd0f5c6dffeKtjx1tHAbtQeu0
services: [.env.docker, AGENTS, Makefile, README, settings, library/models, library/types, daemons/deployer, daemons/deploy_lock, daemons/deploy_support, daemons/swarm, docker-compose, docker-stack, docker-stack-deployer, test_deployer, test_deploy_lock, test_docker_compose, test_entrypoints, test_swarm, INDEX]
branch: '-'
tickets: []
tags: [deploy, docker, swarm, compose, workers, rq, rolling-update, blue-green, infrastructure]
related: [2026-11-25-mnt-323-worker-generation-swap.md, 2026-11-14-mnt-315-auto-deploy-on-master-commits.md, 2026-11-25-deploy-deadlock-container-cleanup.md, 2026-11-12-scale-workers-without-recreate.md, 2026-08-10-docker-compose-deploy.md]
---

# Swarm rolling updates replace the Compose blue/green worker swap

## TL;DR

Production now runs from two Docker Swarm stacks — `docker-stack.yaml` for the app and `docker-stack-deployer.yaml` for the deploy daemon — while `docker-compose.yaml` stays for local development and `make docker-test`. Each deploy builds `mantiby/demetra:<commit>` and re-renders the stack with that tag, so Swarm sees a changed spec and rolls the four workers one replica at a time, starting the new task before the old one is retired; RQ drains the job it holds on SIGTERM. Breaking upgrades stay manual (`make deploy-major` renders the same file with `parallelism: 0` and `stop-first`), and the automated deploy only ships backward-compatible patches with expand/contract migrations. This deliberately reverses the MNT-323 blue/green decision: agent changes are mostly small patches, so a native rolling update is a cheaper trade-off than the hand-rolled two-generation swap.

---

## Context

MNT-323 ([the swapped-generations page](/pages/2026-11-25-mnt-323-worker-generation-swap.md)) replaced the queue-drain wait with two Compose worker generations, `worker-blue` and `worker-green`, swapped by a one-shot `worker-swap` service. That design worked, but it carried its own state machine: `worker_slot`, `draining_workers`, exactly-once TERM signalling, later-cycle reaping, a hung-workflow watchdog and two generations of containers alive during every deploy.

The research that preceded MNT-323 had already compared that hand-rolled swap against Docker Swarm mode and chose the swap. This session revisited the trade-off and picked Swarm, because the deployment's operating model makes a rolling update cheap:

- Breaking upgrades are always run by hand. The automated deploy only ships backward-compatible patches, so a brief mix of old and new containers is safe.
- Migrations are already expand/contract. The migration runs before the stack roll, so old tasks keep working against the new schema until they are replaced.
- Agent-driven development produces mostly small patches. A native `deploy.update_config` covers them without maintaining swap bookkeeping.

## Stack files

**File:** `docker-stack.yaml`

One production stack on a single-node swarm: `postgres`, `redis`, `api`, `worker` ×4, `watcher`, `listener`, `rq-dashboard`. It keeps the Compose anchors (`x-demetra-base`, `x-demetra-app`, `x-demetra-restart`, `x-demetra-rolling`) but drops the Compose-only lifecycle keys — no `container_name`, no `restart`, no `depends_on`, no one-shot services. PostgreSQL, Redis and the dashboard publish their ports at service level; Swarm ingress makes `start-first` safe on those single-replica services.

Key differences from the Compose file:

- `restart_policy` replaces `restart` (`condition: any`, `max_attempts: 0`).
- `update_config` carries the rolling behaviour: `parallelism: ${DEPLOY_UPDATE_PARALLELISM:-1}`, `order: ${DEPLOY_UPDATE_ORDER:-start-first}`, `failure_action: rollback`, `monitor: 30s`. `make deploy-major` renders the same file with `parallelism: 0` and `stop-first`, which replaces every task at once.
- The worker keeps `stop_grace_period: 14460s` (the queue's four-hour job timeout plus a minute) so RQ can finish the job it holds.
- The worker update uses a longer `delay: 15s` than the other services.
- `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` moved into `.env.docker` next to `DB_*`, because `docker stack deploy` cannot interpolate secrets the way Compose can. The transition is part of the manual major migration.

**Network and volume names.** Swarm prefixes network and volume *keys* with the stack name. The app stack therefore keys its network `default` with an explicit `name: demetra_default` (which is also what Compose derives from `<project>_default`), and keys its volumes `postgres_data` / `redis_data` / `app_data` with explicit `name: demetra_*`, so the existing `demetra_postgres_data`, `demetra_redis_data` and `demetra_app_data` volumes are reused instead of recreated under a double prefix.

**File:** `docker-stack-deployer.yaml`

The deploy daemon is its own single-service stack (`demetra-deployer`) on the external `demetra_default` network, so rolling the app never kills the daemon. It overrides the image entrypoint with `["python", "-m", "demetra.deployer"]` and sets `user: root`, because the daemon needs root for the host Docker socket and for `git pull` as the checkout owner; the standard entrypoint would chown the app home and `setpriv`-drop to `demetra`, and it also derives the opencode provider config that only agent-running services need. `working_dir: /opt/demetra/src` pins the daemon to the image-baked code rather than the host bind mount.

## Rendering

`docker stack deploy` ignores `env_file` and does not read `.env`, so both paths render the file first:

```bash
DEMETRA_IMAGE=mantiby/demetra:$(git rev-parse HEAD) docker stack config -c docker-stack.yaml \
  | docker stack deploy -c - --resolve-image never --prune demetra
```

`docker stack config` expands `env_file: .env.docker` into plain `environment` entries and interpolates `${}` from its own environment. The deployer passes the two values the file cannot hard-code through a `SessionEnvironment` (`DEMETRA_IMAGE`, `DEPLOY_HOST_CHECKOUT`) instead of shelling out to `env`, which also keeps secrets out of argv and logs. `docker compose config` output is *not* usable as input: the stack parser rejects Compose's top-level `name` key.

The per-commit tag is load-bearing: Swarm compares service specs, not image contents, so re-deploying a static `:latest` would leave every task untouched. `--prune` retires services dropped from the file.

## Daemon and manual path

**File:** `demetra/services/daemons/swarm.py`

New helper module. It builds the `docker stack config` / `docker stack deploy` pairs for both stacks, the migrate / React-build / nginx-reload one-shots, the detached self-update helper, the container queries (`docker ps` by service label, `docker inspect` for the `org.opencontainers.image.revision` label), and the revision polling. `list_revisions` normalises an empty label to `<no value>` so a container built without a revision never looks like a successful deploy.

**File:** `demetra/services/daemons/deployer.py`

`build_deploy_steps` now returns `pull`, `build` (per-commit tag), `migrate`, `stack`, `react_build` and the optional `nginx_reload`. `run_deploy` waits for the `postgres` service, runs the migration, applies the stack, then polls the `api` revision until it carries the gated commit. The api is stateless and converges quickly; the workers roll independently and are deliberately not awaited, because a workflow can drain for hours while `docker stack deploy` has already detached. Each cycle starts with `requeue_abandoned_jobs()`, so a job left in the started registry by a hard-killed worker is recovered instead of waiting for RQ's own cleanup. `deploy_lock_timeout` budgets the extra steps plus `STACK_WAIT_BUDGET` and `REVISION_WAIT_TIMEOUT`. `get_running_revision` reads the api containers and refuses a mixed revision.

**File:** `demetra/services/daemons/deploy_lock.py`

The manual lock runs `redis-cli` in a throwaway container on `demetra_default` against the `redis` service; `compose_command` is gone from `deploy_support.py`.

**File:** `Makefile`

- `deploy` / `deploy-steps`: pull, build, wait for postgres, migration one-shot, stack roll, React build, deployer stack, nginx reload.
- `deploy-major` / `deploy-major-steps`: build, apply the stack with `UPDATE_PARALLELISM=0 UPDATE_ORDER=stop-first`, then wait, one-shots, React build, deployer stack, nginx reload.
- `deploy-ui`: pull, React build, nginx reload only.
- `check-stack`: render-validates both stack files.
- `force-recreate-steps`, `worker-swap*`, `worker-bootstrap*` and `docker-deploy` are removed.

`DeployState` shrank to `last_deployed_sha`, `last_deploy_at`, `last_failed_sha`, `last_error` and `pending_recreate`; `from_payload` tolerantly ignores the retired blue/green fields so an old state file cannot stop the poll loop. Self-update runs through a detached `docker run` helper that re-renders the deployer stack with the per-commit image, so replacing the deployer task cannot abort the deploy that started it. `nginx_reload` became optional: Swarm cannot put a service in the host PID namespace, so the reload executes from a throwaway privileged `--pid host` container and a failure is logged without failing the deploy.

## Known risks

- A worker rolling update can stay in progress for hours while RQ drains. A later `docker stack deploy` may hit an in-flight or out-of-sequence update; the daemon retries on its next cycle.
- The first Swarm deploy on a host that still runs the old Compose project needs `make docker-down` first, because the Compose containers hold 8001/9181/54321.
- `.env.docker` must keep `POSTGRES_*` equal to their `DB_*` counterparts; there is no interpolation to derive them.

## Test Results

- `uv run pytest tests/` — 1886 passed, including the new `tests/test_swarm.py` (command shapes, stack-file invariants, revision polling) and the rewritten `tests/test_deployer.py` (steps, lock budget, revision gating, self-update, abandoned-job recovery, Makefile parity).
- `uv run ruff check .`, `uv run ty check` — clean.
- `uv run bandit -c pyproject.toml -r demetra/` — no issues.
- `docker stack config -c docker-stack.yaml` and `docker stack config -c docker-stack-deployer.yaml` — both render (validated with a temporary `DEMETRA_IMAGE`); a full `docker stack deploy` was not run, so the transition to the production host remains part of the manual `make deploy-major`.

## Update — 2026-12-02 10:32

Final pass after the first draft, all included in the same uncommitted change set:

- `requeue_abandoned_jobs()` is now called at the start of every deploy cycle, so removing the worker-swap watchdog did not remove abandoned-job recovery. The daemon tests mock it and assert it runs.
- The manual `BUILD_IMAGE` now stamps `org.opencontainers.image.revision=<sha>` like the daemon build, so `get_running_revision` can seed the deploy state after a manual deploy.
- `nginx_reload_command()` returns an empty list when `DEPLOY_NGINX_RELOAD_COMMAND` is empty, keeping `nginx_reload` genuinely optional.
- `make docker-up` leaves the deployer out of the local Compose stack, because the daemon now drives the production Swarm stacks and would otherwise roll a `demetra` stack from the local checkout.
- Postgres credentials, the `default` network key and the neutral volume keys were validated with `make check-stack`; `make check-compose` also passes.
- `wiki/INDEX.md`, the MNT-323 page and the MNT-315 consistency note point at this page; `tests/` reports 1886 passed, with `ruff`, `ty` and `bandit` clean.

## Follow-ups

- Run the first `make deploy-major` on the production host and confirm the stack publishes 8001/9181/54321.
- Watch for a deploy that overlaps a long worker drain and confirm the next cycle retries cleanly.
- `compose_services` is gone from settings and types; drop any remaining external reference to it.

## References

- Superseded design: [MNT-323: Swap RQ workers between two generations on deploy](/pages/2026-11-25-mnt-323-worker-generation-swap.md)
- Related: [MNT-315: Auto deploy on master commits](/pages/2026-11-14-mnt-315-auto-deploy-on-master-commits.md)
- Related: [Deploy deadlock from an interrupted recreate](/pages/2026-11-25-deploy-deadlock-container-cleanup.md)
- Related: [Scaling RQ workers without recreating running containers](/pages/2026-11-12-scale-workers-without-recreate.md)
- Related: [Docker Compose deploy](/pages/2026-08-10-docker-compose-deploy.md)
