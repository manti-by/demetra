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
import shlex
from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.runtime.subprocess import run_command
from demetra.settings import DEPLOY, SUBPROCESS_TIMEOUT


logger = logging.getLogger(__name__)

STACK_NAME = "demetra"
STACK_FILE = "docker-stack.yaml"
DEPLOYER_STACK_NAME = "demetra-deployer"
DEPLOYER_STACK_FILE = "docker-stack-deployer.yaml"

API_SERVICE = "api"
POSTGRES_SERVICE = "postgres"
REDIS_SERVICE = "redis"

DEPLOY_IMAGE = "mantiby/demetra:latest"
REACT_IMAGE = "oven/bun:1"
IMAGE_REVISION_LABEL = "org.opencontainers.image.revision"
IMAGE_TAG_ENV = "DEMETRA_IMAGE"
HOST_CHECKOUT_ENV = "DEPLOY_HOST_CHECKOUT"
WORKER_STOP_GRACE_ENV = "WORKER_STOP_GRACE_PERIOD"
WORKER_STOP_GRACE_MARGIN = 60
NO_LABEL_VALUE = "<no value>"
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


def render_environment(checkout_path: Path, image: str) -> SessionEnvironment:
    """Wrap the stack render variables in a subprocess environment.

    ``docker stack config`` expands ``${}`` from its own environment only, so
    the commit tag, the host checkout and the worker grace — values the stack
    file cannot hard-code — have to be exported for the render.

    Args:
        checkout_path: The host checkout the stack bind-mounts.
        image: The image reference the stack file should interpolate.

    Returns:
        SessionEnvironment: The environment carrying the render variables.
    """
    return SessionEnvironment(
        project_environment={},
        user_environment={
            IMAGE_TAG_ENV: image,
            HOST_CHECKOUT_ENV: str(checkout_path),
            WORKER_STOP_GRACE_ENV: f"{SUBPROCESS_TIMEOUT + WORKER_STOP_GRACE_MARGIN}s",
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


def migrate_command(checkout_path: Path) -> list[str]:
    """Build the one-shot migration command run on the stack network.

    Migrations stay expand/contract and backward compatible so an automated
    deploy can run them next to the rolling update; a breaking migration is
    part of a manual major upgrade.

    Args:
        checkout_path: The host checkout that holds the env file and sources.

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
        DEPLOY_IMAGE,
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

    The helper runs from the freshly built image on the host daemon, outside
    both stacks, so replacing the deployer task cannot abort the update. It
    renders the deployer stack file itself, keeping the env-file expansion in
    one place.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        image: The image reference the deployer should run.

    Returns:
        list[str]: The ``docker run`` helper command.
    """
    checkout = str(checkout_path)
    script = (
        f"docker stack config --compose-file {DEPLOYER_STACK_FILE} "
        f"| docker stack deploy --compose-file - --resolve-image never {DEPLOYER_STACK_NAME}"
    )
    return [
        *docker_command("run", "--detach", "--rm"),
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
        DEPLOY_IMAGE,
        "-c",
        script,
    ]


def service_label(service: str) -> str:
    """Return the Swarm service name for a stack service.

    Args:
        service: The service name as written in the stack file.

    Returns:
        str: The stack-prefixed service name.
    """
    return f"{STACK_NAME}_{service}"


def running_service_containers_command(service: str, *, healthy: bool = False) -> list[str]:
    """Build the command that lists a Swarm service's running containers.

    Args:
        service: The service name as written in the stack file.
        healthy: Only match containers whose healthcheck reports healthy.

    Returns:
        list[str]: The ``docker ps`` command.
    """
    command = docker_command(
        "ps",
        "--quiet",
        "--filter",
        f"label=com.docker.swarm.service.name={service_label(service=service)}",
    )
    if healthy:
        return [*command, "--filter", "health=healthy"]
    return command


def inspect_revisions_command(container_ids: list[str]) -> list[str]:
    """Build the command that reads the image revision label of containers.

    Args:
        container_ids: The containers to inspect.

    Returns:
        list[str]: The ``docker inspect`` command.
    """
    return docker_command(
        "inspect",
        "--format",
        f'{{{{index .Config.Labels "{IMAGE_REVISION_LABEL}"}}}}',
        *container_ids,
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


async def list_running_containers(checkout_path: Path, service: str, *, healthy: bool = False) -> list[str] | None:
    """List the running containers of a Swarm service.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        healthy: Only list containers whose healthcheck reports healthy.

    Returns:
        list[str] | None: The container ids, or None when the query failed.
    """
    succeeded, output = await run_swarm_command(
        checkout_path=checkout_path,
        command=running_service_containers_command(service=service, healthy=healthy),
    )
    return output.split() if succeeded else None


async def list_revisions(checkout_path: Path, service: str) -> list[str] | None:
    """Read the image revision labels of a service's running containers.

    An empty label is normalised to ``<no value>`` so a container built without
    a revision never looks like a successful deploy.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.

    Returns:
        list[str] | None: The revision labels, or None when the query failed.
    """
    container_ids = await list_running_containers(checkout_path=checkout_path, service=service)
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
    return [revision or NO_LABEL_VALUE for revision in output.splitlines()]


async def wait_for_revision(
    checkout_path: Path, *, service: str, sha: str, timeout: int = REVISION_WAIT_TIMEOUT
) -> bool:
    """Wait until every running container of a service carries the gated commit.

    ``docker stack deploy`` detaches, so the rolling update keeps converging in
    the background. The api is stateless and cheap to gate on; the workers roll
    independently and may drain a workflow for hours, so they are not awaited.

    Args:
        checkout_path: The host checkout that holds the stack file and env.
        service: The service name as written in the stack file.
        sha: The commit the deploy built and expects to run.
        timeout: The maximum wait in seconds.

    Returns:
        bool: True when every running container reports ``sha``.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        revisions = await list_revisions(checkout_path=checkout_path, service=service)
        if revisions and all(revision == sha for revision in revisions):
            return True
        if asyncio.get_running_loop().time() >= deadline:
            logger.error(f"{service_label(service=service)} did not converge on {sha} in {timeout}s")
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
