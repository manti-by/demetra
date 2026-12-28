"""Docker Swarm helpers for the rolling production deploy.

The production stack runs on a single-node Swarm, so ``deploy.update_config``
rolls the workers out one replica at a time with ``order: start-first``: a new
worker starts before an old one is retired, and RQ finishes the job it holds on
the first SIGTERM.

Rolling updates are cheap here because of how this stack is operated: breaking
upgrades are always run by hand, so the automated deploy only ships
backward-compatible patches. A brief mix of old and new containers is therefore
safe. For agentic development the trade-off is cheaper still: agent changes are
mostly small patches, so a native rolling update covers them without the extra
state machine the previous hand-rolled blue/green swap needed.

Every deploy builds a per-commit image tag, because Swarm compares service
specs, not image contents: re-deploying a static ``:latest`` tag would leave
the running tasks untouched.
"""

import asyncio
import logging
import os
import re
import shlex
from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.runtime.subprocess import run_command
from demetra.settings import DEPLOY, SUBPROCESS_TIMEOUT, WORKER_STOP_GRACE_PERIOD


logger = logging.getLogger(__name__)

STACK_NAME = "demetra"
STACK_FILE = "docker-stack.yaml"
DEPLOYER_STACK_NAME = "demetra-deployer"
DEPLOYER_STACK_FILE = "docker-stack-deployer.yaml"

API_SERVICE = "api"
WORKER_SERVICE = "worker"
DEPLOYER_SERVICE = "deployer"
POSTGRES_SERVICE = "postgres"
REDIS_SERVICE = "redis"

DEPLOY_IMAGE = "mantiby/demetra:latest"
REACT_IMAGE = "oven/bun:1"
IMAGE_REVISION_LABEL = "org.opencontainers.image.revision"
HELPER_LABEL = "demetra.deployer.helper=true"
IMAGE_TAG_ENV = "DEMETRA_IMAGE"
HOST_CHECKOUT_ENV = "DEPLOY_HOST_CHECKOUT"
# The stack interpolation variable, not the settings constant of the same name:
# its value carries an `s` suffix and is only read by the render.
WORKER_STOP_GRACE_ENV = "WORKER_STOP_GRACE_PERIOD"
UPDATE_PARALLELISM_ENV = "DEPLOY_UPDATE_PARALLELISM"
UPDATE_ORDER_ENV = "DEPLOY_UPDATE_ORDER"
DEFAULT_UPDATE_PARALLELISM = "1"
DEFAULT_UPDATE_ORDER = "start-first"
NO_LABEL_VALUE = "<no value>"
REVISION_TAG_PATTERN = re.compile(r"[0-9a-f]{40}")
UPDATE_STATE_NONE = "none"
UPDATE_STATE_COMPLETED = "completed"
FAILED_UPDATE_STATES: frozenset[str] = frozenset(
    {
        "paused",
        "rollback_started",
        "rollback_paused",
        "rollback_completed",
    }
)
DOCKER_SOCKET = "/var/run/docker.sock"
REACT_API_URL = "https://demetra.manti.by"

REVISION_POLL_INTERVAL = 5
REVISION_WAIT_TIMEOUT = 300

LOG_TAIL_CHARS = 2000


def docker_command(*arguments: str) -> list[str]:
    """Build a ``docker`` command with the configured binary.

    Args:
        arguments: The CLI arguments that follow ``docker``.

    Returns:
        list[str]: The command.
    """
    return [str(DEPLOY["docker_path"]), *arguments]


def image_tag(sha: str) -> str:
    """Return the per-commit image tag a deploy builds and runs.

    Args:
        sha: The gated commit.

    Returns:
        str: The image reference.
    """
    return f"{DEPLOY_IMAGE.rsplit(':', 1)[0]}:{sha}"


def stack_network() -> str:
    """Return the overlay network Swarm creates for the app stack.

    Returns:
        str: The network name shared by the app and deployer stacks.
    """
    return f"{STACK_NAME}_default"


def render_environment(
    checkout_path: Path,
    image: str,
    *,
    update_parallelism: str | None = None,
    update_order: str | None = None,
) -> SessionEnvironment:
    """Wrap the stack render variables in a subprocess environment.

    ``docker stack config`` expands ``${}`` from its own environment only, so
    the commit tag, the host checkout, the worker grace and the update rollout
    settings have to be exported for the render. Existing configured values for
    ``DEPLOY_UPDATE_PARALLELISM`` and ``DEPLOY_UPDATE_ORDER`` are reused so a
    major-deploy override is preserved when rendering through ``run_command``.

    Args:
        checkout_path: The host checkout the stack bind-mounts.
        image: The image reference the stack file should interpolate.
        update_parallelism: Optional explicit ``DEPLOY_UPDATE_PARALLELISM``.
        update_order: Optional explicit ``DEPLOY_UPDATE_ORDER``.

    Returns:
        SessionEnvironment: The environment carrying the render variables.
    """
    parallelism = (
        update_parallelism
        if update_parallelism is not None
        else (os.environ.get(UPDATE_PARALLELISM_ENV, "").strip() or DEFAULT_UPDATE_PARALLELISM)
    )
    order = (
        update_order
        if update_order is not None
        else (os.environ.get(UPDATE_ORDER_ENV, "").strip() or DEFAULT_UPDATE_ORDER)
    )
    return SessionEnvironment(
        project_environment={},
        user_environment={
            IMAGE_TAG_ENV: image,
            HOST_CHECKOUT_ENV: str(checkout_path),
            WORKER_STOP_GRACE_ENV: f"{SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_PERIOD}s",
            UPDATE_PARALLELISM_ENV: parallelism,
            UPDATE_ORDER_ENV: order,
        },
    )


def stack_config_command(checkout_path: Path) -> list[str]:
    """Build the command that expands env files and variables in the stack file.

    ``docker stack deploy`` ignores ``env_file`` and ``.env`` substitution, so
    ``docker stack config`` renders the final file first.

    Args:
        checkout_path: The host checkout that holds the stack file and env.

    Returns:
        list[str]: The ``docker stack config`` command.
    """
    return docker_command("stack", "config", "--compose-file", str(checkout_path / STACK_FILE))


def stack_deploy_command() -> list[str]:
    """Build the command that applies the rendered app stack from stdin.

    ``--prune`` retires services dropped from the file, so a renamed service
    never keeps running from an older release.

    Returns:
        list[str]: The ``docker stack deploy`` command.
    """
    return docker_command(
        "stack",
        "deploy",
        "--compose-file",
        "-",
        "--resolve-image",
        "never",
        "--prune",
        STACK_NAME,
    )


def deployer_stack_config_command(checkout_path: Path) -> list[str]:
    """Build the render command for the deployer stack file.

    Args:
        checkout_path: The host checkout that holds the stack file and env.

    Returns:
        list[str]: The ``docker stack config`` command.
    """
    return docker_command(
        "stack",
        "config",
        "--compose-file",
        str(checkout_path / DEPLOYER_STACK_FILE),
    )


def deployer_stack_deploy_command() -> list[str]:
    """Build the command that applies the rendered deployer stack from stdin.

    Returns:
        list[str]: The ``docker stack deploy`` command.
    """
    return docker_command(
        "stack",
        "deploy",
        "--compose-file",
        "-",
        "--resolve-image",
        "never",
        DEPLOYER_STACK_NAME,
    )


def migrate_command(checkout_path: Path, image: str = DEPLOY_IMAGE) -> list[str]:
    """Build the one-shot migration command run on the stack network.

    Migrations stay expand/contract and backward compatible so an automated
    deploy can run them next to the rolling update; a breaking migration is
    part of a manual major upgrade.

    Args:
        checkout_path: The host checkout that holds the env file and sources.
        image: The built image reference to run migrations from.

    Returns:
        list[str]: The ``docker run`` migration command.
    """
    checkout = str(checkout_path)
    return [
        *docker_command("run", "--rm"),
        "--network",
        stack_network(),
        "--env-file",
        f"{checkout}/.env.docker",
        "--volume",
        f"{checkout}:/srv/demetra/src",
        image,
        "alembic",
        "upgrade",
        "head",
    ]


def react_build_command(checkout_path: Path) -> list[str]:
    """Build the one-shot React bundle command.

    Args:
        checkout_path: The host checkout that holds the React sources.

    Returns:
        list[str]: The ``docker run`` build command.
    """
    checkout = str(checkout_path)
    return [
        *docker_command("run", "--rm"),
        "--workdir",
        "/srv/demetra/src",
        "--volume",
        f"{checkout}/react:/srv/demetra/src",
        "--env",
        f"VITE_API_URL={REACT_API_URL}",
        REACT_IMAGE,
        "sh",
        "-c",
        "bun install --frozen-lockfile && bun run build",
    ]


def nginx_reload_command() -> list[str]:
    """Build the host nginx reload, run from a throwaway privileged container.

    The deployer task cannot share the host PID namespace in Swarm, so the
    configured reload command is executed in a container that does, using the
    already-built image so no extra image has to be pulled.

    Returns:
        list[str]: The ``docker run`` reload command.
    """
    reload = shlex.split(DEPLOY["nginx_reload_command"])
    if not reload:
        return []
    return [
        *docker_command("run", "--rm"),
        "--user",
        "0",
        "--privileged",
        "--pid",
        "host",
        "--entrypoint",
        reload[0],
        DEPLOY_IMAGE,
        *reload[1:],
    ]


def deployer_update_command(checkout_path: Path, image: str) -> list[str]:
    """Build the detached helper that re-deploys the deployer stack.

    The helper runs from the freshly built per-commit image on the host daemon,
    outside both stacks, so replacing the deployer task cannot abort the
    update. ``--rm`` is omitted so the caller can ``docker wait`` the helper
    container without racing auto-removal; exited helpers are cleaned up via
    ``HELPER_LABEL``.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        image: The image reference the deployer and helper should run.

    Returns:
        list[str]: The ``docker run`` helper command.
    """
    checkout = str(checkout_path)
    script = (
        f'rendered="$(docker stack config --compose-file {DEPLOYER_STACK_FILE})" '
        f"&& printf '%s\\n' \"$rendered\" "
        f"| docker stack deploy --compose-file - --resolve-image never {DEPLOYER_STACK_NAME}"
    )
    return [
        *docker_command("run", "--detach"),
        "--label",
        HELPER_LABEL,
        "--user",
        "0",
        "--entrypoint",
        "sh",
        "--env",
        f"{IMAGE_TAG_ENV}={image}",
        "--env",
        f"{HOST_CHECKOUT_ENV}={checkout}",
        "--volume",
        f"{DOCKER_SOCKET}:{DOCKER_SOCKET}",
        "--volume",
        f"{checkout}:{checkout}",
        "--workdir",
        checkout,
        image,
        "-c",
        script,
    ]


def exited_helper_containers_command() -> list[str]:
    """Build the command that lists exited deployer-update helper containers.

    Returns:
        list[str]: The ``docker ps`` command.
    """
    return docker_command(
        "ps",
        "--all",
        "--quiet",
        "--filter",
        f"label={HELPER_LABEL}",
        "--filter",
        "status=exited",
    )


def wait_container_command(container_id: str) -> list[str]:
    """Build the ``docker wait`` command for a detached helper container.

    Args:
        container_id: The container id returned by ``docker run --detach``.

    Returns:
        list[str]: The ``docker wait`` command.
    """
    return docker_command("wait", container_id)


def container_logs_command(container_id: str) -> list[str]:
    """Build the ``docker logs`` command for a helper container.

    Args:
        container_id: The container id to inspect.

    Returns:
        list[str]: The ``docker logs`` command.
    """
    return docker_command("logs", container_id)


def remove_containers_command(container_ids: list[str]) -> list[str]:
    """Build the ``docker rm --force`` command for helper containers.

    Args:
        container_ids: The container ids to remove.

    Returns:
        list[str]: The ``docker rm`` command.
    """
    return docker_command("rm", "--force", *container_ids)


def service_label(service: str, *, stack_name: str = STACK_NAME) -> str:
    """Return the Swarm service name for a stack service.

    Args:
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        str: The stack-prefixed service name.
    """
    return f"{stack_name}_{service}"


def running_service_containers_command(
    service: str, *, healthy: bool = False, stack_name: str = STACK_NAME
) -> list[str]:
    """Build the command that lists a Swarm service's running containers.

    Args:
        service: The service name as written in the stack file.
        healthy: Only match containers whose healthcheck reports healthy.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        list[str]: The ``docker ps`` command.
    """
    command = docker_command(
        "ps",
        "--quiet",
        "--filter",
        f"label=com.docker.swarm.service.name={service_label(service=service, stack_name=stack_name)}",
    )
    if healthy:
        return [*command, "--filter", "health=healthy"]
    return command


def inspect_revisions_command(container_ids: list[str]) -> list[str]:
    """Build the command that reads the image revision label of containers.

    Emits ``NO_LABEL_VALUE`` directly from the Go template whenever the label
    map or ``IMAGE_REVISION_LABEL`` is absent or empty, so every container
    produces a non-empty line that survives whitespace trimming.

    Args:
        container_ids: The containers to inspect.

    Returns:
        list[str]: The ``docker inspect`` command.
    """
    template = (
        f"{{{{if .Config.Labels}}}}"
        f'{{{{with index .Config.Labels "{IMAGE_REVISION_LABEL}"}}}}{{{{.}}}}{{{{else}}}}{NO_LABEL_VALUE}{{{{end}}}}'
        f"{{{{else}}}}{NO_LABEL_VALUE}{{{{end}}}}"
    )
    return docker_command(
        "inspect",
        "--format",
        template,
        *container_ids,
    )


def service_update_state_command(service: str, *, stack_name: str = STACK_NAME) -> list[str]:
    """Build the command that inspects a Swarm service's rollout state.

    Args:
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        list[str]: The ``docker service inspect`` command.
    """
    return docker_command(
        "service",
        "inspect",
        "--format",
        f"{{{{if .UpdateStatus}}}}{{{{.UpdateStatus.State}}}}{{{{else}}}}{UPDATE_STATE_NONE}{{{{end}}}}",
        service_label(service=service, stack_name=stack_name),
    )


def service_image_command(service: str, *, stack_name: str = STACK_NAME) -> list[str]:
    """Build the command that reads a Swarm service's desired image.

    Args:
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        list[str]: The ``docker service inspect`` command.
    """
    return docker_command(
        "service",
        "inspect",
        "--format",
        "{{.Spec.TaskTemplate.ContainerSpec.Image}}",
        service_label(service=service, stack_name=stack_name),
    )


async def run_swarm_command(
    checkout_path: Path,
    command: list[str],
    *,
    input_text: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[bool, str]:
    """Run one Swarm command and report its output.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        command: The command to run.
        input_text: Optional text piped to the command's stdin.
        environment: Optional environment for the command.

    Returns:
        tuple[bool, str]: Success and the captured stdout.
    """
    logger.info(f"Swarm command: {' '.join(command)}")
    try:
        exit_code, stdout, stderr = await run_command(
            command=command,
            target_path=checkout_path,
            disable_stdio=True,
            environment=environment,
            input_text=input_text,
            timeout=DEPLOY["step_timeout"],
        )
    except OSError as e:
        logger.error(f"Swarm command could not be started: {e}")
        return False, ""
    if exit_code != 0:
        output = stderr.strip() or stdout.strip()
        logger.error(f"Swarm command failed with exit code {exit_code}: {output[-LOG_TAIL_CHARS:]}")
        return False, ""
    return True, stdout.strip()


async def prune_deployer_helpers(checkout_path: Path) -> None:
    """Remove any exited deployer-update helper containers left by an earlier run.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=exited_helper_containers_command(),
    )
    if not succeeded:
        return
    container_ids = output.split()
    if container_ids:
        await run_swarm_command(
            checkout_path=checkout_path,
            command=remove_containers_command(container_ids=container_ids),
        )


async def wait_for_helper_container(checkout_path: Path, container_id: str) -> bool:
    """Wait for a detached deployer-update helper container and verify zero exit.

    Logs the helper's captured output when its stack command fails, and removes
    the exited container afterwards.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        container_id: The container id returned by ``docker run --detach``.

    Returns:
        bool: True when the helper container exited with code 0.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=wait_container_command(container_id=container_id),
    )
    first_line = output.splitlines()[0].strip() if succeeded and output.strip() else ""
    try:
        helper_exit_code = int(first_line) if first_line else -1
    except ValueError:
        helper_exit_code = -1

    if not succeeded or helper_exit_code != 0:
        try:
            _, log_stdout, log_stderr = await run_command(
                command=container_logs_command(container_id=container_id),
                target_path=checkout_path,
                disable_stdio=True,
                timeout=DEPLOY["step_timeout"],
            )
            details = (log_stderr.strip() or log_stdout.strip())[-LOG_TAIL_CHARS:]
        except OSError as e:
            details = str(e)
        logger.error(f"Deployer helper {container_id} failed with exit code {helper_exit_code}: {details}")
        await run_swarm_command(
            checkout_path=checkout_path,
            command=remove_containers_command(container_ids=[container_id]),
        )
        return False

    await run_swarm_command(
        checkout_path=checkout_path,
        command=remove_containers_command(container_ids=[container_id]),
    )
    return True


async def render_stack_config(checkout_path: Path, image: str) -> str | None:
    """Render the app stack file with env files and variables expanded.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        image: The image reference the stack should run.

    Returns:
        str | None: The rendered YAML, or None when rendering failed.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=stack_config_command(checkout_path=checkout_path),
        environment=render_environment(checkout_path=checkout_path, image=image),
    )
    return output if succeeded else None


async def deploy_stack(checkout_path: Path, image: str) -> bool:
    """Render and deploy the app stack, letting Swarm roll the services.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        image: The image reference the stack should run.

    Returns:
        bool: True when the stack was applied.
    """
    rendered = await render_stack_config(checkout_path=checkout_path, image=image)
    if rendered is None:
        return False
    succeeded, _ = await run_swarm_command(
        checkout_path=checkout_path,
        command=stack_deploy_command(),
        input_text=rendered,
    )
    return succeeded


async def run_one_shot(checkout_path: Path, command: list[str]) -> bool:
    """Run a one-shot job (migration, React build or nginx reload).

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        command: The one-shot command.

    Returns:
        bool: True when the job exited with a zero code.
    """
    succeeded, _ = await run_swarm_command(checkout_path=checkout_path, command=command)
    return succeeded


async def list_running_containers(
    checkout_path: Path,
    service: str,
    *,
    healthy: bool = False,
    stack_name: str = STACK_NAME,
) -> list[str] | None:
    """List the running containers of a Swarm service.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        healthy: Only list containers whose healthcheck reports healthy.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        list[str] | None: The container ids, or None when the query failed.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=running_service_containers_command(service=service, healthy=healthy, stack_name=stack_name),
    )
    return output.split() if succeeded else None


async def list_revisions(checkout_path: Path, service: str, *, stack_name: str = STACK_NAME) -> list[str] | None:
    """Read the image revision labels of a service's running containers.

    An empty or missing label is normalised to ``<no value>`` so a container
    built without a revision never looks like a successful deploy. Blank lines
    are dropped: they are not containers, and counting them as unlabelled ones
    would inflate the rollout counts.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        list[str] | None: The revision labels, or None when the query failed.
    """
    container_ids = await list_running_containers(checkout_path=checkout_path, service=service, stack_name=stack_name)
    if container_ids is None:
        return None
    if not container_ids:
        return []
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=inspect_revisions_command(container_ids=container_ids),
    )
    if not succeeded:
        return None
    return [revision.strip() or NO_LABEL_VALUE for revision in output.splitlines() if revision.strip()]


def count_revisions(revisions: list[str], target_revision: str | None) -> dict[str, int]:
    """Split a service's running containers into updated and busy counts.

    A container counts as *updated* when it already runs the target revision
    and as *busy* otherwise, which is what "still running the previous
    revision" means for a rolling update. An unknown target counts every
    container as busy rather than claiming a rollout the caller cannot see.

    Args:
        revisions: The image revision labels of the running containers.
        target_revision: The commit the rollout is converging on, or None when
            it is unknown.

    Returns:
        dict[str, int]: The ``updated``, ``busy`` and ``total`` counts.
    """
    total = len(revisions)
    updated = sum(1 for revision in revisions if target_revision is not None and revision == target_revision)
    return {"updated": updated, "busy": total - updated, "total": total}


async def count_service_revisions(
    checkout_path: Path, service: str, *, target_revision: str | None, stack_name: str = STACK_NAME
) -> dict[str, int] | None:
    """Count a service's containers by whether they run the target revision.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        target_revision: The commit the rollout is converging on.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        dict[str, int] | None: The ``updated``, ``busy`` and ``total`` counts,
            or None when the Docker query failed.
    """
    revisions = await list_revisions(checkout_path=checkout_path, service=service, stack_name=stack_name)
    if revisions is None:
        return None
    return count_revisions(revisions=revisions, target_revision=target_revision)


async def get_service_update_state(checkout_path: Path, service: str, *, stack_name: str = STACK_NAME) -> str | None:
    """Read a Swarm service's ``UpdateStatus.State`` (or ``"none"`` on creation).

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        str | None: The rollout state string, or None when inspection failed.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=service_update_state_command(service=service, stack_name=stack_name),
    )
    return output or None if succeeded else None


async def get_service_image_revision(checkout_path: Path, service: str, *, stack_name: str = STACK_NAME) -> str | None:
    """Read the revision a Swarm service converges on from its desired image.

    Swarm updates the service spec before it rolls the tasks, so the image in
    the spec names the revision the rollout targets even while the previous
    tasks are still running. The deploy builds a per-commit image tag, so the
    tag is the revision the service is converging on; an image that is not
    tagged with a commit (``:latest`` or a digest) has no revision to report.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        str | None: The revision the service converges on, or None when the
            image carries no commit tag.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=service_image_command(service=service, stack_name=stack_name),
    )
    if not succeeded:
        return None
    reference = output.strip().split("@", 1)[0]
    tag = reference.rsplit(":", 1)[-1]
    return tag if REVISION_TAG_PATTERN.fullmatch(tag) else None


async def wait_for_revision(
    checkout_path: Path,
    *,
    service: str,
    sha: str,
    timeout: int = REVISION_WAIT_TIMEOUT,
    stack_name: str = STACK_NAME,
) -> bool:
    """Wait until a service's rollout finishes and every running container carries ``sha``.

    ``docker stack deploy`` detaches while Swarm runs the update and its
    ``monitor`` window in the background. Returning as soon as a container
    starts would miss a crash inside the monitor window that triggers
    ``failure_action: rollback``, so convergence requires both a finished
    rollout (``completed`` or ``none`` for a freshly created service) and all
    running containers carrying ``sha``. Any paused or rollback state fails
    immediately so the caller can retry.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        sha: The commit the deploy built and expects to run.
        timeout: The maximum wait in seconds.
        stack_name: The Swarm stack namespace owning the service.

    Returns:
        bool: True when the rollout completed on ``sha`` without rolling back.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    target = service_label(service=service, stack_name=stack_name)
    while True:
        update_state = await get_service_update_state(
            checkout_path=checkout_path, service=service, stack_name=stack_name
        )
        if update_state in FAILED_UPDATE_STATES:
            logger.error(f"{target} rollout failed with state '{update_state}'")
            return False
        if update_state in (UPDATE_STATE_COMPLETED, UPDATE_STATE_NONE):
            revisions = await list_revisions(checkout_path=checkout_path, service=service, stack_name=stack_name)
            if revisions and all(revision == sha for revision in revisions):
                return True
        if asyncio.get_running_loop().time() >= deadline:
            logger.error(f"{target} did not converge on {sha} in {timeout}s")
            return False
        await asyncio.sleep(REVISION_POLL_INTERVAL)


async def wait_for_service(checkout_path: Path, *, service: str, timeout: int, healthy: bool = False) -> bool:
    """Wait until a Swarm service has at least one running container.

    Used before the migration on a stack that is still starting its database.
    With ``healthy`` only a container whose healthcheck passes counts, so the
    migration does not race a postgres that is up but not yet accepting
    connections.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        timeout: The maximum wait in seconds.
        healthy: Wait for a healthy container instead of a running one.

    Returns:
        bool: True when the service is running.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        containers = await list_running_containers(checkout_path=checkout_path, service=service, healthy=healthy)
        if containers:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            logger.error(f"{service_label(service=service)} did not start in {timeout}s")
            return False
        await asyncio.sleep(REVISION_POLL_INTERVAL)


async def redis_container(checkout_path: Path) -> str | None:
    """Find the running container of the Redis service for the manual lock.

    Args:
        checkout_path: The host checkout that holds the stack file and env.

    Returns:
        str | None: The container id, or None when Redis is not running.
    """
    containers = await list_running_containers(checkout_path=checkout_path, service=REDIS_SERVICE)
    if not containers:
        return None
    return containers[0]
