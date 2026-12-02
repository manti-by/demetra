SHELL := /bin/bash
.PHONY: deploy deploy-steps deploy-major deploy-major-steps check-no-compose-project stack-deploy-steps wait-for-postgres one-shots-steps react-build-steps deployer-stack-steps deploy-ui deploy-ui-steps react docker-test docker-up docker-down docker-logs docker-ps docker-migrate docker-clean docker-build docs check check-compose check-stack check-migrations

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
# Keep the worker's stop grace above the queue job timeout, or a rolling update
# force-kills a workflow RQ is still draining. The daemon derives the same value
# from SUBPROCESS_TIMEOUT; Make cannot source `.env.docker` (values may contain
# spaces), so it only reads the numeric timeout out of it and adds the margin.
WORKER_STOP_GRACE_MARGIN := 60
WORKER_STOP_GRACE_PERIOD ?= $(shell timeout=$$(sed -n 's/^SUBPROCESS_TIMEOUT=\([0-9]\+\)[[:space:]]*$$/\1/p' .env.docker 2>/dev/null | tail -1); echo "$${timeout:-14400}" | awk -v margin=$(WORKER_STOP_GRACE_MARGIN) '{print $$1 + margin "s"}')
export WORKER_STOP_GRACE_PERIOD
UPDATE_PARALLELISM ?= 1
UPDATE_ORDER ?= start-first
BUILD_IMAGE := docker build --platform linux/amd64 --tag $(DEPLOY_IMAGE) --tag mantiby/demetra:$$(git rev-parse HEAD) --label org.opencontainers.image.revision=$$(git rev-parse HEAD) .

run-demetra:
	uv run main.py --project-name demetra --no-auto

run-demetra-auto:
	uv run main.py --project-name demetra --auto --plan-loop

run-odin:
	uv run main.py --project-name odin --no-auto

run-odin-auto:
	uv run main.py --project-name odin --auto --plan-loop

run-coruscant:
	uv run main.py --project-name coruscant --no-auto

run-coruscant-auto:
	uv run main.py --project-name coruscant --auto --plan-loop

run-mgallery-auto:
	uv run main.py --project-name mgallery --auto --plan-loop


# Patch deploy, the same sequence the deploy daemon runs. Migrations run before
# the stack update: they are the expand half of an expand/contract change, so
# the new code always finds the schema it expects. The workers roll one replica
# at a time (`deploy.update_config`), so a running workflow is drained instead
# of killed. Anything that is not backward compatible is `make deploy-major`.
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
# dependency, a manual data fix). A brief outage is expected. The stack is
# applied before the migration here because a fresh host has no overlay network
# yet, so the one-shots can only reach postgres once the stack created it.
deploy-major:
	uv run python -m demetra.deploy_lock -- $(MAKE) deploy-major-steps

deploy-major-steps:
	$(MAKE) check-no-compose-project
	git pull --ff-only
	$(BUILD_IMAGE)
	$(MAKE) stack-deploy-steps UPDATE_PARALLELISM=0 UPDATE_ORDER=stop-first
	$(MAKE) wait-for-postgres
	$(MAKE) one-shots-steps
	$(MAKE) react-build-steps
	$(MAKE) deployer-stack-steps
	sudo service nginx reload


# The first Swarm deploy replaces the old Compose project. Both publish the same
# ports, so the stack's services would fail to bind while the Compose containers
# are still up. Fail with an actionable message instead.
check-no-compose-project:
	@if [ -n "$$(docker ps -q --filter label=com.docker.compose.project=$(STACK_NAME))" ]; then \
		echo "the old Compose project is still running; run 'make docker-down' first" >&2; \
		exit 1; \
	fi


# Render the stack file (expanding `env_file` and variables, which
# `docker stack deploy` does not do) and apply it. `--prune` retires services
# dropped from the file. The update mode is interpolated so the same file can
# roll a patch or replace everything at once for a major upgrade.
stack-deploy-steps:
	DEPLOY_UPDATE_PARALLELISM=$(UPDATE_PARALLELISM) DEPLOY_UPDATE_ORDER=$(UPDATE_ORDER) \
		DEMETRA_IMAGE=mantiby/demetra:$$(git rev-parse HEAD) docker stack config -c docker-stack.yaml \
		| docker stack deploy -c - --resolve-image never --prune $(STACK_NAME)


# Wait for a healthy postgres task before the migration one-shot needs it. A
# running container is not enough: it may still be starting its listener.
wait-for-postgres:
	@for attempt in $$(seq 1 90); do \
		if [ -n "$$(docker ps -q --filter health=healthy --filter label=com.docker.swarm.service.name=$(STACK_NAME)_postgres)" ]; then \
			exit 0; \
		fi; \
		sleep 2; \
	done; \
	echo "postgres did not start" >&2; \
	exit 1


# One-shot jobs, run on the stack's overlay network so they resolve postgres
# and redis by service name.
one-shots-steps:
	docker run --rm --network $(STACK_NETWORK) --env-file $(DEPLOY_ENV_FILE) \
		--volume $(CURDIR):/srv/demetra/src $(DEPLOY_IMAGE) alembic upgrade head

react-build-steps:
	docker run --rm --workdir /srv/demetra/src --volume $(CURDIR)/react:/srv/demetra/src \
		--env VITE_API_URL=$(REACT_API_URL) $(REACT_IMAGE) sh -c "bun install --frozen-lockfile && bun run build"


# The deploy daemon lives in its own stack so updating the app never kills it.
deployer-stack-steps:
	DEMETRA_IMAGE=mantiby/demetra:$$(git rev-parse HEAD) docker stack config -c docker-stack-deployer.yaml \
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

deployer:
	uv run -m demetra.deployer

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
# The deploy daemon is left out: it now drives the production Swarm stacks and
# is started from `docker-stack-deployer.yaml`, so running it here would roll a
# `demetra` stack from the local checkout.
docker-up:
	docker compose --env-file .env.docker up --detach api worker watcher listener rq-dashboard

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
