SHELL := /bin/bash
.PHONY: deploy deploy-steps deploy-major deploy-major-steps bootstrap-lock-infra bootstrap-fresh-host check-no-compose-project stack-infra-steps stack-deploy-steps wait-for-consumers-stopped wait-for-postgres wait-for-redis wait-for-api one-shots-steps react-build-steps deployer-stack-steps deploy-ui deploy-ui-steps react docker-test docker-up docker-down docker-logs docker-ps docker-migrate docker-clean docker-build docs check check-compose check-stack check-migrations

# Production runs on a single-node Docker Swarm. `docker-compose.yaml` stays for
# local development and `make docker-test`; `docker-stack.yaml` and
# `docker-stack-deployer.yaml` are the production stacks.
#
# The image tag is per commit: Swarm compares service specs, not image contents,
# so re-deploying a static `:latest` tag would leave every task untouched.
# The host checkout is interpolated because Swarm bind mounts must be absolute.
export DEPLOY_HOST_CHECKOUT ?= $(CURDIR)
STACK_NAME := demetra
DEPLOYER_STACK_NAME := demetra-deployer
STACK_NETWORK := $(STACK_NAME)_default
DEPLOY_IMAGE := mantiby/demetra:latest
DEPLOY_ENV_FILE := .env.docker
REACT_IMAGE := oven/bun:1
REACT_API_URL := https://demetra.manti.by
BOOTSTRAP_LOCK_FILE ?= /tmp/demetra-swarm-bootstrap.lock
# Keep the worker's stop grace at the queue job timeout, or a rolling update
# force-kills a workflow RQ is still draining. The daemon derives the same sum
# from SUBPROCESS_TIMEOUT plus the stop-grace budget; Make cannot source
# `.env.docker` (values may contain spaces), so it reads the numeric timeout
# and the budget out of it and adds them. Values are trimmed and validated like
# Python's env_get_int: the stop-grace budget must be positive, and an invalid
# or zero value falls back to its default.
WORKER_STOP_GRACE_SECONDS := $(shell seconds=$$(awk -F= '/^WORKER_STOP_GRACE_SECONDS=/ { v=$$2; gsub(/^[[:space:]]+|[[:space:]]+$$/, "", v); if (v ~ /^\+?[0-9]+$$/ && v + 0 > 0) n = v + 0 } END { print (n ? n : 60) }' .env.docker 2>/dev/null); echo "$${seconds:-60}")
WORKFLOW_TIMEOUT_SECONDS := $(shell timeout=$$(awk -F= '/^SUBPROCESS_TIMEOUT=/ { v=$$2; gsub(/^[[:space:]]+|[[:space:]]+$$/, "", v); if (v ~ /^\+?[0-9]+$$/) { n = v + 0; set = 1 } } END { print (set ? n : 14400) }' .env.docker 2>/dev/null); echo "$${timeout:-14400}")
WORKER_STOP_GRACE_PERIOD ?= $(shell echo $(WORKFLOW_TIMEOUT_SECONDS) | awk -v margin=$(WORKER_STOP_GRACE_SECONDS) '{print $$1 + margin "s"}')
export WORKER_STOP_GRACE_PERIOD
APP_REPLICAS ?= 1
WORKER_REPLICAS ?= 4
UPDATE_PARALLELISM ?= 1
UPDATE_ORDER ?= start-first
BUILD_IMAGE := docker build --platform linux/amd64 --tag $(DEPLOY_IMAGE) --tag mantiby/demetra:$$(git rev-parse HEAD) --label org.opencontainers.image.revision=$$(git rev-parse HEAD) .

run-demetra:
	uv run main.py --project-name demetra --no-auto


# Patch deploy, the same sequence the deploy daemon runs. Migrations run before
# the stack update: they are the expand half of an expand/contract change, so
# the new code always finds the schema it expects. The workers roll one replica
# at a time (`deploy.update_config`), so a running workflow is drained within
# the stop grace period. Anything that is not backward compatible is
# `make deploy-major`.
deploy:
	uv run python -m demetra.deploy_lock -- $(MAKE) deploy-steps

deploy-steps:
	git pull --ff-only
	$(BUILD_IMAGE)
	$(MAKE) wait-for-postgres
	$(MAKE) one-shots-steps
	$(MAKE) stack-deploy-steps
	$(MAKE) react-build-steps
	$(MAKE) deployer-stack-steps
	sudo service nginx reload


# Manual major update: recreate every app task at once instead of rolling, for
# changes a patch deploy cannot express (a contract migration, a breaking
# dependency, a manual data fix). On a fresh Swarm host where the stack does
# not exist yet, `bootstrap-lock-infra` serializes creation of the overlay
# network and Redis via a host lockfile before `demetra.deploy_lock` acquires
# the mandatory Redis deploy lock. Inside `deploy-major-steps`, application
# consumers stay stopped while migrations run against Postgres, and the new
# application tasks start only after migration completes.
deploy-major:
	$(MAKE) bootstrap-lock-infra
	uv run python -m demetra.deploy_lock -- $(MAKE) deploy-major-steps

deploy-major-steps:
	$(MAKE) check-no-compose-project
	git pull --ff-only
	$(BUILD_IMAGE)
	$(MAKE) stack-infra-steps
	$(MAKE) wait-for-postgres
	$(MAKE) one-shots-steps
	$(MAKE) stack-deploy-steps UPDATE_PARALLELISM=0 UPDATE_ORDER=stop-first
	$(MAKE) react-build-steps
	$(MAKE) deployer-stack-steps
	sudo service nginx reload


# Bootstrap only on a fresh Swarm host where no services in the stack exist yet.
# Once the stack exists, this target is a no-op so `demetra.deploy_lock` keeps
# Redis locking mandatory and fails closed if Redis is unreachable or held.
bootstrap-lock-infra:
	@set -euo pipefail; \
	services="$$(docker service ls -q --filter label=com.docker.stack.namespace=$(STACK_NAME))"; \
	if [ -n "$$services" ]; then \
		exit 0; \
	fi; \
	uv run python -c 'import fcntl, subprocess, sys; lock = open(sys.argv[1], "w"); fcntl.flock(lock, fcntl.LOCK_EX); sys.exit(subprocess.call(sys.argv[2:]))' \
		"$(BOOTSTRAP_LOCK_FILE)" $(MAKE) bootstrap-fresh-host

bootstrap-fresh-host:
	@set -euo pipefail; \
	services="$$(docker service ls -q --filter label=com.docker.stack.namespace=$(STACK_NAME))"; \
	if [ -n "$$services" ]; then \
		$(MAKE) wait-for-redis; \
		exit 0; \
	fi; \
	$(MAKE) check-no-compose-project; \
	$(MAKE) stack-infra-steps; \
	$(MAKE) wait-for-redis


# The first Swarm deploy replaces the old Compose project. Both publish the same
# ports, so the stack's services would fail to bind while the Compose containers
# are still up. Fail with an actionable message instead.
check-no-compose-project:
	@set -euo pipefail; \
	if [ -n "$$(docker ps -q --filter label=com.docker.compose.project=$(STACK_NAME))" ]; then \
		echo "the old Compose project is still running; run 'make docker-down' first" >&2; \
		exit 1; \
	fi


# Deploy only infrastructure (`postgres`, `redis`, overlay network and volumes)
# with all application consumer services scaled to 0, and wait until any running
# consumer containers have stopped before migrations run.
stack-infra-steps:
	set -o pipefail; DEPLOY_APP_REPLICAS=0 DEPLOY_WORKER_REPLICAS=0 DEPLOY_UPDATE_PARALLELISM=0 DEPLOY_UPDATE_ORDER=stop-first \
		DEMETRA_IMAGE=$(DEPLOY_IMAGE) docker stack config -c docker-stack.yaml \
		| docker stack deploy -c - --resolve-image never --prune $(STACK_NAME)
	$(MAKE) wait-for-consumers-stopped


# Render the stack file (expanding `env_file` and variables, which
# `docker stack deploy` does not do), apply it, and verify the API finishes its
# rollout on the requested commit without rolling back.
stack-deploy-steps:
	set -o pipefail; DEPLOY_APP_REPLICAS=$(APP_REPLICAS) DEPLOY_WORKER_REPLICAS=$(WORKER_REPLICAS) \
		DEPLOY_UPDATE_PARALLELISM=$(UPDATE_PARALLELISM) DEPLOY_UPDATE_ORDER=$(UPDATE_ORDER) \
		DEMETRA_IMAGE=mantiby/demetra:$$(git rev-parse HEAD) docker stack config -c docker-stack.yaml \
		| docker stack deploy -c - --resolve-image never --prune $(STACK_NAME)
	$(MAKE) wait-for-api


# `listener` is no longer in the stack (its polls run in `watcher`), but it
# stays in the list so the first major update after the merge also waits for
# the task `--prune` is retiring before the migration runs.
wait-for-consumers-stopped:
	@set -euo pipefail; \
	grace_seconds="$${WORKER_STOP_GRACE_PERIOD%s}"; \
	deadline=$$(( $$(date +%s) + $${grace_seconds:-14460} + 30 )); \
	while true; do \
		running=""; \
		for service in api worker watcher listener rq-dashboard; do \
			running="$$running$$(docker ps -q --filter label=com.docker.swarm.service.name=$(STACK_NAME)_$$service)"; \
		done; \
		if [ -z "$$running" ]; then \
			exit 0; \
		fi; \
		if [ "$$(date +%s)" -ge "$$deadline" ]; then \
			echo "application services did not stop before migration" >&2; \
			exit 1; \
		fi; \
		sleep 2; \
	done


# Wait for a healthy postgres task before the migration one-shot needs it. A
# running container is not enough: it may still be starting its listener.
wait-for-postgres:
	@set -euo pipefail; \
	for attempt in $$(seq 1 90); do \
		if [ -n "$$(docker ps -q --filter health=healthy --filter label=com.docker.swarm.service.name=$(STACK_NAME)_postgres)" ]; then \
			exit 0; \
		fi; \
		sleep 2; \
	done; \
	echo "postgres did not start" >&2; \
	exit 1


wait-for-redis:
	@set -euo pipefail; \
	for attempt in $$(seq 1 60); do \
		if [ -n "$$(docker ps -q --filter health=healthy --filter label=com.docker.swarm.service.name=$(STACK_NAME)_redis)" ]; then \
			exit 0; \
		fi; \
		sleep 2; \
	done; \
	echo "redis did not start" >&2; \
	exit 1


# Bounded API convergence check: wait for the Swarm rollout of `demetra_api` to
# complete on HEAD and fail fast if Swarm rolls back or pauses. Draining worker
# tasks are intentionally not awaited here.
wait-for-api:
	@set -euo pipefail; \
	sha="$$(git rev-parse HEAD)"; \
	for attempt in $$(seq 1 60); do \
		state="$$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{else}}none{{end}}' $(STACK_NAME)_api)"; \
		case "$$state" in \
			paused|rollback_started|rollback_paused|rollback_completed) \
				echo "api rollout failed with state $$state" >&2; \
				exit 1; \
				;; \
			completed|none) \
				containers="$$(docker ps -q --filter label=com.docker.swarm.service.name=$(STACK_NAME)_api)"; \
				if [ -n "$$containers" ]; then \
					revisions="$$(docker inspect --format '{{if .Config.Labels}}{{with index .Config.Labels "org.opencontainers.image.revision"}}{{.}}{{else}}<no value>{{end}}{{else}}<no value>{{end}}' $$containers)"; \
					if [ -n "$$revisions" ] && [ -z "$$(printf '%s\n' "$$revisions" | awk -v sha="$$sha" '$$0 != sha { print }')" ]; then \
						exit 0; \
					fi; \
				fi; \
				;; \
		esac; \
		sleep 5; \
	done; \
	echo "api did not converge on $$sha" >&2; \
	exit 1


# One-shot jobs, run on the stack's overlay network so they resolve postgres
# and redis by service name.
one-shots-steps:
	docker run --rm --network $(STACK_NETWORK) --env-file $(DEPLOY_ENV_FILE) \
		--volume $(CURDIR):/srv/demetra/src mantiby/demetra:$$(git rev-parse HEAD) alembic upgrade head

react-build-steps:
	docker run --rm --workdir /srv/demetra/src --volume $(CURDIR)/react:/srv/demetra/src \
		--env VITE_API_URL=$(REACT_API_URL) $(REACT_IMAGE) sh -c "bun install --frozen-lockfile && bun run build"


# The deploy daemon lives in its own stack so updating the app never kills it.
deployer-stack-steps:
	set -o pipefail; DEMETRA_IMAGE=mantiby/demetra:$$(git rev-parse HEAD) docker stack config -c docker-stack-deployer.yaml \
		| docker stack deploy -c - --resolve-image never $(DEPLOYER_STACK_NAME)


# Frontend-only deploy: rebuild the React bundle and reload nginx. The image,
# the migrations and the long-running services are left alone, so a UI change
# ships without restarting the API or interrupting the running workflows.
deploy-ui:
	uv run python -m demetra.deploy_lock -- $(MAKE) deploy-ui-steps

deploy-ui-steps:
	git pull --ff-only
	$(MAKE) react-build-steps
	sudo service nginx reload


check:
	git add .
	uv run ty check
	uv run pre-commit run

install:
	uv sync --all-extras --dev

update:
	uu
	uv sync --all-extras --dev
	uv run pre-commit autoupdate

test:
	uv run pytest tests/

test-slow:
	uv run pytest tests/ --durations=10

test-cov:
	uv run pytest tests/ --cov=demetra --cov-report=term-missing --cov-report=html --cov-fail-under=65

docs:
	uv run pdoc --output-directory docs demetra

migrate:
	uv run alembic upgrade head

check-migrations:
	uv run alembic -x url=sqlite:///:memory: upgrade head

check-compose:
	docker compose --env-file .env.docker config -q

check-stack:
	DEMETRA_IMAGE=$(DEPLOY_IMAGE) docker stack config -c docker-stack.yaml >/dev/null
	DEMETRA_IMAGE=$(DEPLOY_IMAGE) docker stack config -c docker-stack-deployer.yaml >/dev/null

ci: install check check-migrations test react-build react-test


uvicorn:
	uv run uvicorn demetra.app:app --host 0.0.0.0 --port 8081 --workers 4

fastapi:
	uv run fastapi dev demetra/app.py --host 0.0.0.0 --port 8081

mcp:
	uv run python -m demetra.mcp_server

worker:
	uv run rq worker

watcher:
	uv run -m demetra.watcher

react:
	cd react && bun run dev --host

react-install:
	cd react && bun install

react-build:
	cd react && bun run build

react-test:
	cd react && bun run test


docker-build:
	docker build --platform linux/amd64 -t mantiby/demetra:latest .

docker-test:
	docker compose --file docker-compose.test.yaml run --rm tests; \
	status=$$?; \
	docker compose --file docker-compose.test.yaml down --volumes --remove-orphans; \
	exit $$status

# Local development stack. Production runs on a single-node Swarm and is
# deployed with `make deploy`; this target only drives `docker-compose.yaml`.
# The deploy worker is left out: it runs the deploy cycles for the production
# Swarm stacks and is started from `docker-stack-deployer.yaml`, so running it
# here would roll a `demetra` stack from the local checkout. The watcher still
# enqueues at most one deploy cycle, which waits unconsumed. `--remove-orphans`
# drops containers of retired services (`listener`, `deployer`, the blue/green
# worker generations).
docker-up:
	docker compose --env-file .env.docker up --detach --remove-orphans api worker watcher rq-dashboard

docker-down:
	docker compose --env-file .env.docker down

docker-logs:
	docker compose --env-file .env.docker logs -f

docker-ps:
	docker compose --env-file .env.docker ps

docker-migrate:
	docker compose --env-file .env.docker run --rm migrate

docker-clean:
	docker compose --env-file .env.docker down -v --remove-orphans


gh-use-manti:
	git config user.name "$(MANTI_GIT_NAME)"
	git config user.email "$(MANTI_GIT_EMAIL)"
	git config user.signingkey "$(MANTI_SIGNIN_KEY_ID)"
	gh auth login

gh-use-demetra:
	git config user.name "$(DEMETRA_GIT_NAME)"
	git config user.email "$(DEMETRA_GIT_EMAIL)"
	git config user.signingkey "$(DEMETRA_SIGNIN_KEY_ID)"
	gh auth login
