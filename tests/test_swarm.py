from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from demetra.services.daemons.swarm import (
    API_SERVICE,
    DEPLOY_IMAGE,
    DEPLOYER_STACK_NAME,
    IMAGE_REVISION_LABEL,
    NO_LABEL_VALUE,
    STACK_NAME,
    deploy_stack,
    deployer_stack_config_command,
    deployer_stack_deploy_command,
    deployer_update_command,
    image_tag,
    inspect_revisions_command,
    list_revisions,
    list_running_containers,
    migrate_command,
    nginx_reload_command,
    react_build_command,
    redis_container,
    render_environment,
    render_stack_config,
    run_swarm_command,
    running_service_containers_command,
    service_label,
    stack_config_command,
    stack_deploy_command,
    stack_network,
    wait_for_revision,
    wait_for_service,
)
from demetra.settings import DEPLOY, SUBPROCESS_TIMEOUT


CHECKOUT = Path("/srv/checkout")
SHA = "a" * 40
STACK_PATH = Path(__file__).resolve().parents[1] / "docker-stack.yaml"
DEPLOYER_STACK_PATH = Path(__file__).resolve().parents[1] / "docker-stack-deployer.yaml"


def _stack() -> dict:
    return yaml.safe_load(STACK_PATH.read_text())


class TestImageTag:
    def test_tags_the_commit_from_the_latest_reference(self):
        assert image_tag(sha=SHA) == f"mantiby/demetra:{SHA}"

    def test_keeps_the_repository_name(self):
        assert image_tag(sha=SHA).startswith("mantiby/demetra:")


class TestStackCommands:
    def test_renders_the_app_stack_file(self):
        command = stack_config_command(checkout_path=CHECKOUT)

        assert command[1:3] == ["stack", "config"]
        assert command[-1] == str(CHECKOUT / "docker-stack.yaml")

    def test_deploys_the_rendered_app_stack_from_stdin(self):
        command = stack_deploy_command()

        assert command[1:3] == ["stack", "deploy"]
        assert command[command.index("--compose-file") + 1] == "-"
        assert command[command.index("--resolve-image") + 1] == "never"
        assert "--prune" in command
        assert command[-1] == STACK_NAME

    def test_renders_the_deployer_stack_file(self):
        command = deployer_stack_config_command(checkout_path=CHECKOUT)

        assert command[command.index("--compose-file") + 1] == str(CHECKOUT / "docker-stack-deployer.yaml")

    def test_deploys_the_deployer_stack(self):
        command = deployer_stack_deploy_command()

        assert command[command.index("--compose-file") + 1] == "-"
        assert command[-1] == DEPLOYER_STACK_NAME

    def test_names_the_swarm_network_after_the_stack(self):
        assert stack_network() == "demetra_default"


class TestRenderEnvironment:
    def test_exports_the_commit_image_and_host_checkout(self):
        environment = render_environment(checkout_path=CHECKOUT, image="mantiby/demetra:abc")

        assert environment.user_environment["DEMETRA_IMAGE"] == "mantiby/demetra:abc"
        assert environment.user_environment["DEPLOY_HOST_CHECKOUT"] == str(CHECKOUT)

    def test_keeps_the_worker_grace_above_the_queue_job_timeout(self):
        environment = render_environment(checkout_path=CHECKOUT, image="mantiby/demetra:abc")

        grace = environment.user_environment["WORKER_STOP_GRACE_PERIOD"]

        assert grace == f"{SUBPROCESS_TIMEOUT + 60}s"


class TestOneShotCommands:
    def test_migration_joins_the_stack_network(self):
        command = migrate_command(checkout_path=CHECKOUT)

        assert command[1:3] == ["run", "--rm"]
        assert command[command.index("--network") + 1] == stack_network()
        assert command[command.index("--env-file") + 1] == f"{CHECKOUT}/.env.docker"
        assert command[command.index("--volume") + 1] == f"{CHECKOUT}:/srv/demetra/src"
        assert command[-3:] == ["alembic", "upgrade", "head"]

    def test_react_build_mounts_only_the_react_sources(self):
        command = react_build_command(checkout_path=CHECKOUT)

        assert command[command.index("--workdir") + 1] == "/srv/demetra/src"
        assert command[command.index("--volume") + 1] == f"{CHECKOUT}/react:/srv/demetra/src"
        assert "VITE_API_URL=https://demetra.manti.by" in command
        assert command[-3:] == ["sh", "-c", "bun install --frozen-lockfile && bun run build"]

    def test_nginx_reload_runs_in_a_privileged_host_pid_container(self):
        command = nginx_reload_command()

        assert command[1:3] == ["run", "--rm"]
        assert command[command.index("--user") + 1] == "0"
        assert "--privileged" in command
        assert command[command.index("--pid") + 1] == "host"
        assert command[command.index("--entrypoint") + 1] == "nsenter"
        assert DEPLOY["nginx_reload_command"].split()[-1] == command[-1]

    def test_nginx_reload_is_skippable(self):
        with patch.dict(DEPLOY, {"nginx_reload_command": ""}):
            assert nginx_reload_command() == []


class TestDeployerUpdateCommand:
    def test_runs_detached_from_the_new_image(self):
        command = deployer_update_command(checkout_path=CHECKOUT, image=image_tag(sha=SHA))

        assert command[1:4] == ["run", "--detach", "--rm"]
        assert command[command.index("--entrypoint") + 1] == "sh"
        assert f"DEMETRA_IMAGE={image_tag(sha=SHA)}" in command
        assert f"DEPLOY_HOST_CHECKOUT={CHECKOUT}" in command
        assert DEPLOY_IMAGE in command

    def test_mounts_the_socket_and_the_checkout(self):
        command = deployer_update_command(checkout_path=CHECKOUT, image=image_tag(sha=SHA))

        assert "/var/run/docker.sock:/var/run/docker.sock" in command
        assert f"{CHECKOUT}:{CHECKOUT}" in command
        assert command[command.index("--workdir") + 1] == str(CHECKOUT)

    def test_renders_and_deploys_only_the_deployer_stack(self):
        command = deployer_update_command(checkout_path=CHECKOUT, image=image_tag(sha=SHA))
        script = command[-1]

        assert "docker stack config --compose-file docker-stack-deployer.yaml" in script
        assert f"docker stack deploy --compose-file - --resolve-image never {DEPLOYER_STACK_NAME}" in script


class TestServiceCommands:
    def test_labels_the_service_with_the_stack_prefix(self):
        assert service_label(service="api") == "demetra_api"

    def test_lists_running_containers_by_service_label(self):
        command = running_service_containers_command(service=API_SERVICE)

        assert command[1] == "ps"
        assert "--quiet" in command
        assert "label=com.docker.swarm.service.name=demetra_api" in command

    def test_can_require_a_healthy_container(self):
        command = running_service_containers_command(service="postgres", healthy=True)

        assert command[command.index("health=healthy") - 1] == "--filter"
        assert "label=com.docker.swarm.service.name=demetra_postgres" in command

    def test_reads_the_image_revision_label(self):
        command = inspect_revisions_command(container_ids=["c1", "c2"])

        assert IMAGE_REVISION_LABEL in command[command.index("--format") + 1]
        assert command[-2:] == ["c1", "c2"]


class TestRunSwarmCommand:
    @pytest.mark.asyncio
    async def test_bounds_the_command_by_the_step_timeout(self):
        with patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "ok\n", "")
            succeeded, output = await run_swarm_command(checkout_path=CHECKOUT, command=["docker"])

        assert (succeeded, output) == (True, "ok")
        assert mock_run.await_args is not None
        assert mock_run.await_args.kwargs["timeout"] == DEPLOY["step_timeout"]
        assert mock_run.await_args.kwargs["target_path"] == CHECKOUT

    @pytest.mark.asyncio
    async def test_pipes_the_input_to_stdin(self):
        with patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "", "")
            await run_swarm_command(checkout_path=CHECKOUT, command=["docker"], input_text="yaml")

        assert mock_run.await_args is not None
        assert mock_run.await_args.kwargs["input_text"] == "yaml"

    @pytest.mark.asyncio
    async def test_reports_a_failed_command(self):
        with patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (1, "", "boom")
            assert await run_swarm_command(checkout_path=CHECKOUT, command=["docker"]) == (False, "")

    @pytest.mark.asyncio
    async def test_reports_a_command_that_cannot_start(self):
        with patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.side_effect = OSError("No such file or directory")
            assert await run_swarm_command(checkout_path=CHECKOUT, command=["docker"]) == (False, "")


class TestRenderStackConfig:
    @pytest.mark.asyncio
    async def test_renders_with_the_commit_image(self):
        with patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (True, "services: {}")
            rendered = await render_stack_config(checkout_path=CHECKOUT, image=image_tag(sha=SHA))

        assert rendered == "services: {}"
        assert mock_run.await_args is not None
        assert mock_run.await_args.kwargs["environment"] == render_environment(
            checkout_path=CHECKOUT, image=image_tag(sha=SHA)
        )

    @pytest.mark.asyncio
    async def test_returns_none_when_rendering_fails(self):
        with patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (False, "")
            assert await render_stack_config(checkout_path=CHECKOUT, image=image_tag(sha=SHA)) is None


class TestDeployStack:
    @pytest.mark.asyncio
    async def test_pipes_the_rendered_file_into_the_deploy(self):
        with (
            patch(
                "demetra.services.daemons.swarm.render_stack_config",
                new_callable=AsyncMock,
                return_value="services: {}",
            ),
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run,
        ):
            mock_run.return_value = (True, "")
            assert await deploy_stack(checkout_path=CHECKOUT, image=image_tag(sha=SHA)) is True

        assert mock_run.await_args is not None
        assert mock_run.await_args.kwargs["command"] == stack_deploy_command()
        assert mock_run.await_args.kwargs["input_text"] == "services: {}"

    @pytest.mark.asyncio
    async def test_does_not_deploy_when_rendering_fails(self):
        with (
            patch(
                "demetra.services.daemons.swarm.render_stack_config",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run,
        ):
            assert await deploy_stack(checkout_path=CHECKOUT, image=image_tag(sha=SHA)) is False

        mock_run.assert_not_awaited()


class TestListRevisions:
    @pytest.mark.asyncio
    async def test_reads_the_revisions_of_the_running_containers(self):
        with (
            patch(
                "demetra.services.daemons.swarm.list_running_containers",
                new_callable=AsyncMock,
                return_value=["c1", "c2"],
            ),
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run,
        ):
            mock_run.return_value = (True, f"{SHA}\n{SHA}")
            assert await list_revisions(checkout_path=CHECKOUT, service=API_SERVICE) == [SHA, SHA]

    @pytest.mark.asyncio
    async def test_normalises_an_empty_label(self):
        with (
            patch(
                "demetra.services.daemons.swarm.list_running_containers",
                new_callable=AsyncMock,
                return_value=["c1"],
            ),
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run,
        ):
            mock_run.return_value = (True, "\n")
            assert await list_revisions(checkout_path=CHECKOUT, service=API_SERVICE) == [NO_LABEL_VALUE]

    @pytest.mark.asyncio
    async def test_reports_no_containers_without_querying_them(self):
        with (
            patch(
                "demetra.services.daemons.swarm.list_running_containers",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run,
        ):
            assert await list_revisions(checkout_path=CHECKOUT, service=API_SERVICE) == []

        mock_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_none_when_the_containers_cannot_be_listed(self):
        with patch(
            "demetra.services.daemons.swarm.list_running_containers",
            new_callable=AsyncMock,
            return_value=None,
        ):
            assert await list_revisions(checkout_path=CHECKOUT, service=API_SERVICE) is None


class TestListRunningContainers:
    @pytest.mark.asyncio
    async def test_splits_the_container_ids(self):
        with patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (True, "c1\nc2")
            assert await list_running_containers(checkout_path=CHECKOUT, service=API_SERVICE) == ["c1", "c2"]

    @pytest.mark.asyncio
    async def test_returns_none_on_error(self):
        with patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (False, "")
            assert await list_running_containers(checkout_path=CHECKOUT, service=API_SERVICE) is None


class TestWaitForRevision:
    @pytest.mark.asyncio
    async def test_true_once_every_container_carries_the_commit(self):
        with patch(
            "demetra.services.daemons.swarm.list_revisions",
            new_callable=AsyncMock,
            side_effect=[[SHA, "b" * 40], [SHA, SHA]],
        ):
            assert await wait_for_revision(checkout_path=CHECKOUT, service=API_SERVICE, sha=SHA) is True

    @pytest.mark.asyncio
    async def test_false_when_the_commit_never_lands(self):
        with (
            patch(
                "demetra.services.daemons.swarm.list_revisions",
                new_callable=AsyncMock,
                return_value=["b" * 40],
            ),
            patch("demetra.services.daemons.swarm.asyncio.sleep", new_callable=AsyncMock),
        ):
            assert await wait_for_revision(checkout_path=CHECKOUT, service=API_SERVICE, sha=SHA, timeout=0) is False


class TestWaitForService:
    @pytest.mark.asyncio
    async def test_true_once_a_container_runs(self):
        with patch(
            "demetra.services.daemons.swarm.list_running_containers",
            new_callable=AsyncMock,
            side_effect=[[], ["c1"]],
        ):
            assert await wait_for_service(checkout_path=CHECKOUT, service="postgres", timeout=10) is True

    @pytest.mark.asyncio
    async def test_false_when_the_service_never_starts(self):
        with (
            patch(
                "demetra.services.daemons.swarm.list_running_containers",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch("demetra.services.daemons.swarm.asyncio.sleep", new_callable=AsyncMock),
        ):
            assert await wait_for_service(checkout_path=CHECKOUT, service="postgres", timeout=0) is False

    @pytest.mark.asyncio
    async def test_can_wait_for_a_healthy_container(self):
        with patch(
            "demetra.services.daemons.swarm.list_running_containers",
            new_callable=AsyncMock,
            return_value=["c1"],
        ) as mock_list:
            assert await wait_for_service(checkout_path=CHECKOUT, service="postgres", timeout=0, healthy=True) is True

        assert mock_list.await_args is not None
        assert mock_list.await_args.kwargs["healthy"] is True


class TestRedisContainer:
    @pytest.mark.asyncio
    async def test_returns_the_first_running_redis_container(self):
        with patch(
            "demetra.services.daemons.swarm.list_running_containers",
            new_callable=AsyncMock,
            return_value=["c1", "c2"],
        ):
            assert await redis_container(checkout_path=CHECKOUT) == "c1"

    @pytest.mark.asyncio
    async def test_returns_none_when_redis_is_not_running(self):
        with patch(
            "demetra.services.daemons.swarm.list_running_containers",
            new_callable=AsyncMock,
            return_value=[],
        ):
            assert await redis_container(checkout_path=CHECKOUT) is None


class TestProductionStackFile:
    def test_workers_roll_one_replica_at_a_time_starting_the_new_task_first(self):
        update_config = _stack()["x-demetra-rolling"]

        assert update_config["parallelism"] == "${DEPLOY_UPDATE_PARALLELISM:-1}"
        assert update_config["order"] == "${DEPLOY_UPDATE_ORDER:-start-first}"
        assert update_config["failure_action"] == "rollback"

    def test_a_major_deploy_can_switch_the_update_to_big_bang(self):
        text = STACK_PATH.read_text()

        assert "parallelism: ${DEPLOY_UPDATE_PARALLELISM:-1}" in text
        assert "order: ${DEPLOY_UPDATE_ORDER:-start-first}" in text

    def test_the_worker_uses_the_rolling_update_and_four_replicas(self):
        worker = _stack()["services"]["worker"]

        assert worker["deploy"]["replicas"] == 4
        assert "${DEPLOY_UPDATE_ORDER:-start-first}" in STACK_PATH.read_text()

    def test_the_image_is_interpolated_per_commit(self):
        base = _stack()["x-demetra-base"]

        assert base["image"] == "${DEMETRA_IMAGE:-mantiby/demetra:latest}"

    def test_swarm_only_keys_replace_the_compose_lifecycle_keys(self):
        stack = _stack()

        for name, service in stack["services"].items():
            assert "container_name" not in service, name
            assert "restart" not in service, name
            assert "depends_on" not in service, name
            assert "build" not in service, name

    def test_no_blue_green_generation_services_remain(self):
        services = _stack()["services"]

        assert "worker" in services
        assert "worker-blue" not in services
        assert "worker-green" not in services

    def test_bind_mounts_are_absolute(self):
        stack = _stack()
        declared_volumes = set(stack["volumes"])

        for volume in stack["x-demetra-app"]["volumes"]:
            source = volume.split(":")[0]
            assert source in declared_volumes or source.startswith(("/", "${DEPLOY_HOST_CHECKOUT")), volume

    def test_postgres_reads_its_credentials_from_the_env_file(self):
        postgres = _stack()["services"]["postgres"]

        assert postgres["env_file"] == ".env.docker"
        assert "environment" not in postgres

    def test_app_services_share_the_overlay_network(self):
        network = _stack()["networks"]["default"]

        assert network["driver"] == "overlay"
        assert network["name"] == stack_network()

    def test_the_stack_network_accepts_standalone_one_shot_containers(self):
        network = _stack()["networks"]["default"]

        # The migration one-shot and the manual deploy lock join the overlay
        # with `docker run --network`, which Swarm rejects unless it is
        # attachable.
        assert network["attachable"] is True

    def test_postgres_is_not_published_to_the_host(self):
        postgres = _stack()["services"]["postgres"]

        # Swarm publishes through the ingress mesh on every host interface, so
        # a published database port would expose it beyond the stack network.
        assert "ports" not in postgres

    def test_named_volumes_keep_the_compose_project_names(self):
        volumes = _stack()["volumes"]

        assert {name: volume["name"] for name, volume in volumes.items()} == {
            "postgres_data": "demetra_postgres_data",
            "redis_data": "demetra_redis_data",
            "app_data": "demetra_app_data",
        }

    def test_deployer_runs_as_its_own_stack_on_the_app_network(self):
        deployer_stack = yaml.safe_load(DEPLOYER_STACK_PATH.read_text())
        deployer = deployer_stack["services"]["deployer"]

        assert list(deployer_stack["services"]) == ["deployer"]
        assert deployer_stack["networks"]["demetra"]["external"] is True
        assert deployer_stack["networks"]["demetra"]["name"] == stack_network()
        assert deployer_stack["volumes"]["deployer_data"]["name"] == "demetra_deployer_data"
        assert deployer["entrypoint"] == ["python", "-m", "demetra.deployer"]
        assert deployer["user"] == "root"
