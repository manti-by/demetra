"""Deploy source — roll the Swarm stack out once origin/master passed CI.

The watcher's deploy poll enqueues one deploy cycle on the dedicated deploy
queue; the cycle itself runs as an RQ job in the privileged deploy worker of the
``demetra-deployer`` stack, never inside the watcher's poll loop.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from redis.exceptions import RedisError
from redis.lock import Lock
from rq.registry import StartedJobRegistry
from rq.utils import current_timestamp

from demetra.library.models import DeployState, DeployStatus
from demetra.services.daemons.deploy_support import default_state_path, load_state, save_state
from demetra.services.daemons.swarm import (
    API_SERVICE,
    DEPLOY_IMAGE,
    DEPLOYER_SERVICE,
    DEPLOYER_STACK_NAME,
    IMAGE_REVISION_LABEL,
    NO_LABEL_VALUE,
    POSTGRES_SERVICE,
    REVISION_WAIT_TIMEOUT,
    WORKER_SERVICE,
    count_service_revisions,
    deploy_stack,
    deployer_update_command,
    get_service_image_revision,
    get_service_update_state,
    image_tag,
    list_revisions,
    migrate_command,
    nginx_reload_command,
    prune_deployer_helpers,
    react_build_command,
    stack_deploy_command,
    wait_for_helper_container,
    wait_for_revision,
    wait_for_service,
)
from demetra.services.persistence.queue import connection, deploy_queue, requeue_abandoned_jobs
from demetra.services.persistence.status_bus import publish_deploy_status
from demetra.services.runtime.subprocess import run_command
from demetra.settings import DEPLOY


logger = logging.getLogger(__name__)

CI_STATUS_PASSED = "passed"
CI_STATUS_PENDING = "pending"
CI_STATUS_FAILED = "failed"
CI_STATUS_UNKNOWN = "unknown"

SUCCESSFUL_CONCLUSIONS = ("success", "neutral", "skipped")

OPTIONAL_STEPS = ("nginx_reload",)

PULL_STEP = "pull"

BUILD_STEP = "build"

MIGRATE_STEP = "migrate"

REACT_BUILD_STEP = "react_build"

STACK_STEP = "stack"

NGINX_STEP = "nginx_reload"

SETPRIV_COMMAND = "setpriv"

STACK_WAIT_BUDGET = 2

STATUS_PUBLICATION_QUERIES = 3

DEPLOY_LOCK_NAME = "demetra:deployer"

LOG_TAIL_CHARS = 2000

PRE_LOCK_REMOTE_READS = 5

RECREATE_STEP_BUDGET = 8

RECREATE_REVISION_WAITS = 1

DEPLOY_JOB_FAILURE_TTL = 86400

DEPLOY_JOB_RESULT_TTL = 0


def parse_remote_sha(stdout: str) -> str | None:
    """Parse the commit sha out of a ``git ls-remote`` line.

    Args:
        stdout: The ``git ls-remote origin refs/heads/master`` output.

    Returns:
        str | None: The remote commit sha, or None when the output is empty.
    """
    line = stdout.strip()
    if not line:
        return None
    return line.split()[0] or None


def parse_repository_slug(url: str) -> str | None:
    """Extract the ``owner/repo`` slug from a git remote URL.

    Handles both ``https://github.com/owner/repo.git`` and
    ``git@github.com:owner/repo.git`` remotes.

    Args:
        url: The ``git remote get-url origin`` output.

    Returns:
        str | None: The repository slug, or None when the URL has no path.
    """
    candidate = url.strip().removesuffix(".git")
    if not candidate:
        return None
    parts = candidate.replace(":", "/").rstrip("/").split("/")
    if len(parts) < 2 or not parts[-1] or not parts[-2]:
        return None
    return f"{parts[-2]}/{parts[-1]}"


def summarize_check_runs(payload: dict) -> str:
    """Reduce a GitHub check-runs payload to a single deploy gate status.

    A commit without check runs counts as pending: the workflow run may not
    exist yet when a fresh push is first polled. Neutral and skipped
    conclusions count as success because they do not report a failing check.

    Args:
        payload: The ``/commits/{sha}/check-runs`` response.

    Returns:
        str: ``"passed"``, ``"pending"`` or ``"failed"``.
    """
    runs = payload.get("check_runs") or []
    if not runs:
        return CI_STATUS_PENDING
    if any(run.get("status") != "completed" for run in runs):
        return CI_STATUS_PENDING
    if any(run.get("conclusion") not in SUCCESSFUL_CONCLUSIONS for run in runs):
        return CI_STATUS_FAILED
    return CI_STATUS_PASSED


def combine_check_run_pages(pages: list) -> dict:
    """Merge the slurped pages of a paginated check-runs response into one payload.

    The endpoint returns 30 runs per page, so a commit with more checks would
    otherwise be judged on its first page alone and a failing or pending check
    on a later page could be truncated away.

    Args:
        pages: The decoded ``gh api --paginate --slurp`` output, one mapping per page.

    Returns:
        dict: A single payload carrying the check runs of every page.
    """
    runs = []
    for page in pages:
        if isinstance(page, dict):
            runs.extend(page.get("check_runs") or [])
    return {"check_runs": runs}


def should_deploy(state: DeployState, sha: str, now: float) -> bool:
    """Decide whether a commit is due for a deploy.

    Args:
        state: The persisted deploy state.
        sha: The current origin/master commit.
        now: The current POSIX timestamp.

    Returns:
        bool: True when the commit is not deployed yet and the minimum
            interval between two deploys has elapsed.
    """
    if sha == state.last_deployed_sha:
        return False
    return now - state.last_deploy_at >= DEPLOY["min_interval"]


def checkout_owner_prefix(checkout_path: Path) -> list[str]:
    """Return the ``setpriv`` prefix that runs a git command as the checkout owner.

    The daemon runs as root, so a plain ``git pull`` would write root-owned
    objects, refs and working-tree files into the host checkout, leaving the
    host user unable to create loose objects or run ``git gc`` there. Dropping
    to the checkout's own uid/gid keeps the ownership intact. Supplementary
    groups are cleared rather than initialized because the host uid may have no
    passwd entry inside the container, where ``--init-groups`` would fail and
    git needs nothing beyond its primary group.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        list[str]: The prefix to prepend to a git command, empty when the
            daemon already runs as a non-root user.
    """
    if os.geteuid() != 0:
        return []
    checkout_stat = checkout_path.stat()
    return [
        SETPRIV_COMMAND,
        f"--reuid={checkout_stat.st_uid}",
        f"--regid={checkout_stat.st_gid}",
        "--clear-groups",
    ]


def build_deploy_steps(checkout_path: Path, sha: str | None = None) -> list[tuple[str, list[str]]]:
    """Build the ordered deploy commands for the host checkout.

    Mirrors the ``deploy`` target in the Makefile. The app stack is applied by
    :func:`deploy_stack`, which lets Swarm roll each service through
    ``deploy.update_config``; the deployer runs as its own stack so this one
    never replaces the daemon mid-deploy. The pull runs as the checkout owner
    so the new objects and files keep the host user's ownership. Every command
    names the checkout explicitly so the daemon never depends on its own
    working directory, which is the image-owned module root rather than the
    writable checkout.

    The built image is labelled with the gated commit, so the running
    containers record which commit actually shipped even after the state file
    is lost, and a failed deploy is never mistaken for a successful one.

    Args:
        checkout_path: The host checkout the daemon deploys.
        sha: The gated commit to stamp on the built image, omitted when the
            caller only needs the command shape (e.g. the lock TTL).

    Returns:
        list[tuple[str, list[str]]]: The step name and command pairs.
    """
    docker = str(DEPLOY["docker_path"])
    git = str(DEPLOY["git_path"])
    checkout = str(checkout_path)
    owner = checkout_owner_prefix(checkout_path=checkout_path)
    image = image_tag(sha=sha) if sha else DEPLOY_IMAGE
    build = [docker, "build", "--platform", "linux/amd64", "--tag", DEPLOY_IMAGE]
    if sha:
        build += ["--tag", image, "--label", f"{IMAGE_REVISION_LABEL}={sha}"]
    steps = [
        (PULL_STEP, [*owner, git, "-c", f"safe.directory={checkout_path}", "pull", "--ff-only"]),
        (BUILD_STEP, [*build, checkout]),
        (MIGRATE_STEP, migrate_command(checkout_path=checkout_path, image=image)),
        (STACK_STEP, stack_deploy_command()),
        (REACT_BUILD_STEP, react_build_command(checkout_path=checkout_path)),
    ]
    if reload_command := nginx_reload_command():
        steps.append((NGINX_STEP, reload_command))
    return steps


def deploy_lock_timeout(checkout_path: Path) -> int:
    """Return a lock TTL that covers a whole multi-step deploy.

    Every step is bounded by ``step_timeout``. The stack step is followed by a
    bounded revision poll that waits for the api to converge, and the worker
    status published inside the lock costs up to three more bounded Docker
    queries (the worker container list, the revision inspect and the update
    state). The post-pull head read and state writes add a little slack. A
    shorter TTL would let the lock expire mid-deploy and allow a second daemon
    to start a concurrent one.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        int: The lock TTL in seconds.
    """
    steps = len(build_deploy_steps(checkout_path=checkout_path))
    status_queries = STATUS_PUBLICATION_QUERIES * DEPLOY["step_timeout"]
    return (steps + 1 + STACK_WAIT_BUDGET) * DEPLOY["step_timeout"] + REVISION_WAIT_TIMEOUT + status_queries


def deploy_job_timeout(checkout_path: Path) -> int:
    """Return an RQ job timeout that covers the whole deploy cycle.

    RQ starts its timer when the job starts, while the deploy lock — and with
    it the lock budget — only covers the deploy itself. Outside the lock the
    cycle reads origin/master twice, the running revision, the origin remote
    and the CI status, and it may run the deployer stack self-update both
    before the lock (a deferred update) and after it (the update a successful
    deploy requests). Each self-update prunes helpers, launches and awaits the
    helper and may poll the deployer revision once to confirm an earlier
    update; it never waits for its own replacement. A job timeout of the lock
    budget alone could let RQ kill the job while a step is still running inside
    its own timeout, leaving the lock held until it expires.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        int: The job timeout in seconds.
    """
    recreate_budget = RECREATE_STEP_BUDGET * DEPLOY["step_timeout"] + RECREATE_REVISION_WAITS * REVISION_WAIT_TIMEOUT
    pre_lock_reads = PRE_LOCK_REMOTE_READS * DEPLOY["step_timeout"]
    return deploy_lock_timeout(checkout_path=checkout_path) + pre_lock_reads + 2 * recreate_budget


def acquire_deploy_lock(*, checkout_path: Path, blocking: bool) -> Lock | None:
    """Take the shared deploy lock, the same one the manual ``make deploy`` path takes.

    Serializing both paths matters because they mutate the same checkout and
    rebuild the same image tag: a manual ``git pull`` landing between the
    daemon's CI gate and its own pull would make the daemon build a commit
    whose checks it never read.

    Args:
        checkout_path: The host checkout the daemon deploys.
        blocking: Whether to wait for a running deploy instead of giving up.

    Returns:
        Lock | None: The acquired lock, or None when it is already held.
    """
    timeout = deploy_lock_timeout(checkout_path=checkout_path)
    lock = connection.lock(DEPLOY_LOCK_NAME, timeout=timeout, blocking_timeout=timeout if blocking else 0)
    return lock if lock.acquire(blocking=blocking) else None


def update_deploy_state(*, checkout_path: Path, state_path: Path, update: Callable[[DeployState], None]) -> None:
    """Reload, mutate and save the shared deploy state under the deploy lock.

    The deploy cycle reads the state before its CI gate, which is not covered by
    any lock. Saving that retained snapshot later could undo a deploy another
    daemon completed while the gate was awaited. Taking the lease around the
    whole read-modify-write and reloading inside it keeps the deployed sha, the
    failure marker and the pending self-update intact whichever daemon writes
    first. A cycle that cannot take the lease skips the update and re-evaluates
    on its next poll.

    Args:
        checkout_path: The host checkout the daemon deploys.
        state_path: The JSON deploy state file path.
        update: The mutation applied to the freshly loaded state.
    """
    lock = acquire_deploy_lock(checkout_path=checkout_path, blocking=False)
    if lock is None:
        logger.warning("Another deploy holds the lock, deferring the state update to the next cycle")
        return
    try:
        state = load_state(path=state_path)
        update(state)
        save_state(path=state_path, state=state)
    finally:
        lock.release()


def seed_last_deployed_sha(state: DeployState, *, sha: str) -> None:
    """Record a deployed revision recovered from the running image, once."""
    if not state.last_deployed_sha:
        state.last_deployed_sha = sha


def record_ci_failure(state: DeployState, *, sha: str, failure: str) -> None:
    """Record a failed CI gate for a commit, replacing any previous error."""
    if state.last_failed_sha != sha or state.last_error != failure:
        state.last_failed_sha = sha
        state.last_error = failure


def clear_ci_failure(state: DeployState, *, sha: str) -> None:
    """Drop the failure marker of a commit whose checks turned green."""
    if state.last_failed_sha == sha:
        state.last_failed_sha = None
        state.last_error = None


def set_pending_recreate(state: DeployState, *, sha: str | None, pending: bool) -> None:
    """Update ``pending_recreate`` while ``last_deployed_sha`` still matches."""
    if state.last_deployed_sha == sha:
        state.pending_recreate = pending


async def get_remote_master_sha(checkout_path: Path) -> str | None:
    """Read the current origin/master commit without mutating the checkout.

    ``git ls-remote`` is read-only, so polling cannot collide with the git
    operations the app runs in the same repository.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        str | None: The remote commit sha, or None when the command fails.
    """
    git = str(DEPLOY["git_path"])
    command = [*checkout_owner_prefix(checkout_path=checkout_path)]
    command += [git, "-c", f"safe.directory={checkout_path}", "ls-remote", "origin", "refs/heads/master"]
    exit_code, stdout, stderr = await run_command(command=command, target_path=checkout_path, disable_stdio=True)
    if exit_code != 0:
        logger.error(f"Failed to read origin/master: {stderr.strip()}")
        return None
    return parse_remote_sha(stdout=stdout)


async def get_checkout_head_sha(checkout_path: Path) -> str | None:
    """Read the commit currently checked out in the host checkout.

    The read is bounded by ``step_timeout`` because it runs under the deploy
    lock, whose TTL budgets one step for it; the default subprocess timeout
    would let it outlive the lease.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        str | None: The checked-out commit sha, or None when the command fails.
    """
    git = str(DEPLOY["git_path"])
    command = [*checkout_owner_prefix(checkout_path=checkout_path)]
    command += [git, "-c", f"safe.directory={checkout_path}", "rev-parse", "HEAD"]
    exit_code, stdout, stderr = await run_command(
        command=command, target_path=checkout_path, disable_stdio=True, timeout=DEPLOY["step_timeout"]
    )
    if exit_code != 0:
        logger.error(f"Failed to read the checked-out commit: {stderr.strip()}")
        return None
    return stdout.strip() or None


async def get_running_revision(checkout_path: Path) -> str | None:
    """Read the commit label of this stack's running api containers.

    This is the only trustworthy record of what is actually deployed: the
    checkout can sit at a newer commit whose build failed, and the state file
    can be lost or reset. The containers are resolved by the Swarm service
    name, so a same-named ``api`` service of another stack on the same Docker
    daemon is never mistaken for this checkout's one. A rolling update can
    briefly run two revisions, so a mixed set is reported as unknown rather
    than seeding the state from one of them.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        str | None: The label value, or None when no labelled container runs.
    """
    revisions = await list_revisions(checkout_path=checkout_path, service=API_SERVICE)
    if not revisions:
        return None
    unique = sorted(set(revisions))
    if len(unique) != 1:
        logger.warning(f"Live api containers report mixed revisions {unique}, not seeding the deploy state")
        return None
    revision = unique[0]
    return revision if revision and revision != NO_LABEL_VALUE else None


async def get_running_worker_revision(checkout_path: Path) -> str | None:
    """Read the revision the running worker containers agree on, if any.

    Used as the target revision when no deploy is known yet: a stack that has
    never been deployed by this daemon still runs one revision, so its workers
    read as updated instead of all busy.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        str | None: The revision all workers carry, or None when they disagree
            or carry no label.
    """
    revisions = await list_revisions(checkout_path=checkout_path, service=WORKER_SERVICE)
    if not revisions:
        return None
    unique = sorted(set(revisions))
    if len(unique) != 1:
        return None
    revision = unique[0]
    return revision if revision and revision != NO_LABEL_VALUE else None


async def publish_worker_deploy_status(
    *, checkout_path: Path, state: DeployState, target_revision: str | None = None
) -> None:
    """Broadcast the worker rollout progress for the frontend badge.

    The counts split the running workers into those already on the target
    revision and those still draining the previous one. The target is the
    revision being rolled out when the caller knows it, otherwise the revision
    the worker service converges on (the image Swarm is rolling out), and
    otherwise the revision the workers currently agree on. The service spec is
    the source of truth because it names the rollout target even when the stack
    was rolled by another path than this daemon, which leaves the persisted
    state behind. A Docker query that fails publishes an empty status instead
    of raising, so a Docker hiccup never aborts a deploy cycle.

    Args:
        checkout_path: The host checkout the daemon deploys.
        state: The persisted deploy state, used for the last deployed revision.
        target_revision: The revision being rolled out, when the caller knows it.
    """
    resolved = target_revision
    if resolved is None:
        resolved = await get_service_image_revision(checkout_path=checkout_path, service=WORKER_SERVICE)
    if resolved is None:
        resolved = await get_running_worker_revision(checkout_path=checkout_path)
    if resolved is None:
        resolved = state.last_deployed_sha
    counts = await count_service_revisions(
        checkout_path=checkout_path, service=WORKER_SERVICE, target_revision=resolved
    )
    if counts is None:
        status = DeployStatus(target_revision=resolved)
    else:
        update_state = await get_service_update_state(checkout_path=checkout_path, service=WORKER_SERVICE)
        status = DeployStatus(
            updated=counts["updated"],
            busy=counts["busy"],
            total=counts["total"],
            target_revision=resolved,
            state=update_state,
        )
    await publish_deploy_status(status=status)


async def checkout_has_no_local_changes(checkout_path: Path) -> bool:
    """Confirm the checkout holds no change that CI never checked.

    ``git pull --ff-only`` preserves uncommitted tracked modifications, and an
    untracked file in the build context is copied into the image, so a HEAD
    comparison alone would let untested content reach the containers. Ignored
    files (``.keys/``, ``.env*``, ``node_modules``) never show up here, so the
    check only trips on content that would actually ship.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        bool: True when the working tree matches the checked-out commit.
    """
    git = str(DEPLOY["git_path"])
    command = [*checkout_owner_prefix(checkout_path=checkout_path)]
    command += [git, "-c", f"safe.directory={checkout_path}", "status", "--porcelain"]
    exit_code, stdout, stderr = await run_command(
        command=command, target_path=checkout_path, disable_stdio=True, timeout=DEPLOY["step_timeout"]
    )
    if exit_code != 0:
        logger.error(f"Failed to read the checkout status: {stderr.strip()}")
        return False
    if stdout.strip():
        logger.error(f"Checkout has changes that CI never checked, aborting the deploy: {stdout.strip()}")
        return False
    return True


async def get_origin_repository(checkout_path: Path) -> str | None:
    """Resolve the ``owner/repo`` slug tracked by the checkout's origin remote.

    Args:
        checkout_path: The host checkout the daemon deploys.

    Returns:
        str | None: The repository slug, or None when it cannot be resolved.
    """
    git = str(DEPLOY["git_path"])
    command = [*checkout_owner_prefix(checkout_path=checkout_path)]
    command += [git, "-c", f"safe.directory={checkout_path}", "remote", "get-url", "origin"]
    exit_code, stdout, stderr = await run_command(command=command, target_path=checkout_path, disable_stdio=True)
    if exit_code != 0:
        logger.error(f"Failed to read the origin remote: {stderr.strip()}")
        return None
    return parse_repository_slug(url=stdout)


async def get_ci_status(sha: str, repository: str) -> str:
    """Read the GitHub check-run status of a commit.

    A read failure is reported as ``unknown`` rather than failed: a transient
    ``gh``/API error must not be mistaken for red check runs, which would
    record a failure for a commit that may well be green. Every page is read,
    so a failing check beyond the first 30 runs still blocks the deploy.

    Args:
        sha: The commit to inspect.
        repository: The ``owner/repo`` slug owning the commit.

    Returns:
        str: ``"passed"``, ``"pending"``, ``"failed"`` or ``"unknown"`` when
            the status could not be read.
    """
    command = [
        str(DEPLOY["github_path"]),
        "api",
        "--paginate",
        "--slurp",
        f"repos/{repository}/commits/{sha}/check-runs",
    ]
    exit_code, stdout, stderr = await run_command(
        command=command, target_path=DEPLOY["host_checkout"], disable_stdio=True
    )
    if exit_code != 0:
        logger.warning(f"Failed to read the check runs for {sha}: {stderr.strip()}")
        return CI_STATUS_UNKNOWN
    try:
        payload = json.loads(stdout) if stdout.strip() else {}
    except json.JSONDecodeError:
        logger.warning(f"Failed to parse the check runs for {sha}")
        return CI_STATUS_UNKNOWN
    if isinstance(payload, list):
        payload = combine_check_run_pages(pages=payload)
    if not isinstance(payload, dict):
        logger.warning(f"Unexpected check runs payload for {sha}: {type(payload).__name__}")
        return CI_STATUS_UNKNOWN
    return summarize_check_runs(payload=payload)


async def run_deploy_step(name: str, command: list[str], checkout_path: Path) -> bool:
    """Run one deploy command and log its outcome.

    A process-start error (e.g. a missing reload executable) is reported as a
    failed step rather than raised: an exception would escape the step loop and
    skip the deployment timestamp, so the next poll would repeat the build and
    the migration without the minimum interval.

    Args:
        name: The step name used in the log lines.
        command: The command to run.
        checkout_path: Working directory of the command.

    Returns:
        bool: True when the command exited with a zero code.
    """
    logger.info(f"Deploy step '{name}' started: {' '.join(command)}")
    try:
        exit_code, stdout, stderr = await run_command(
            command=command, target_path=checkout_path, timeout=DEPLOY["step_timeout"]
        )
    except OSError as e:
        logger.error(f"Deploy step '{name}' could not be started: {e}")
        return False
    if exit_code != 0:
        output = stderr.strip() or stdout.strip()
        logger.error(f"Deploy step '{name}' failed with exit code {exit_code}: {output[-LOG_TAIL_CHARS:]}")
        return False
    logger.info(f"Deploy step '{name}' succeeded")
    return True


async def checkout_matches_sha(checkout_path: Path, sha: str) -> bool:
    """Confirm the checkout still holds the commit whose CI passed, unchanged.

    ``git pull --ff-only`` fast-forwards to whatever ``origin/master`` points
    to at pull time, so master can advance between the gate check and the pull.
    Building that newer commit would ship code whose CI was never checked, so
    the deploy aborts and the next cycle gates the new commit instead. HEAD
    alone is not enough: the pull keeps uncommitted tracked changes, so the
    working tree is checked too.

    Args:
        checkout_path: The host checkout the daemon deploys.
        sha: The gated commit the deploy is allowed to build.

    Returns:
        bool: True when the checkout is at the gated commit with a clean tree.
    """
    head_sha = await get_checkout_head_sha(checkout_path=checkout_path)
    if head_sha != sha:
        logger.error(f"Checkout is at {head_sha} instead of the gated commit {sha}, aborting the deploy")
        return False
    return await checkout_has_no_local_changes(checkout_path=checkout_path)


def recreate_deployer_command(checkout_path: Path, image: str) -> list[str]:
    """Build the detached helper command that re-deploys the deployer stack.

    The daemon runs the image-baked copy of its own code, so a new image only
    takes effect once the deployer task is replaced — but the daemon cannot
    update its own stack, because replacing the task kills the process that
    runs the command. A throwaway helper container drives the host daemon
    instead, and it is started detached so the deployer being replaced cannot
    abort the update. The helper renders the deployer stack file itself, so the
    env-file expansion stays in one place.

    Args:
        checkout_path: The host checkout the daemon deploys.
        image: The image reference the deployer should run.

    Returns:
        list[str]: The ``docker run`` command starting the helper.
    """
    return deployer_update_command(checkout_path=checkout_path, image=image)


async def recreate_deployer(checkout_path: Path, image: str) -> bool:
    """Re-deploy the deployer stack and verify the helper's stack command succeeds.

    Without this the daemon keeps executing the code baked into the image its
    own task was created from, so every fix to the daemon would need a manual
    ``make deploy`` and the running task would drift from master. Launching the
    detached helper alone does not prove the stack command succeeded, so the
    helper container is awaited via ``docker wait`` before reporting success.

    Args:
        checkout_path: The host checkout the daemon deploys.
        image: The image reference the deployer should run.

    Returns:
        bool: True when the helper container's stack command exited with code 0.
    """
    await prune_deployer_helpers(checkout_path=checkout_path)
    command = recreate_deployer_command(checkout_path=checkout_path, image=image)
    logger.info(f"Re-deploying the deployer stack with the new image: {' '.join(command)}")
    try:
        exit_code, stdout, stderr = await run_command(
            command=command, target_path=checkout_path, disable_stdio=True, timeout=DEPLOY["step_timeout"]
        )
    except OSError as e:
        logger.error(f"Failed to launch the deployer stack helper: {e}")
        return False
    container_id = stdout.strip()
    if exit_code != 0 or not container_id:
        output = stderr.strip() or container_id
        logger.error(f"Failed to re-deploy the deployer stack: {output[-LOG_TAIL_CHARS:]}")
        return False
    if not await wait_for_helper_container(checkout_path=checkout_path, container_id=container_id):
        logger.error("Deployer stack helper command failed")
        return False
    logger.info("Deployer stack update completed")
    return True


async def request_deployer_recreate(*, state_path: Path, checkout_path: Path) -> None:
    """Recreate the deploy worker while keeping ``pending_recreate`` set until confirmed.

    ``pending_recreate`` stays persisted across helper launch and rollout so a
    helper whose ``docker stack deploy`` fails after ``docker run --detach``
    (or rolls back) is retried on the next poll. The cycle runs as an RQ job on
    the very deploy worker the helper replaces, and the deployer stack updates
    ``stop-first``, so the job returns as soon as the helper's stack command
    succeeded instead of polling for its own replacement: waiting would keep
    the job running until Swarm killed the worker under it. The replacement
    worker runs a later cycle already on ``last_deployed_sha``, confirms the
    rollout completed and clears ``pending_recreate`` without dispatching a
    second helper; a cycle the old worker still picks up re-applies the same
    stack spec, which Swarm treats as a no-op. The deploy lock is released
    before replacing the task so ``SIGTERM`` cannot strand the lease in Redis.

    Args:
        state_path: The JSON state file path.
        checkout_path: The host checkout the daemon deploys.
    """
    lock = acquire_deploy_lock(checkout_path=checkout_path, blocking=False)
    if lock is None:
        logger.warning("Another deploy holds the lock, deferring the deployer update to the next cycle")
        return
    try:
        state = load_state(path=state_path)
        if not state.pending_recreate:
            return
        target_sha = state.last_deployed_sha
        image = image_tag(sha=target_sha) if target_sha else DEPLOY_IMAGE
        save_state(path=state_path, state=state)
    finally:
        lock.release()

    if target_sha:
        revisions = await list_revisions(
            checkout_path=checkout_path, service=DEPLOYER_SERVICE, stack_name=DEPLOYER_STACK_NAME
        )
        if revisions and all(revision == target_sha for revision in revisions):
            if await wait_for_revision(
                checkout_path=checkout_path,
                service=DEPLOYER_SERVICE,
                sha=target_sha,
                stack_name=DEPLOYER_STACK_NAME,
            ):
                await prune_deployer_helpers(checkout_path=checkout_path)
                update_deploy_state(
                    checkout_path=checkout_path,
                    state_path=state_path,
                    update=partial(set_pending_recreate, sha=target_sha, pending=False),
                )
                logger.info(f"Confirmed deployer stack update on {target_sha}")
                return

    logger.info("Dispatching deployer stack update")
    if not await recreate_deployer(checkout_path=checkout_path, image=image):
        update_deploy_state(
            checkout_path=checkout_path,
            state_path=state_path,
            update=partial(set_pending_recreate, sha=target_sha, pending=True),
        )
        logger.error("Deployer stack update failed, retrying on the next poll")
        return

    if target_sha:
        logger.info(f"Deployer stack update to {target_sha} dispatched, the next cycle confirms the rollout")
        return

    update_deploy_state(
        checkout_path=checkout_path,
        state_path=state_path,
        update=partial(set_pending_recreate, sha=target_sha, pending=False),
    )


async def run_deploy(checkout_path: Path, sha: str) -> tuple[bool, str | None]:
    """Run the deploy steps in order, stopping at the first required failure.

    The migration runs before the stack update: it is the expand half of an
    expand/contract change, so the new code always finds the schema it expects.
    The stack step then rolls the services through ``deploy.update_config``;
    the api revision is polled until it converges, so a stack that never rolls
    to the gated image is not recorded as deployed. The workers roll
    independently and may drain a workflow for hours, so they are not awaited.

    The nginx reload is optional: a failed reload leaves the previous nginx
    configuration serving, which does not invalidate the containers that were
    already updated. Treating the reload as required would retry the whole
    roll-out, migrations included, every minimum interval.

    Args:
        checkout_path: The host checkout the daemon deploys.
        sha: The gated commit the deploy is allowed to build.

    Returns:
        tuple[bool, str | None]: Whether every required step succeeded, and the
            revision the workers were rolled to, or None when the stack was
            never applied. The applied revision is kept even when a later step
            fails, because the workers already run it and the status published
            afterwards must keep reporting it as the target.
    """
    applied: str | None = None
    for name, command in build_deploy_steps(checkout_path=checkout_path, sha=sha):
        if name == STACK_STEP:
            succeeded = await deploy_stack(checkout_path=checkout_path, image=image_tag(sha=sha))
        elif name == MIGRATE_STEP:
            if not await wait_for_service(
                checkout_path=checkout_path,
                service=POSTGRES_SERVICE,
                timeout=REVISION_WAIT_TIMEOUT,
                healthy=True,
            ):
                logger.error("Deploy aborted because postgres did not start")
                return False, applied
            succeeded = await run_deploy_step(name=name, command=command, checkout_path=checkout_path)
        else:
            succeeded = await run_deploy_step(name=name, command=command, checkout_path=checkout_path)
        if not succeeded:
            if name in OPTIONAL_STEPS:
                logger.warning(f"Deploy step '{name}' failed, continuing with the deploy")
                continue
            logger.error(f"Deploy aborted at step '{name}'")
            return False, applied
        if name == PULL_STEP and not await checkout_matches_sha(checkout_path=checkout_path, sha=sha):
            return False, applied
        if name == STACK_STEP and not await wait_for_revision(
            checkout_path=checkout_path, service=API_SERVICE, sha=sha
        ):
            logger.error("Deploy aborted because the api did not converge on this commit")
            return False, applied
        if name == STACK_STEP:
            applied = sha
            await publish_worker_deploy_status(checkout_path=checkout_path, state=DeployState(), target_revision=sha)
    return True, applied


async def run_deploy_cycle() -> None:
    """Run one deploy poll: gate on CI and roll the stack to the new image.

    The remote commit is re-read after the CI gate so a push that landed while
    checking is left to the next cycle instead of deploying stale code. A
    single Redis lock, kept for the length of the whole deploy, keeps one deploy
    at a time even if two daemon containers overlap. The deployer stack is
    updated from the new image only after a successful deploy, once the state
    is persisted and the lock is released, so the replacement daemon does not
    start deployed-blind or blocked by its own lock.

    The deployment identity is recovered from the running api image, not from
    the checkout: a failed build leaves the checkout on a newer commit whose
    containers were never updated, and seeding that commit would skip it
    forever. A deferred update is retried at the start of every cycle, so a
    failed self-update is not lost once the deploy is recorded as successful.
    Every state write made before the deploy gate takes the deploy lock and
    reloads the state inside it, so an update completed by another daemon while
    this cycle waited on CI is never overwritten by a retained snapshot.
    """
    checkout_path = DEPLOY["host_checkout"]
    state_path = default_state_path()
    state = load_state(path=state_path)

    if requeued := requeue_abandoned_jobs():
        logger.info(f"Recovered {len(requeued)} abandoned job(s)")

    if state.pending_recreate:
        await request_deployer_recreate(state_path=state_path, checkout_path=checkout_path)
        state = load_state(path=state_path)

    # Refresh the rollout snapshot once per poll even when nothing deploys, so
    # the badge tracks a rollout that drains between cycles and starts correct
    # on a stack this daemon has never deployed.
    await publish_worker_deploy_status(checkout_path=checkout_path, state=state)

    sha = await get_remote_master_sha(checkout_path=checkout_path)
    if not sha:
        return

    if not state.last_deployed_sha:
        running_sha = await get_running_revision(checkout_path=checkout_path)
        if running_sha:
            update_deploy_state(
                checkout_path=checkout_path,
                state_path=state_path,
                update=partial(seed_last_deployed_sha, sha=running_sha),
            )
            logger.info(f"Seeded the deploy state from the running api image revision {running_sha}")
        else:
            logger.info("No deployed revision found, leaving origin/master eligible for a deploy")

    if not should_deploy(state=state, sha=sha, now=time.time()):
        logger.debug(f"No deploy due for origin/master {sha}")
        return

    repository = DEPLOY["repository"] or await get_origin_repository(checkout_path=checkout_path)
    if not repository:
        logger.error("Unable to resolve the GitHub repository for the CI check")
        return

    ci_status = await get_ci_status(sha=sha, repository=repository)
    if ci_status == CI_STATUS_UNKNOWN:
        # A read failure says nothing about the commit: never record it as a
        # failure, or a single `gh api` blip would misreport (and dedupe) a
        # commit that may well be green on the next poll.
        logger.warning(f"Could not read the check runs for {sha}, retrying on the next poll")
        return
    if ci_status == CI_STATUS_FAILED:
        failure = f"CI checks {ci_status}"
        if state.last_failed_sha != sha or state.last_error != failure:
            logger.error(f"CI checks for {sha} failed, not deploying")
        update_deploy_state(
            checkout_path=checkout_path,
            state_path=state_path,
            update=partial(record_ci_failure, sha=sha, failure=failure),
        )
        return
    if ci_status != CI_STATUS_PASSED:
        logger.info(f"CI checks for {sha} are {ci_status}, not deploying yet")
        return
    if state.last_failed_sha == sha:
        # A re-run turned this commit green: drop the stale failure marker so
        # the deduplication above cannot swallow a later, different failure.
        update_deploy_state(
            checkout_path=checkout_path,
            state_path=state_path,
            update=partial(clear_ci_failure, sha=sha),
        )

    current_sha = await get_remote_master_sha(checkout_path=checkout_path)
    if current_sha != sha:
        logger.info(f"origin/master moved to {current_sha} while checking CI, deferring the deploy")
        return

    lock = acquire_deploy_lock(checkout_path=checkout_path, blocking=False)
    if lock is None:
        logger.info("Another deploy is already running, skipping this cycle")
        return

    applied: str | None = None
    try:
        # Another deploy may have committed this commit between the checks above
        # and the lock: reloading here is what makes the lock, and not the poll
        # order, decide whether the commit still needs a deploy.
        state = load_state(path=state_path)
        if not should_deploy(state=state, sha=sha, now=time.time()):
            logger.info(f"Deploy of {sha} is already recorded, skipping this cycle")
            return
        logger.info(f"Deploying origin/master {sha}")
        succeeded, applied = await run_deploy(checkout_path=checkout_path, sha=sha)
        state.last_deploy_at = time.time()
        if succeeded:
            state.last_deployed_sha = sha
            state.last_failed_sha = None
            state.last_error = None
            state.pending_recreate = True
            logger.info(f"Deploy of {sha} finished")
        else:
            state.last_failed_sha = sha
            state.last_error = "deploy failed"
            logger.error(f"Deploy of {sha} failed, retrying after the minimum interval")
        save_state(path=state_path, state=state)
    finally:
        lock.release()

    await publish_worker_deploy_status(checkout_path=checkout_path, state=state, target_revision=applied)

    if state.pending_recreate:
        await request_deployer_recreate(state_path=state_path, checkout_path=checkout_path)


def is_deploy_cycle_pending() -> bool:
    """Return whether a deploy cycle is already queued or running.

    Every cycle builds an image, rolls the stack and reloads nginx; the shared
    deploy lock serializes overlapping cycles, but a backlog would still delay
    the deploy that was queued last. Both the waiting queue and the started-job
    registry are checked, so a cycle a worker is already executing also
    suppresses a second one. Started entries whose heartbeat expiry has passed
    are ignored, so a deploy worker replaced mid-cycle by its own stack update
    does not keep the deploy source idle until RQ's own cleanup gets to the
    entry. An unreachable broker reads as "not pending": the enqueue that
    follows surfaces the same failure once.

    Returns:
        bool: True when a cycle is queued or being executed by a live worker.
    """
    try:
        if deploy_queue.get_job_ids():
            return True
        registry = StartedJobRegistry(queue=deploy_queue, connection=connection)
        expired_job_ids = set(registry.get_expired_job_ids(timestamp=current_timestamp()))
        return any(job_id not in expired_job_ids for job_id in registry.get_job_ids(cleanup=False))
    except (RedisError, OSError) as e:
        logger.warning(f"Failed to read the deploy queue: {e}")
        return False


async def enqueue_deploy_cycle() -> None:
    """Enqueue one deploy cycle on the dedicated deploy queue.

    The poll only checks whether a cycle is already pending; the cycle itself
    builds an image, rolls the stack and reloads nginx, so it runs as an RQ job
    on the privileged deploy queue instead of blocking the watcher's poll loop.
    Checking before enqueueing keeps the queue from stacking cycles, so each
    poll hands over at most one.

    The job timeout is the deploy-lock budget plus the work outside the lock,
    not the shared ``SUBPROCESS_TIMEOUT``: sizing the job from
    ``deploy_job_timeout`` means it can neither outlive its lock nor be killed
    while a step is still legitimately running.

    A cycle that raises becomes a failed job, and a persistent fault (an
    unwritable state file, an unreachable broker) fails one per poll, so a
    failed cycle is kept for a day instead of RQ's one-year default and a
    finished cycle keeps no result; the traceback also reaches the worker log.
    """
    if is_deploy_cycle_pending():
        logger.debug("A deploy cycle is already queued or running")
        return

    checkout_path = DEPLOY["host_checkout"]
    try:
        job_timeout = deploy_job_timeout(checkout_path=checkout_path)
        deploy_queue.enqueue(
            run_deploy_cycle,
            job_timeout=job_timeout,
            failure_ttl=DEPLOY_JOB_FAILURE_TTL,
            result_ttl=DEPLOY_JOB_RESULT_TTL,
        )
    except (RedisError, OSError) as e:
        logger.warning(f"Failed to enqueue the deploy cycle: {e}")
