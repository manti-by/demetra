---
title: 'MNT-316: One universal watcher for the Linear, GitHub and deploy sources'
generated: {by: demetra, at: '2026-12-01T00:00:00Z'}
description: Records merging the watcher, listener and deploy daemons into one universal watcher driven by a source registry, moving the deploy cycle onto a dedicated privileged RQ queue, fixing the line-limited notification read, and adding the merged session step; 1994 tests pass.
type: implementation
status: stable
session_id: ses_dcdf27c94ffewFVMjK6vKub1vr
services: [watcher.py, worker.py, library/models, daemons/registry, daemons/status, daemons/listener, daemons/watcher, daemons/deployer, persistence/queue, persistence/database, linear/tasks, queries, runtime/utils, runtime/subprocess, settings, docker-compose, Makefile, .env.docker, AGENTS, README, tests]
branch: mnt-316-merge-the-watcher-listener-and-deploy-daemon-into-one-watcher
tickets: [MNT-316]
tags: [wiki, infrastructure, refactor, daemon, deploy, rq, notifications, linear, backend, feature]
related: [2026-09-14-listener-readline-limit-crash.md, 2026-11-14-mnt-315-auto-deploy-on-master-commits.md, 2026-11-25-mnt-323-worker-generation-swap.md, 2026-08-10-docker-compose-deploy.md, 2026-09-28-compose-langsmith-host-env.md, 2026-11-25-deploy-deadlock-container-cleanup.md, 2026-12-02-swarm-rolling-deploy-replaces-blue-green.md]
---

# MNT-316: One universal watcher for the Linear, GitHub and deploy sources

## TL;DR

`demetra/watcher.py` is now the only daemon: it runs one loop over a source registry and schedules the Linear TODO watcher, the GitHub notification listener, a new Linear Done status listener and the deploy source, each at its own interval. Every source only reads its input and enqueues work — the deploy cycle runs as an RQ job on a dedicated `deploy` queue consumed by a privileged `deploy-worker`, never inside the loop. The notification defect is fixed at the root by replacing the line-limited `readline()` stream reader with a chunked one, and a ticket that reaches Linear's Done state now marks its session with the new `merged` step.

## Overview

The three daemons had the same shape and runtime: an `asyncio` loop, a poll interval, a failure guard and a dispatch into RQ or Linear. MNT-316 replaced the three entrypoints with one and kept every per-source behaviour:

- Linear TODO → `poll_todo_issues` → `process_tasks` → `enqueue_workflow` (unchanged contract).
- GitHub notifications → `poll_notifications` → merge / rebase / fix-review-findings / CodeRabbit-comments enqueues (unchanged contract, same attempt budget and mark-read rules).
- Linear Done → `poll_done_issues` → `mark_sessions_merged` (new).
- Deploy → `enqueue_deploy_cycle` → a `run_deploy_cycle` job on the `deploy` queue (unchanged cycle).

**Files:** `demetra/watcher.py`, `demetra/services/daemons/registry.py`, `demetra/services/daemons/status.py`

## Plan coverage

Every numbered step of the MNT-316 build plan, with the change that implements it:

1. Add "merged" status — `demetra/library/models.py` (`"merged"` in `StepType`), `react/src/components/SessionList.tsx` (`COMPLETED_STEPS`), `react/src/components/SessionStateFlow.tsx` (GitHub flow node ends on `merged`).
2. Fix notification read defect — `demetra/services/runtime/utils.py` (`iter_stream_lines`, chunked `live_stream`/`log_stream`), `demetra/services/runtime/subprocess.py` (docstring), regression test in `tests/test_utils.py`.
3. Create status listener — `demetra/services/daemons/status.py` (`get_done_issues`, `mark_sessions_merged`, `poll_done_issues`), `demetra/services/persistence/database.py` (`get_session_steps`), `demetra/services/linear/tasks.py` (`get_issues_by_state`).
4. Build source registry — `demetra/services/daemons/registry.py` (`DaemonSource`, `build_sources`), `demetra/services/daemons/watcher.py` (`poll_todo_issues`), `demetra/services/daemons/listener.py` (`poll_notifications`).
5. Rewrite watcher entrypoint — `demetra/watcher.py` (single loop over the registry), and the removed `demetra/listener.py` / `demetra/deployer.py` entrypoints.
6. Update deployer — `demetra/services/daemons/deployer.py` (`is_deploy_cycle_pending`, `enqueue_deploy_cycle`, `DEPLOY_SERVICE = "deploy-worker"`).
7. Container changes — `docker-compose.yaml` (merged `watcher`, new `deploy-worker`), `Makefile`, `demetra/settings.py` (`compose_services`), `.env.docker.example`.
8. Queue changes — `demetra/services/persistence/queue.py` (`DEPLOY_QUEUE_NAME`, `deploy_queue`), `demetra/worker.py` (`--queues`, `parse_queues`).
9. Update documentation — `AGENTS.md` and `README.md` (entrypoint, compose and make-deploy bullets) plus `.env.docker.example` (daemon/deploy env comments), this page and its `wiki/INDEX.md` entry.
10. Testing — new `tests/test_daemon_registry.py` and `tests/test_status_listener.py` (both below in this diff), and updated `tests/test_listener.py`, `tests/test_deployer.py`, `tests/test_docker_compose.py`, `tests/test_entrypoints.py`, `tests/test_queue.py`, `tests/test_utils.py`, `tests/conftest.py`, `react/src/components/SessionStateFlow.test.tsx`. `uv run pytest tests/` reports 1975 passed.

## Step 1 — Source registry and one loop

**File:** `demetra/services/daemons/registry.py`

```python
@dataclass(frozen=True)
class DaemonSource:
    name: str
    interval: int
    poll: Callable[[], Awaitable[None]]

def build_sources() -> list[DaemonSource]:
    return [
        DaemonSource(name="linear_todo", interval=WATCHER_POLL_INTERVAL, poll=poll_todo_issues),
        DaemonSource(name="linear_done", interval=WATCHER_POLL_INTERVAL, poll=poll_done_issues),
        DaemonSource(name="github_notifications", interval=LISTENER_POLL_INTERVAL, poll=poll_notifications),
        DaemonSource(name="deploy", interval=DEPLOY["poll_interval"], poll=enqueue_deploy_cycle),
    ]
```

**File:** `demetra/watcher.py` — one loop, one `next_due` per source, and a per-source `OSError` / `CancelledError` (re-raised) / `Exception` guard. A source that raises is logged and rescheduled, so one broken source no longer takes the others down — something the three separate processes had for free and the merge had to preserve.

Interval values were not changed: `WATCHER_POLL_INTERVAL` (60) covers the TODO and Done sources, `LISTENER_POLL_INTERVAL` (60) the notifications, `DEPLOY["poll_interval"]` (60) the deploy.

## Step 2 — Deploy runs as an RQ job on a dedicated queue

**File:** `demetra/services/daemons/deployer.py`

```python
async def enqueue_deploy_cycle() -> None:
    if is_deploy_cycle_pending():
        return
    deploy_queue.enqueue(run_deploy_cycle, job_timeout=deploy_lock_timeout(checkout_path=DEPLOY["host_checkout"]))
```

The poll only checks whether a cycle is already queued or running (`is_deploy_cycle_pending` reads the queue and the started-job registry, ignoring started entries whose heartbeat expiry has passed so a teammate's killed worker cannot keep the source idle) and otherwise hands the work over, so cycles never stack and the queue cannot grow while the deploy worker is down. It no longer reads `origin/master` itself: the cycle re-reads the remote commit, and keeping the read in the cycle preserves the previous cadence of one maintenance pass per poll. An earlier draft keyed the job id by the commit, but that pinned the id in RQ's result/failed registries and would have blocked a later cycle for the same commit.

The job timeout is the deploy-lock budget (`deploy_lock_timeout`), not the shared `SUBPROCESS_TIMEOUT`: the cycle holds the Redis deploy lock for its whole run, so a job killed earlier would abandon that lock until its TTL lapsed. Sizing both from one number means the job can neither outlive its lock nor be killed while a step is legitimately still running.

**File:** `demetra/services/persistence/queue.py` — `DEPLOY_QUEUE_NAME = "deploy"` and `deploy_queue`. The queue deliberately does not inherit `SUBPROCESS_TIMEOUT`; the cycle sets its own lock-aligned `job_timeout`, and the queue default only guards a caller that forgets it.

**File:** `demetra/worker.py` — the worker takes `--queues` (default `default`); the privileged `deploy-worker` runs `python -m demetra.worker --queues deploy`. A `deploy` job therefore never lands on an unprivileged worker.

## Step 3 — The deploy cycle gets a privileged worker; the daemon stays unprivileged

The deploy cycle needs the Docker socket, `SYS_ADMIN` and the host checkout, which only the old `deployer` service had. That privilege is confined to a separate `deploy-worker` container (`python -m demetra.worker --queues deploy`) built from the old deployer's configuration: root, `pid: host`, `SYS_ADMIN`, the Docker socket, the host checkout, `demetra_deployer_data` and the key mounts the deploy's `git pull`/`gh api` need. The merged `watcher` keeps the plain app-container shape it always had — no root, no host pid, no capabilities, no Docker socket, no host checkout, no deploy state and no git/ssh credentials; it mounts only its code, the `gh` login it polls notifications with and the log directory. Parsing untrusted GitHub notification JSON therefore stays inside an unprivileged container. The `listener` and `deployer` services are gone.

**File:** `demetra/services/daemons/deployer.py` — the self-recreate helper is retargeted from the removed `deployer` service to `deploy-worker` (`DEPLOY_SERVICE`), because the settled `compose_services` `up` step recreates `watcher` but never the container that ran the deploy.

**Files:** `demetra/settings.py` (`compose_services` → `("api", "watcher", "rq-dashboard")`), `docker-compose.yaml`, `Makefile`

## Step 4 — The notification read defect, fixed at the root

The earlier fix switched `get_notifications` and `fetch_subject_body` to `run_command_to_file`, so their stdout no longer went through `asyncio.StreamReader.readline()`. Every other read still did: `live_stream` and `log_stream` consumed their stream line by line, and a single line past the reader limit raised `ValueError: Separator is not found, and chunk exceed the limit`, which aborted the whole poll and dropped the notification.

**File:** `demetra/services/runtime/utils.py`

```python
async def iter_stream_lines(stream, chunk_size=STREAM_READ_CHUNK) -> AsyncIterator[bytes]:
    fragments: list[bytes] = []
    while chunk := await stream.read(chunk_size):
        start = 0
        while (index := chunk.find(b"\n", start)) != -1:
            fragments.append(chunk[start : index + 1])
            yield b"".join(fragments)
            fragments.clear()
            start = index + 1
        if start < len(chunk):
            fragments.append(chunk[start:])
    if fragments:
        yield b"".join(fragments)
```

Both helpers now iterate that generator. Reading in fixed-size chunks removes the per-line ceiling for *every* caller — the GitHub notifications payload, the CodeRabbit GraphQL payload and the deployer's `gh api --paginate --slurp` CI payload — while keeping each yielded line's trailing newline and the final unterminated line, so `run_command`'s joined output is unchanged.

## Step 5 — The Done status listener and the `merged` step

**File:** `demetra/library/models.py` — `"merged"` added to `StepType`; `demetra/api/sessions.py` derives `VALID_STEPS` from `get_args(StepType)`, so the session filter accepts it with no further change.

**File:** `demetra/services/linear/tasks.py` — `get_todo_issues` was extracted into `get_issues_by_state(state_name, project_name=None, *, user_id=None)` and now delegates with `"todo"`, so the Done source reuses the same project/label filtering and task building instead of duplicating it.

**File:** `demetra/queries/get_all_issues.gql` — the shared query now asks for `orderBy: updatedAt`. Done is terminal and accumulates every merged ticket, so an unordered `first: 100` page would eventually hold only older issues and the listener would silently stop seeing the ticket that just moved; ordering by update time keeps the freshest closures on the page.

**File:** `demetra/services/daemons/status.py` — `get_done_issue_ids()` reads only the ids of the `done` state through `get_issue_ids_by_state` (`demetra/queries/get_issue_ids.gql`, no description or comments); `mark_sessions_merged()` loads every session step in one query (`get_session_steps`, new in `demetra/services/persistence/database.py`) and only promotes a session that opened its pull request (`MERGED_FROM_STEPS`: `completed`). A session left at `wiki` or `push` stopped before PR creation, and one parked in `failed` or `awaiting_input` keeps its step, so a human closing the ticket cannot rewrite either into a success. `update_session_step_with_history(..., from_steps=MERGED_FROM_STEPS)` re-checks the step in the `UPDATE`'s `WHERE` and writes the step plus a fresh history row inside `get_transaction` (the engine is `AUTOCOMMIT`), so a step moved after it was read is never overwritten and a re-run that merges again gets its own `merged` row.

## Review fixes

Seven review findings on PR #179 were addressed after the initial implementation:

- **Done poll cost** — `get_issue_ids_by_state` walks every page with a cursor, but a module-level `DonePollCursor` (`demetra/library/models.py`) narrows each poll after the first successful one to `updatedAt >= last poll start - DONE_POLL_OVERLAP` (5 min, absorbs clock skew). Moving a ticket to Done updates it, so new closures are still seen; the first poll after a watcher start reads the whole column once and reconciles anything missed while it was down. A failed poll keeps the cursor. The TODO source keeps the single first page of `get_all_issues`.
- **Job timeout covers the pre-lock work** — `deploy_job_timeout()` is `deploy_lock_timeout()` plus `PRE_LOCK_STEP_BUDGET` (`SWAP_STEP_BUDGET` for maintenance + the four remote reads) times `step_timeout`. RQ starts its timer when the job starts, while the lock TTL only starts once the cycle acquires the lock, so the lock budget alone could let RQ kill the job mid-swap and leave the lock held until it expired.
- **Atomic merged transition** — `update_session_step_with_history` writes the step and its `kind='step'` history row in one transaction. `mark_sessions_merged` uses it instead of `update_session_step` + `record_session_step`, so a partial failure can no longer leave a session at `merged` that every later poll skips, with no merge event in its history.
- **Pending-line budget** — `iter_stream_lines` keeps a byte budget for the data buffered between two newlines (`SUBPROCESS_LINE_LIMIT`, separate from `SUBPROCESS_READ_LIMIT`'s per-read size) and raises `StreamLineLimitError` past it; `run_command`, `run_command_to_file` and the workflow supervisor in `demetra/services/daemons/watcher.py` kill and reap the child. A child that writes without a newline can no longer grow the supervising process's memory until the timeout.
- **Sources polled concurrently** — `demetra/watcher.py` runs each source poll in its own `asyncio.Task` instead of awaiting them in turn. A notification poll stuck on a hung `gh` command no longer holds back TODO pickup or deploy scheduling for `SUBPROCESS_TIMEOUT` (four hours by default). A source still polling when it comes due is skipped and rescheduled, so one source never overlaps itself; work is delayed, never lost. The loop cancels in-flight polls on shutdown.
- **Upgrade transition** — the pre-MNT-316 `deployer` runs image-baked code whose `compose up` still names the removed `listener` service, so it can never complete this upgrade by itself; `README.md`/`AGENTS.md` document the one required manual `make deploy` before the revision goes live, which starts `deploy-worker` and removes the retired containers.
- **Legacy container cleanup** — `Makefile` gained `remove-legacy-daemons` (`docker rm --force demetra-listener-1 demetra-deployer-1`, missing containers tolerated) and both upgrade paths (`deploy-steps`, `docker-up`) run it, so an existing stack cannot leave the retired privileged `deployer` polling behind a stopped `watcher`/`deploy-worker`. Draining workers and other orphan containers are left alone.

## Test Results

`uv run pytest tests/` — **1994 passed**. New coverage: `tests/test_daemon_registry.py` (registry contents, per-source intervals, error isolation, cancellation, per-source cadence, concurrent sources and skip-while-running), `tests/test_status_listener.py` (Done poll, merged marking, idempotency, no-session skip, timeline row, atomic transition, query pagination), an oversized-line and pending-line-budget set in `tests/test_utils.py`/`tests/test_subprocess.py`, `TestDeployJobTimeout` plus `TestUpdateSessionStepWithHistory` in `tests/test_database.py`, `TestEnqueueDeployCycle` / `TestIsDeployCyclePending` and `TestDeployQueue` plus `parse_queues` coverage, and rewritten `TestPollNotifications` and compose assertions. `ruff check`, `ruff format --check`, `ty check`, `bandit` and `pre-commit run --all-files` are clean; `docker compose config -q` validates the rewritten stack; `alembic upgrade head` needs no new migration because `sessions.step` is a free-form column.

React: `merged` is treated as a completed step (`SessionList`), ends the GitHub flow node (`SessionStateFlow`, with `historyStepForNode` now preferring the session's own step so a `completed` session still focuses `completed` history), and appears in the StyleGuide variants — `bun run test` 219 passed with the four pre-existing `App.mobile.test.tsx` failures that also fail on master, and `bun run build` (tsc + vite) succeeds.

## Follow-ups

- The `deploy-worker` self-recreate starts a detached helper that stops the container running the current job, so the job can be recorded as failed after the deploy already succeeded. Pre-existing pattern, now visible in the RQ dashboard.
- Only `completed` sessions become `merged`. A research session ends at `researched`, so a research ticket moved to Done keeps that step; revisit if the research flow should record a merge too.

## References

- Related: [2026-09-14-listener-readline-limit-crash](/pages/2026-09-14-listener-readline-limit-crash.md), [2026-11-14-mnt-315-auto-deploy-on-master-commits](/pages/2026-11-14-mnt-315-auto-deploy-on-master-commits.md), [2026-11-25-mnt-323-worker-generation-swap](/pages/2026-11-25-mnt-323-worker-generation-swap.md), [2026-08-10-docker-compose-deploy](/pages/2026-08-10-docker-compose-deploy.md), [2026-09-28-compose-langsmith-host-env](/pages/2026-09-28-compose-langsmith-host-env.md), [2026-11-25-deploy-deadlock-container-cleanup](/pages/2026-11-25-deploy-deadlock-container-cleanup.md)
- External: https://linear.app/mnt/issue/MNT-316/merge-the-watcher-listener-and-deploy-daemon-into-one-watcher

> **Update (2026-12-02):** The Compose `deploy-worker` service and the blue/green worker swap described above were replaced by a single-node Docker Swarm stack (`docker-stack.yaml`, plus `docker-stack-deployer.yaml` for the deploy worker) with a native rolling update. The watcher still enqueues the deploy cycle on the `deploy` queue; the cycle now runs `docker stack config | docker stack deploy` through `demetra/services/daemons/swarm.py` and waits on the `api` image revision instead of the worker generation, and the deploy worker runs in the `demetra-deployer` stack. See [Swarm rolling updates replace the Compose blue/green worker swap](/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md).

> **Update (2026-12-02):** The deploy worker no longer waits for its own replacement after dispatching a `demetra-deployer` stack update. The stack is `stop-first`, so that wait would always be cut short by the SIGTERM that retires the worker running the job; `request_deployer_recreate` now returns with `pending_recreate` still set, and the next cycle, run by the replacement worker, confirms the rollout (`wait_for_revision`, prune, clear the flag). `deploy_job_timeout` budgets one revision wait per recreate step accordingly (`RECREATE_REVISION_WAITS = 1`).

> **Merge note (2026-12-11, wiki-dedup):** a second page for this same implementation, `2026-12-02-mnt-316-merge-watcher-listener-and-deploy-daemon.md` (session `ses_dcda729b1ffej5EQtTMRZQZE9s`), restated steps 1–10 above with the same branch and the same 1994-test result, and was merged into this page; its two unique 2026-12-02 updates above are preserved here, and its `related` entries were unioned into this page's frontmatter. This page survives because its content is the complete and accurate record (the duplicate's Step 7 wrongly called the `watcher` service privileged) and because inbound links (`wiki/HOWTO.md`, the MNT-302 and MNT-336 pages) already point here.
