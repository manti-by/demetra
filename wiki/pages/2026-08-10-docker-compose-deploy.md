---
title: Docker Compose deploy
generated: {by: demetra, at: '2026-08-10T00:00:00Z'}
description: Records adding a parallel `docker-compose.yaml` stack — Postgres, Redis, api, four workers, watcher, listener, rq-dashboard and a one-shot React build on `mantiby/demetra` — driven by `make docker-*` targets and validated live (MNT-164), later superseded by the 2026-08-18 anchor refactor.
type: implementation
status: stable
session_id: '-'
services: [deploy, configs, runtime, daemons]
branch: feature/mnt-164-docker-compose
tickets: [MNT-164, MNT-40, MNT-119]
tags: [docker, compose, deploy, makefile, watcher, process-manager, daemon, systemd, nginx]
related: [2026-03-02-process-manager.md, 2026-08-18-compose-anchors-refactor.md, 2026-07-07-project-deploy-script.md, 2026-08-17-docker-setup-review.md, 2026-11-25-mnt-323-worker-generation-swap.md, 2026-12-02-swarm-rolling-deploy-replaces-blue-green.md]
---

# Docker Compose deploy

## TL;DR

Added a parallel `docker-compose.yaml` path running the full stack (Postgres, Redis, api, 4 workers, watcher, listener, rq-dashboard, one-shot React build) on `mantiby/demetra`. Systemd `make deploy` unchanged. Driven by `make docker-*` + gitignored `.env.docker`; validated against a live daemon.

---

## Overview

MNT-106 shipped `Dockerfile`; MNT-119 added systemd deploy. This mirrors the app layer in compose — same ports (8001, 9181), same 4 workers. Host nginx still proxies to published ports.

## Step 1 — Compose stack

**File:** `docker-compose.yaml` — project `demetra`, volumes `demetra_db_data`, `demetra_redis_data`, `demetra_react_dist`, `demetra_app_data`:

- `db` — `postgres:18-alpine`, `pg_isready` healthcheck, volume on `/var/lib/postgresql` (not `…/data` — 18+ uses pg_ctlcluster subdirs, docker-library/postgres PR 1259).
- `redis` — `redis:7`, ping healthcheck.
- `migrate` — one-shot `alembic upgrade head` (`${DEMETRA_IMAGE:-mantiby/demetra:latest}`), gated on `db` healthy, `restart: "no"`.
- `api` — `uvicorn --port 8001 --workers 4`, gated on `migrate: service_completed_successfully` + `db`/`redis` healthy, `127.0.0.1:8001` loopback (host nginx sole ingress).
- `worker` — `python -m demetra.worker` with `deploy.replicas: 4` (mirrors `worker@{1..4}.service`), same gates. `docker-up`/`docker-deploy` also pass `--scale worker=4` for Compose <2.20 compat.
- `watcher`/`listener` — `python -m demetra.watcher/listener`, same gates (`init_db` is only `SELECT 1`; poll loops need real tables).
- `rq-dashboard` — `redis://redis:6379/1 --port 9181`, `127.0.0.1:9181` loopback.
- `react-build` — `oven/bun:1` one-shot `bun install && bun run build` on `./react` (rw) with `demetra_react_dist` on `/app/dist`.

Shared: `env_file: .env.docker` + `environment: DB_HOST=db`, `REDIS_URL=redis://redis:6379/1`, `PARENT_HOME=/home/demetra/`, `LOG_PATH=/root/demetra.log`. App services mount `demetra_app_data` on `/root` (persists worktrees, UV venvs, session logs, auth — otherwise `down` destroys state while Postgres keeps dead `local_path`s) and `${HOME}:/home/demetra:ro` (for `copy_auth_from_parent`).

Runtime deviations from plan:
- `LOG_PATH` override: `dictConfig(LOGGING)` at import (`runtime/tui.py:11` via `app.py`/`watcher.py`/`listener.py`); default `/var/log/demetra/demetra.log` has no parent in container → crash. `/root/demetra.log` lands in persisted volume.
- `react-build` `./react` rw: `bun install` needs `node_modules` under a writable parent.
- `migrate` mounts `./migrations:ro`: `.dockerignore` excludes `migrations/versions` from image.
- Strict `depends_on` on `worker`/`watcher`/`listener` prevents crash-loops.
- Loopback publishes for `api`/`rq-dashboard` (no TLS/auth of own; nginx terminates).
- `docker-deploy` uses `make docker-build` prerequisite (no `build:` in compose, so `docker compose build` is no-op); `pull` scoped to `db redis react-build`; `up -d` scoped to long-running services so one-shots don't re-run and wipe `demetra_react_dist`.

## Step 2 — Make targets

**File:** `Makefile` — `docker-up/down/logs/ps/migrate/clean` (`down -v --remove-orphans`) + `docker-deploy`. `docker-deploy` builds, pulls infra, runs `up --abort-on-container-failure migrate react-build` foreground (fail-fast), then `up -d --scale worker=4 api worker watcher listener rq-dashboard` + `ps`. Scoped bring-up avoids re-running one-shots.

## Step 3 — Env wiring

**Files:** `.env.docker.example`, `.env.docker` (gitignored), `.gitignore` — template + operator copy. Existing `.env` not sanitized (out of scope).

## Step 4 — psycopg-binary dependency

**Files:** `pyproject.toml`, `uv.lock` — restored `psycopg-binary==3.3.4` (pure `psycopg` has no libpq in slim image; `alembic` failed `no pq wrapper available`). Systemd path unaffected (host libpq).

## Test Results

- `docker compose --env-file .env.docker config -q` passes; rendered config shows healthchecks, gates, replicas.
- `docker-deploy`/`docker-up` `--scale worker=4` enforces 4 workers on any Compose v2.
- One-shot lifecycle verified against live daemon; loopback `curl` 200s; app-state survives `down/up` via volume; `down/up/clean` idempotent.
- `make test`, `ruff check`, `ty check` pass.

---

## Source — [2026-03-02-process-manager](/archive/2026-03-02-process-manager.md)

MNT-40 (2026-03-02): `watcher` polls Linear TODO every 5 min, spawns `main.py` up to `num_cpu−1`, tracks `sessions` `pending→processed/failed`. Compose `watcher`/`worker` are containerized continuation; original shipped systemd units in `configs/`.

## Source — [2026-07-07-project-deploy-script](/archive/2026-07-07-project-deploy-script.md)

The retired systemd path this compose stack replaced: `Makefile` `deploy` (`git pull --ff-only` → `uv sync` → `alembic upgrade head` → bun build → `systemctl restart demetra-*` → nginx reload) plus `configs/bootstrap.sh` first-time setup with systemd units and `.env`-fed auth (MNT-119, 2026-07-07). Removed in `f5904d5` (2026-09-11); `configs/` now holds only `docker-entrypoint.sh`, `nginx.conf` and `proxy.params`, and `make deploy` runs this Docker Compose stack. Originally decided in [2026-07-07-project-deploy-script](/archive/2026-07-07-project-deploy-script.md) on 2026-07-07.

## Follow-ups

Host nginx still serves `react/dist` from `/home/manti/www/demetra/react/dist`; bridging `demetra_react_dist` volume is operator step.

## Consistency notes

- (2026-08-19) Refactored onto anchors — see [2026-08-18-compose-anchors-refactor](/pages/2026-08-18-compose-anchors-refactor.md). Changes: `postgres:18`, volumes `demetra_postgres_data` (was `demetra_db_data`), no `demetra_react_dist`, app mount `/home/demetra/`, per-service `/var/log/demetra/<svc>.log` via bind, `migrate` mounts `.:/srv/demetra/src/`, `react-build` `/srv/demetra/src/`, `--host 0.0.0.0` with `8001:8001`/`9181:9181` all-interfaces, nginx `location / → 127.0.0.1:3000`.
- (2026-08-24) `deploy.replicas` removed; 4 workers via `Makefile:103,123` `--scale worker=4`.
- (2026-09-14) `/rq/` 404: `proxy_pass` lacked trailing slash, dashboard serves on `/`. Fixed `rq-dashboard --url-prefix /rq` (`e2509f1`); nginx unchanged.

> **Consistency note (2026-10-06, Consistency Agent):** worker count changed since:
> `docker-compose.yaml:107` now carries `deploy.replicas: 2`, `make deploy`
> (`Makefile:31`) runs `--scale worker=2`, and only `make docker-up`
> (`Makefile:101`) keeps `--scale worker=4`. The "4 workers" wording above is
> stale for the deploy path.
>
> **Correction (2026-10-26, Consistency Agent):** two more details drifted.
> (1) Redis is `redis:7` (`docker-compose.yaml:58`), not `redis:7-alpine`.
> (2) `docker-deploy` is only a `.PHONY` name (`Makefile:2`) with no recipe —
> the working target is `deploy` (`Makefile:26-35`), which runs `git pull`,
> builds the image, pulls `postgres redis react-build`, runs `migrate
> react-build` fail-fast, then brings the long-running services up with
> `--scale worker=2`; `docker-up` (`Makefile:100-101`) is the 4-worker
> no-rebuild path.

> **Consistency fix (2026-09-18, Consistency Agent):** Mirrored body links into `related:` frontmatter.

## References

- Related: [2026-07-07-project-deploy-script](/archive/2026-07-07-project-deploy-script.md), [2026-08-18-compose-anchors-refactor](/pages/2026-08-18-compose-anchors-refactor.md), [2026-08-17-docker-setup-review](/pages/2026-08-17-docker-setup-review.md), [2026-11-25-mnt-323-worker-generation-swap](/pages/2026-11-25-mnt-323-worker-generation-swap.md)
- External: [MNT-164](https://linear.app/mnt/issue/MNT-164)

> **Consistency note (2026-11-11, Consistency Agent):** Several compose facts drifted: the database image is `postgres:18` (**not** `postgres:18-alpine`) and Redis is `redis:7` (`docker-compose.yaml:48`, `:68`); the volumes are `demetra_postgres_data`, `demetra_redis_data` and `demetra_app_data` — there is no `demetra_react_dist`; `DB_HOST` is `postgres`, not `db`; the api service publishes `8001:8001` on all interfaces (`:108`) instead of a loopback mapping; and `worker.deploy.replicas` is **2** (`:117`, `make deploy` scales 2, `make docker-up` scales 4). The `docker-deploy` Makefile target named above is only a `.PHONY` entry with no recipe — the working targets are `deploy` (`Makefile:26-33`) and `docker-up` (`Makefile:100-101`).

> **Consistency note (2026-11-24, Consistency Agent):** the worker-count claims in the three notes above are now stale. Commit `1a53faf` (2026-11-14, "Upscale workers, templates, minor fixes") aligned every path: `worker.deploy.replicas` is **4** (`docker-compose.yaml:125`), `make deploy` runs `--scale worker=4` (`Makefile:34`) and `make docker-up` runs `--scale worker=4` (`Makefile:129`). The image tags in the 2026-10-26/2026-11-11 notes are still right (`postgres:18`, `redis:7`).

> **Consistency note (2026-11-27, Consistency Agent):** [2026-11-25-mnt-323-worker-generation-swap](/pages/2026-11-25-mnt-323-worker-generation-swap.md) replaced the single `worker` service and `--scale worker=4` invocations with two Compose generations (`worker-blue` and `worker-green`, each `deploy.replicas: 4` via `x-demetra-worker`), swapped by `make worker-swap` (`Makefile:35, 47`) and bootstrapped by `make worker-bootstrap` (`Makefile:151`), plus a `demetra_deployer_data` volume for the `deployer` service.

> **Consistency note (2026-12-11, Consistency Agent):** the blue/green generations above were replaced on 2026-12-02 by a single-node Docker Swarm stack (`docker-stack.yaml` for the app, `docker-stack-deployer.yaml` for the privileged deploy worker) with a native rolling update; see [Swarm rolling updates replace the Compose blue/green worker swap](/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md). This page's Compose stack remains the local-development and `make docker-test` path; production no longer deploys it.
