from pathlib import Path
from typing import Any

import yaml


COMPOSE_PATH = Path(__file__).resolve().parents[1] / "docker-compose.yaml"
LANGSMITH_ENV_DEFAULTS: dict[str, str] = {
    "LANGSMITH_TRACING": "false",
    "LANGSMITH_ENDPOINT": "https://api.smith.langchain.com",
    "LANGSMITH_API_KEY": "",
    "LANGSMITH_PROJECT": "Demetra",
}
OPENCODE_SERVICES = ("api", "worker-blue", "worker-green", "watcher")
WORKER_SERVICES = ("worker-blue", "worker-green")


def _load_compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_PATH.read_text())


def _expected_interpolation(key: str) -> str:
    return f"${{{key}:-{LANGSMITH_ENV_DEFAULTS[key]}}}"


class TestDockerComposeLangSmithEnv:
    def test_langsmith_keys_interpolated_from_host(self):
        env_anchor = _load_compose()["x-demetra-env"]

        for key, default in LANGSMITH_ENV_DEFAULTS.items():
            assert env_anchor[key] == f"${{{key}:-{default}}}"

    def test_langsmith_keys_keep_existing_env_anchor_entries(self):
        env_anchor = _load_compose()["x-demetra-env"]

        assert env_anchor["DB_HOST"] == "postgres"
        assert env_anchor["REDIS_URL"] == "redis://redis:6379/1"

    def test_opencode_services_merge_the_env_anchor(self):
        compose = _load_compose()

        for service_name in OPENCODE_SERVICES:
            environment = compose["services"][service_name]["environment"]
            for key in LANGSMITH_ENV_DEFAULTS:
                assert environment[key] == _expected_interpolation(key)


class TestDockerComposeWatcherService:
    """The merged daemon polls every source but runs no privileged work itself."""

    def test_watcher_runs_the_merged_daemon_entrypoint(self):
        watcher = _load_compose()["services"]["watcher"]

        assert watcher["command"] == ["python", "-m", "demetra.watcher"]

    def test_watcher_stays_an_unprivileged_app_container(self):
        watcher = _load_compose()["services"]["watcher"]

        assert "user" not in watcher
        assert "pid" not in watcher
        assert "cap_add" not in watcher
        assert "entrypoint" not in watcher

    def test_watcher_does_not_mount_the_docker_socket_or_the_host_checkout(self):
        watcher = _load_compose()["services"]["watcher"]
        checkout = "${DEPLOY_HOST_CHECKOUT:-/home/manti/www/demetra}"

        assert "/var/run/docker.sock:/var/run/docker.sock" not in watcher["volumes"]
        assert f"{checkout}:{checkout}" not in watcher["volumes"]

    def test_watcher_does_not_carry_the_deploy_state_volume(self):
        watcher = _load_compose()["services"]["watcher"]

        assert not any(volume.startswith("demetra_deployer_data:") for volume in watcher["volumes"])

    def test_watcher_does_not_carry_the_git_or_ssh_credentials(self):
        watcher = _load_compose()["services"]["watcher"]

        for credential in (".keys/.ssh", ".keys/.gnupg", ".keys/.gitconfig", ".keys/.git-credentials"):
            assert not any(volume.startswith(f"{credential}:") for volume in watcher["volumes"])

    def test_watcher_only_mounts_the_gh_login_it_polls_with(self):
        watcher = _load_compose()["services"]["watcher"]

        assert ".keys/gh/hosts.yml:/home/demetra/.config/gh/hosts.yml" in watcher["volumes"]

    def test_watcher_does_not_carry_deploy_configuration(self):
        environment = _load_compose()["services"]["watcher"]["environment"]

        assert "DEPLOY_HOST_CHECKOUT" not in environment
        assert "DOCKER_PATH" not in environment
        assert "DEPLOY_STATE_PATH" not in environment

    def test_watcher_waits_for_the_shared_app_dependencies(self):
        watcher = _load_compose()["services"]["watcher"]

        assert watcher["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
        assert watcher["depends_on"]["postgres"]["condition"] == "service_healthy"
        assert watcher["depends_on"]["redis"]["condition"] == "service_healthy"

    def test_the_separate_listener_and_deployer_services_are_gone(self):
        services = _load_compose()["services"]

        assert "listener" not in services
        assert "deployer" not in services


class TestDockerComposeDeployWorkerService:
    """Run the deploy job on its own privileged queue and container."""

    def test_deploy_worker_consumes_only_the_deploy_queue(self):
        deploy_worker = _load_compose()["services"]["deploy-worker"]

        assert deploy_worker["command"] == ["python", "-m", "demetra.worker", "--queues", "deploy"]

    def test_deploy_worker_runs_as_root_with_the_deploy_privileges(self):
        deploy_worker = _load_compose()["services"]["deploy-worker"]

        assert deploy_worker["user"] == "root"
        assert deploy_worker["entrypoint"] == ""
        assert deploy_worker["pid"] == "host"
        assert "SYS_ADMIN" in deploy_worker["cap_add"]

    def test_deploy_worker_mounts_the_docker_socket_the_checkout_and_the_state_volume(self):
        deploy_worker = _load_compose()["services"]["deploy-worker"]
        checkout = "${DEPLOY_HOST_CHECKOUT:-/home/manti/www/demetra}"

        assert "/var/run/docker.sock:/var/run/docker.sock" in deploy_worker["volumes"]
        assert f"{checkout}:{checkout}" in deploy_worker["volumes"]
        assert "demetra_deployer_data:/var/lib/demetra/" in deploy_worker["volumes"]

    def test_deploy_worker_does_not_mount_the_app_home_volume(self):
        deploy_worker = _load_compose()["services"]["deploy-worker"]

        assert not any(volume.startswith("demetra_app_data:") for volume in deploy_worker["volumes"])

    def test_redis_is_not_published_to_the_host(self):
        assert "ports" not in _load_compose()["services"]["redis"]


class TestDockerComposeWorkerSlots:
    def test_both_generations_come_from_the_shared_worker_anchor(self):
        compose = _load_compose()
        anchor = compose["x-demetra-worker"]

        assert "worker" not in compose["services"]
        for service in WORKER_SERVICES:
            definition = compose["services"][service]
            assert definition["image"] == anchor["image"]
            assert definition["command"] == anchor["command"]
            assert definition["stop_grace_period"] == anchor["stop_grace_period"]
            assert definition["deploy"]["replicas"] == 4

    def test_slot_logs_use_the_worker_log(self):
        compose = _load_compose()

        assert compose["services"]["worker-blue"]["environment"]["LOG_PATH"] == "/var/log/demetra/worker.log"
        assert compose["services"]["worker-green"]["environment"]["LOG_PATH"] == "/var/log/demetra/worker.log"

    def test_slot_services_wait_for_the_migration(self):
        compose = _load_compose()

        for service in WORKER_SERVICES:
            assert compose["services"][service]["depends_on"]["migrate"]["condition"] == (
                "service_completed_successfully"
            )


class TestDockerComposeWorkerSwapService:
    def test_runs_the_manual_swap_entrypoint_from_the_built_image(self):
        service = _load_compose()["services"]["worker-swap"]

        assert service["image"] == "mantiby/demetra:latest"
        assert service["command"][:3] == ["python", "-m", "demetra.worker_swap"]
        assert service["command"][3] == "--checkout"
        assert service["command"][4] == "${DEPLOY_HOST_CHECKOUT:-/home/manti/www/demetra}"

    def test_shares_the_deployer_state_and_the_host_docker_socket(self):
        service = _load_compose()["services"]["worker-swap"]

        assert "demetra_deployer_data:/var/lib/demetra/" in service["volumes"]
        assert "/var/run/docker.sock:/var/run/docker.sock" in service["volumes"]
        assert service["environment"]["DEPLOY_STATE_PATH"] == (
            "${DEPLOY_STATE_PATH:-/var/lib/demetra/deployer-state.json}"
        )
        assert service["environment"]["DOCKER_PATH"] == "/usr/local/bin/docker"

    def test_is_a_root_one_shot_that_does_not_replace_the_deployer(self):
        service = _load_compose()["services"]["worker-swap"]

        assert service["user"] == "root"
        assert service["entrypoint"] == ""
        assert service["restart"] == "no"
        assert "deployer" not in service["command"]

    def test_bootstrap_one_shot_runs_the_slot_aware_entrypoint(self):
        swap = _load_compose()["services"]["worker-swap"]
        bootstrap = _load_compose()["services"]["worker-bootstrap"]

        assert bootstrap["command"][:3] == ["python", "-m", "demetra.worker_swap"]
        assert bootstrap["command"][-1] == "--bootstrap"
        for key in ("image", "entrypoint", "user", "restart", "volumes", "depends_on"):
            assert bootstrap[key] == swap[key]
