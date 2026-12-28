import json
import os
import re
import subprocess
import time
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from redis.exceptions import RedisError

from demetra.library.exceptions import DeployStateError
from demetra.library.models import DeployState, DeployStatus
from demetra.services.daemons.deployer import (
    CI_STATUS_FAILED,
    CI_STATUS_PASSED,
    CI_STATUS_PENDING,
    CI_STATUS_UNKNOWN,
    DEPLOY_IMAGE,
    DEPLOY_JOB_FAILURE_TTL,
    DEPLOY_JOB_RESULT_TTL,
    IMAGE_REVISION_LABEL,
    NO_LABEL_VALUE,
    PRE_LOCK_REMOTE_READS,
    RECREATE_REVISION_WAITS,
    RECREATE_STEP_BUDGET,
    STACK_WAIT_BUDGET,
    STATUS_PUBLICATION_QUERIES,
    acquire_deploy_lock,
    build_deploy_steps,
    checkout_has_no_local_changes,
    checkout_matches_sha,
    checkout_owner_prefix,
    clear_ci_failure,
    combine_check_run_pages,
    default_state_path,
    deploy_job_timeout,
    deploy_lock_timeout,
    enqueue_deploy_cycle,
    get_checkout_head_sha,
    get_ci_status,
    get_origin_repository,
    get_remote_master_sha,
    get_running_revision,
    get_running_worker_revision,
    is_deploy_cycle_pending,
    load_state,
    parse_remote_sha,
    parse_repository_slug,
    publish_worker_deploy_status,
    record_ci_failure,
    recreate_deployer,
    recreate_deployer_command,
    run_deploy,
    run_deploy_cycle,
    run_deploy_step,
    save_state,
    should_deploy,
    summarize_check_runs,
    update_deploy_state,
)
from demetra.services.daemons.swarm import (
    DEPLOYER_STACK_NAME,
    REVISION_WAIT_TIMEOUT,
    image_tag,
)
from demetra.settings import DEPLOY


SHA = "a" * 40
OTHER_SHA = "b" * 40


class TestParseRemoteSha:
    def test_parses_the_first_column(self):
        assert parse_remote_sha(f"{SHA}\trefs/heads/master") == SHA

    def test_returns_none_for_empty_output(self):
        assert parse_remote_sha("") is None
        assert parse_remote_sha("   \n") is None


class TestParseRepositorySlug:
    def test_parses_ssh_remote(self):
        assert parse_repository_slug("git@github.com:manti-by/demetra.git") == "manti-by/demetra"

    def test_parses_remote_without_suffix(self):
        assert parse_repository_slug("https://github.com/manti-by/demetra") == "manti-by/demetra"

    def test_returns_none_for_empty_url(self):
        assert parse_repository_slug("") is None


class TestGetRemoteMasterSha:
    @pytest.mark.asyncio
    async def test_returns_the_remote_commit(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, f"{SHA}\trefs/heads/master", "")
            result = await get_remote_master_sha(checkout_path=Path("/tmp/checkout"))
        assert result == SHA

    @pytest.mark.asyncio
    async def test_returns_none_on_error(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (1, "", "fatal: unable to access")
            result = await get_remote_master_sha(checkout_path=Path("/tmp/checkout"))
        assert result is None


class TestGetCheckoutHeadSha:
    @pytest.mark.asyncio
    async def test_returns_the_checked_out_commit(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, f"{SHA}\n", "")
            result = await get_checkout_head_sha(checkout_path=Path("/tmp/checkout"))
        assert result == SHA

    @pytest.mark.asyncio
    async def test_bounds_the_read_by_the_step_timeout(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, f"{SHA}\n", "")
            await get_checkout_head_sha(checkout_path=Path("/tmp/checkout"))
        assert mock_run.call_args.kwargs["timeout"] == DEPLOY["step_timeout"]

    @pytest.mark.asyncio
    async def test_returns_none_on_error(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (128, "", "fatal: not a git repository")
            result = await get_checkout_head_sha(checkout_path=Path("/tmp/checkout"))
        assert result is None


class TestGetRunningRevision:
    @pytest.mark.asyncio
    async def test_reads_the_revision_of_this_stacks_api_service(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [SHA]
            result = await get_running_revision(checkout_path=Path("/tmp/checkout"))

        assert result == SHA
        mock_revisions.assert_awaited_once_with(checkout_path=Path("/tmp/checkout"), service="api")

    @pytest.mark.asyncio
    async def test_returns_none_without_a_running_container(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = []
            assert await get_running_revision(checkout_path=Path("/tmp/checkout")) is None

    @pytest.mark.asyncio
    async def test_returns_none_when_the_label_is_absent(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [NO_LABEL_VALUE]
            assert await get_running_revision(checkout_path=Path("/tmp/checkout")) is None

    @pytest.mark.asyncio
    async def test_returns_none_for_a_mixed_rolling_update(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [SHA, OTHER_SHA]
            assert await get_running_revision(checkout_path=Path("/tmp/checkout")) is None


class TestCheckoutHasNoLocalChanges:
    @pytest.mark.asyncio
    async def test_true_for_a_clean_working_tree(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "", "")
            assert await checkout_has_no_local_changes(checkout_path=Path("/tmp/checkout")) is True

    @pytest.mark.asyncio
    async def test_false_when_an_untracked_file_would_ship(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "?? demetra/patch.py\n", "")
            assert await checkout_has_no_local_changes(checkout_path=Path("/tmp/checkout")) is False

    @pytest.mark.asyncio
    async def test_reads_the_status_without_listing_ignored_files(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "", "")
            await checkout_has_no_local_changes(checkout_path=Path("/tmp/checkout"))
        assert "--ignored" not in mock_run.call_args.kwargs["command"]

    @pytest.mark.asyncio
    async def test_false_when_the_status_cannot_be_read(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (128, "", "fatal: not a git repository")
            assert await checkout_has_no_local_changes(checkout_path=Path("/tmp/checkout")) is False


class TestGetOriginRepository:
    @pytest.mark.asyncio
    async def test_resolves_the_origin_slug(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "https://github.com/manti-by/demetra.git\n", "")
            result = await get_origin_repository(checkout_path=Path("/tmp/checkout"))
        assert result == "manti-by/demetra"

    @pytest.mark.asyncio
    async def test_returns_none_on_error(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (1, "", "error: No such remote 'origin'")
            result = await get_origin_repository(checkout_path=Path("/tmp/checkout"))
        assert result is None


class TestSummarizeCheckRuns:
    def test_pending_without_check_runs(self):
        assert summarize_check_runs(payload={"total_count": 0, "check_runs": []}) == CI_STATUS_PENDING

    def test_pending_while_a_run_is_not_completed(self):
        payload = {
            "check_runs": [
                {"status": "completed", "conclusion": "success"},
                {"status": "in_progress", "conclusion": None},
            ]
        }
        assert summarize_check_runs(payload=payload) == CI_STATUS_PENDING

    def test_failed_when_a_run_failed(self):
        payload = {"check_runs": [{"status": "completed", "conclusion": "failure"}]}
        assert summarize_check_runs(payload=payload) == CI_STATUS_FAILED

    def test_neutral_and_skipped_count_as_success(self):
        payload = {
            "check_runs": [
                {"status": "completed", "conclusion": "neutral"},
                {"status": "completed", "conclusion": "skipped"},
                {"status": "completed", "conclusion": "success"},
            ]
        }
        assert summarize_check_runs(payload=payload) == CI_STATUS_PASSED


class TestGetCiStatus:
    @pytest.mark.asyncio
    async def test_reads_the_check_runs(self):
        payload = {"check_runs": [{"status": "completed", "conclusion": "success"}]}
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, json.dumps(payload), "")
            result = await get_ci_status(sha=SHA, repository="manti-by/demetra")
        assert result == CI_STATUS_PASSED

    @pytest.mark.asyncio
    async def test_reads_every_page_of_check_runs(self):
        first_page = {"check_runs": [{"status": "completed", "conclusion": "success"}]}
        second_page = {"check_runs": [{"status": "completed", "conclusion": "failure"}]}
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, json.dumps([first_page, second_page]), "")
            result = await get_ci_status(sha=SHA, repository="manti-by/demetra")
        assert result == CI_STATUS_FAILED
        command = mock_run.call_args.kwargs["command"]
        assert "--paginate" in command
        assert "--slurp" in command

    @pytest.mark.asyncio
    async def test_reports_unknown_when_the_api_call_fails(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (1, "", "HTTP 404")
            result = await get_ci_status(sha=SHA, repository="manti-by/demetra")
        assert result == CI_STATUS_UNKNOWN

    @pytest.mark.asyncio
    async def test_reports_unknown_on_unparsable_output(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "not json", "")
            result = await get_ci_status(sha=SHA, repository="manti-by/demetra")
        assert result == CI_STATUS_UNKNOWN

    @pytest.mark.asyncio
    async def test_reports_unknown_for_a_non_object_payload(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "null", "")
            result = await get_ci_status(sha=SHA, repository="manti-by/demetra")
        assert result == CI_STATUS_UNKNOWN


class TestCombineCheckRunPages:
    def test_merges_the_runs_of_every_page(self):
        pages = [
            {"check_runs": [{"status": "completed", "conclusion": "success"}]},
            {"check_runs": [{"status": "in_progress", "conclusion": None}]},
        ]

        assert combine_check_run_pages(pages=pages) == {
            "check_runs": [
                {"status": "completed", "conclusion": "success"},
                {"status": "in_progress", "conclusion": None},
            ]
        }

    def test_skips_pages_that_are_not_objects(self):
        assert combine_check_run_pages(pages=[None, {"check_runs": []}]) == {"check_runs": []}


class TestShouldDeploy:
    def test_false_for_the_deployed_commit(self):
        state = DeployState(last_deployed_sha=SHA)
        assert should_deploy(state=state, sha=SHA, now=state.last_deploy_at + DEPLOY["min_interval"]) is False

    def test_false_within_the_minimum_interval(self):
        state = DeployState(last_deployed_sha=OTHER_SHA, last_deploy_at=1000.0)
        assert should_deploy(state=state, sha=SHA, now=1000.0 + DEPLOY["min_interval"] - 1) is False

    def test_true_after_the_minimum_interval(self):
        state = DeployState(last_deployed_sha=OTHER_SHA, last_deploy_at=1000.0)
        assert should_deploy(state=state, sha=SHA, now=1000.0 + DEPLOY["min_interval"]) is True


class TestDeployState:
    def test_writes_state_atomically_without_leaving_temporary_files(self, tmp_path: Path):
        state_path = tmp_path / "state.json"

        save_state(path=state_path, state=DeployState(last_deployed_sha=OTHER_SHA))

        assert load_state(path=state_path).last_deployed_sha == OTHER_SHA
        assert list(tmp_path.glob(".*.tmp")) == []

    def test_a_failed_write_leaves_the_previous_state_intact_and_reports_the_failure(self, tmp_path: Path):
        state_path = tmp_path / "state.json"
        save_state(path=state_path, state=DeployState(last_deployed_sha=OTHER_SHA))

        with (
            patch("demetra.services.daemons.deploy_support.Path.write_text", side_effect=OSError("disk full")),
            pytest.raises(DeployStateError),
        ):
            save_state(path=state_path, state=DeployState(last_deployed_sha=SHA))

        assert load_state(path=state_path).last_deployed_sha == OTHER_SHA
        assert list(tmp_path.glob(".*.tmp")) == []

    def test_missing_file_is_an_empty_state(self, tmp_path: Path):
        assert load_state(path=tmp_path / "missing.json") == DeployState()

    def test_corrupt_file_is_an_empty_state(self, tmp_path: Path):
        state_path = tmp_path / "deployer-state.json"
        state_path.write_text("{not json")

        assert load_state(path=state_path) == DeployState()

    def test_coerces_a_malformed_timestamp(self):
        state = DeployState.from_payload({"last_deployed_sha": SHA, "last_deploy_at": "not a number"})

        assert state.last_deployed_sha == SHA
        assert state.last_deploy_at == 0.0

    @pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
    def test_rejects_a_non_finite_timestamp(self, value):
        state = DeployState.from_payload({"last_deploy_at": value})

        assert state.last_deploy_at == 0.0

    def test_reads_the_pending_recreate_flag(self):
        assert DeployState.from_payload({"pending_recreate": True}).pending_recreate is True
        assert DeployState.from_payload({}).pending_recreate is False

    def test_ignores_the_retired_worker_generation_fields(self):
        state = DeployState.from_payload(
            {
                "last_deployed_sha": SHA,
                "worker_slot": "green",
                "draining_workers": {"container-1": 123.5},
                "staging_image_ids": ["sha256:a"],
                "staging_worker_ids": ["c1"],
            }
        )

        assert state.last_deployed_sha == SHA
        assert state == DeployState(last_deployed_sha=SHA)

    def test_a_non_object_payload_is_an_empty_state(self, tmp_path: Path):
        state_path = tmp_path / "deployer-state.json"
        state_path.write_text("null")

        assert load_state(path=state_path) == DeployState()


class TestDefaultStatePath:
    def test_uses_the_configured_path(self, monkeypatch):
        monkeypatch.setitem(DEPLOY, "state_path", Path("/custom/state.json"))

        assert default_state_path() == Path("/custom/state.json")

    def test_defaults_to_the_deployer_volume_not_the_app_home(self, monkeypatch):
        monkeypatch.setitem(DEPLOY, "state_path", None)

        state_path = default_state_path()

        assert state_path == Path("/var/lib/demetra/deployer-state.json")
        assert state_path.parent == Path("/var/lib/demetra")


class TestBuildDeploySteps:
    def test_pulls_builds_migrates_and_rolls_the_stack(self):
        steps = build_deploy_steps(checkout_path=Path("/srv/checkout"))
        names = [name for name, _ in steps]

        assert names == ["pull", "build", "migrate", "stack", "react_build", "nginx_reload"]

    def test_pull_is_fast_forward_only(self):
        pull = dict(build_deploy_steps(checkout_path=Path("/srv/checkout")))["pull"]

        assert pull[-2:] == ["pull", "--ff-only"]
        assert any(arg == f"safe.directory={Path('/srv/checkout')}" for arg in pull)

    def test_uses_no_compose_command(self):
        steps = build_deploy_steps(checkout_path=Path("/srv/checkout"))

        for _, command in steps:
            assert "compose" not in command

    def test_builds_from_an_absolute_context(self):
        build = dict(build_deploy_steps(checkout_path=Path("/srv/checkout")))["build"]

        assert build[-1] == str(Path("/srv/checkout"))
        assert "." not in build

    def test_builds_and_labels_the_commit_tag(self):
        build = dict(build_deploy_steps(checkout_path=Path("/srv/checkout"), sha=SHA))["build"]

        tags = [build[index + 1] for index, arg in enumerate(build) if arg == "--tag"]
        assert tags == [DEPLOY_IMAGE, image_tag(sha=SHA)]
        assert build[build.index("--label") + 1] == f"{IMAGE_REVISION_LABEL}={SHA}"

    def test_omits_the_commit_tag_without_a_gated_commit(self):
        build = dict(build_deploy_steps(checkout_path=Path("/srv/checkout")))["build"]

        assert "--label" not in build
        assert [build[index + 1] for index, arg in enumerate(build) if arg == "--tag"] == [DEPLOY_IMAGE]


class TestCheckoutOwnerPrefix:
    def test_drops_to_the_checkout_owner_when_running_as_root(self, tmp_path: Path):
        owner = tmp_path.stat()

        with patch("demetra.services.daemons.deployer.os.geteuid", return_value=0):
            prefix = checkout_owner_prefix(checkout_path=tmp_path)

        assert prefix == ["setpriv", f"--reuid={owner.st_uid}", f"--regid={owner.st_gid}", "--clear-groups"]

    def test_is_empty_for_a_non_root_daemon(self, tmp_path: Path):
        with patch("demetra.services.daemons.deployer.os.geteuid", return_value=1000):
            assert checkout_owner_prefix(checkout_path=tmp_path) == []

    def test_pull_runs_as_the_checkout_owner(self, tmp_path: Path):
        with patch("demetra.services.daemons.deployer.os.geteuid", return_value=0):
            pull = dict(build_deploy_steps(checkout_path=tmp_path))["pull"]

        assert pull[0] == "setpriv"
        assert "--clear-groups" in pull


class TestDeployLockTimeout:
    def test_covers_every_step_the_api_convergence_poll_and_the_status_queries(self):
        steps = build_deploy_steps(checkout_path=Path("/srv/checkout"))
        status_queries = STATUS_PUBLICATION_QUERIES * DEPLOY["step_timeout"]

        expected = (
            (len(steps) + 1 + STACK_WAIT_BUDGET) * DEPLOY["step_timeout"] + REVISION_WAIT_TIMEOUT + status_queries
        )
        assert deploy_lock_timeout(checkout_path=Path("/srv/checkout")) == expected

    def test_budgets_the_post_pull_head_read(self):
        steps = build_deploy_steps(checkout_path=Path("/srv/checkout"))

        assert deploy_lock_timeout(checkout_path=Path("/srv/checkout")) > len(steps) * DEPLOY["step_timeout"]


class TestDeployJobTimeout:
    def test_covers_the_lock_budget_the_reads_and_both_self_updates(self):
        checkout_path = Path("/srv/checkout")
        step = DEPLOY["step_timeout"]
        recreate = RECREATE_STEP_BUDGET * step + RECREATE_REVISION_WAITS * REVISION_WAIT_TIMEOUT

        expected = deploy_lock_timeout(checkout_path=checkout_path) + PRE_LOCK_REMOTE_READS * step + 2 * recreate
        assert deploy_job_timeout(checkout_path=checkout_path) == expected


class TestAcquireDeployLock:
    def test_returns_none_when_another_deploy_holds_the_lock(self):
        with patch("demetra.services.daemons.deployer.connection") as mock_connection:
            mock_connection.lock.return_value.acquire.return_value = False
            assert acquire_deploy_lock(checkout_path=Path("/srv/checkout"), blocking=False) is None

    def test_uses_the_deploy_lock_name_and_ttl(self):
        with patch("demetra.services.daemons.deployer.connection") as mock_connection:
            mock_connection.lock.return_value.acquire.return_value = True
            lock = acquire_deploy_lock(checkout_path=Path("/srv/checkout"), blocking=True)

        assert lock is mock_connection.lock.return_value
        assert mock_connection.lock.call_args.args[0] == "demetra:deployer"
        assert mock_connection.lock.call_args.kwargs["timeout"] == deploy_lock_timeout(
            checkout_path=Path("/srv/checkout")
        )


class TestUpdateDeployState:
    def test_reloads_the_shared_state_before_applying_the_mutation(self, tmp_path: Path):
        state_path = tmp_path / "state.json"
        save_state(path=state_path, state=DeployState(last_deployed_sha=SHA, last_deploy_at=123.5))
        lock = MagicMock()

        with patch("demetra.services.daemons.deployer.acquire_deploy_lock", return_value=lock) as mock_acquire:
            update_deploy_state(
                checkout_path=Path("/srv/checkout"),
                state_path=state_path,
                update=partial(record_ci_failure, sha=OTHER_SHA, failure="CI checks failed"),
            )

        mock_acquire.assert_called_once_with(checkout_path=Path("/srv/checkout"), blocking=False)
        lock.release.assert_called_once_with()
        state = load_state(path=state_path)
        assert state.last_deployed_sha == SHA
        assert state.last_deploy_at == 123.5
        assert state.last_failed_sha == OTHER_SHA

    def test_skips_the_write_when_another_deploy_holds_the_lock(self, tmp_path: Path):
        state_path = tmp_path / "state.json"
        save_state(path=state_path, state=DeployState(last_deployed_sha=SHA))

        with patch("demetra.services.daemons.deployer.acquire_deploy_lock", return_value=None):
            update_deploy_state(
                checkout_path=Path("/srv/checkout"),
                state_path=state_path,
                update=partial(clear_ci_failure, sha=SHA),
            )

        assert load_state(path=state_path).last_deployed_sha == SHA

    def test_clears_only_the_failure_of_the_green_commit(self):
        state = DeployState(last_failed_sha=SHA, last_error="CI checks failed")
        clear_ci_failure(state, sha=OTHER_SHA)

        assert state.last_failed_sha == SHA
        clear_ci_failure(state, sha=SHA)

        assert state.last_failed_sha is None
        assert state.last_error is None


class TestRunDeploy:
    @pytest.fixture
    def deploy_mocks(self):
        with (
            patch("demetra.services.daemons.deployer.run_deploy_step", new_callable=AsyncMock) as mock_step,
            patch("demetra.services.daemons.deployer.checkout_matches_sha", new_callable=AsyncMock) as mock_match,
            patch("demetra.services.daemons.deployer.deploy_stack", new_callable=AsyncMock) as mock_stack,
            patch(
                "demetra.services.daemons.deployer.wait_for_revision",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_revision,
            patch(
                "demetra.services.daemons.deployer.wait_for_service",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_service,
        ):
            mock_step.return_value = True
            mock_match.return_value = True
            mock_stack.return_value = True
            yield {
                "step": mock_step,
                "match": mock_match,
                "stack": mock_stack,
                "revision": mock_revision,
                "service": mock_service,
            }

    async def _run(self) -> tuple[bool, str | None]:
        return await run_deploy(checkout_path=Path("/srv/checkout"), sha=SHA)

    @pytest.mark.asyncio
    async def test_runs_every_step_in_order(self, deploy_mocks):
        succeeded, applied = await self._run()

        assert succeeded is True
        assert applied == SHA
        names = [call.kwargs["name"] for call in deploy_mocks["step"].await_args_list]
        assert names == ["pull", "build", "migrate", "react_build", "nginx_reload"]

    @pytest.mark.asyncio
    async def test_rolls_the_stack_between_the_migration_and_the_react_build(self, deploy_mocks):
        events: list[str] = []

        async def _step(*, name, command, checkout_path):
            events.append(name)
            return True

        async def _stack(*, checkout_path, image):
            events.append("stack")
            return True

        deploy_mocks["step"].side_effect = _step
        deploy_mocks["stack"].side_effect = _stack

        await self._run()

        assert events == ["pull", "build", "migrate", "stack", "react_build", "nginx_reload"]
        deploy_mocks["stack"].assert_awaited_once_with(checkout_path=Path("/srv/checkout"), image=image_tag(sha=SHA))

    @pytest.mark.asyncio
    async def test_waits_for_the_api_to_converge_on_the_gated_commit(self, deploy_mocks):
        await self._run()

        deploy_mocks["revision"].assert_awaited_once_with(checkout_path=Path("/srv/checkout"), service="api", sha=SHA)

    @pytest.mark.asyncio
    async def test_waits_for_postgres_before_the_migration(self, deploy_mocks):
        await self._run()

        deploy_mocks["service"].assert_awaited_once_with(
            checkout_path=Path("/srv/checkout"), service="postgres", timeout=REVISION_WAIT_TIMEOUT, healthy=True
        )

    @pytest.mark.asyncio
    async def test_aborts_without_migrating_when_postgres_never_starts(self, deploy_mocks):
        deploy_mocks["service"].return_value = False

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied is None
        assert [call.kwargs["name"] for call in deploy_mocks["step"].await_args_list] == ["pull", "build"]

    @pytest.mark.asyncio
    async def test_aborts_when_the_stack_cannot_be_deployed(self, deploy_mocks):
        deploy_mocks["stack"].return_value = False

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied is None
        assert [call.kwargs["name"] for call in deploy_mocks["step"].await_args_list] == [
            "pull",
            "build",
            "migrate",
        ]
        deploy_mocks["revision"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stops_at_the_first_required_failure(self, deploy_mocks):
        deploy_mocks["step"].side_effect = [True, False]

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied is None
        assert deploy_mocks["step"].await_count == 2
        deploy_mocks["stack"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_continues_after_a_failed_nginx_reload(self, deploy_mocks):
        deploy_mocks["step"].side_effect = [True, True, True, True, False]

        succeeded, applied = await self._run()

        assert succeeded is True
        assert applied == SHA
        assert deploy_mocks["step"].await_count == 5

    @pytest.mark.asyncio
    async def test_keeps_the_applied_revision_when_a_later_step_fails(self, deploy_mocks):
        deploy_mocks["step"].side_effect = [True, True, True, False]

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied == SHA

    @pytest.mark.asyncio
    async def test_aborts_before_building_when_the_pull_checked_out_another_commit(self, deploy_mocks):
        deploy_mocks["match"].return_value = False

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied is None
        assert deploy_mocks["step"].await_count == 1

    @pytest.mark.asyncio
    async def test_aborts_when_the_api_does_not_converge(self, deploy_mocks):
        deploy_mocks["revision"].return_value = False

        succeeded, applied = await self._run()

        assert succeeded is False
        assert applied is None
        assert [call.kwargs["name"] for call in deploy_mocks["step"].await_args_list] == [
            "pull",
            "build",
            "migrate",
        ]


class TestCheckoutMatchesSha:
    @pytest.mark.asyncio
    async def test_true_when_the_checkout_holds_the_gated_commit(self):
        with (
            patch("demetra.services.daemons.deployer.get_checkout_head_sha", new_callable=AsyncMock) as mock_head,
            patch(
                "demetra.services.daemons.deployer.checkout_has_no_local_changes", new_callable=AsyncMock
            ) as mock_clean,
        ):
            mock_head.return_value = SHA
            mock_clean.return_value = True
            assert await checkout_matches_sha(checkout_path=Path("/srv/checkout"), sha=SHA) is True

    @pytest.mark.asyncio
    async def test_false_when_master_advanced_after_the_gate(self):
        with (
            patch("demetra.services.daemons.deployer.get_checkout_head_sha", new_callable=AsyncMock) as mock_head,
            patch(
                "demetra.services.daemons.deployer.checkout_has_no_local_changes", new_callable=AsyncMock
            ) as mock_clean,
        ):
            mock_head.return_value = OTHER_SHA
            mock_clean.return_value = True
            assert await checkout_matches_sha(checkout_path=Path("/srv/checkout"), sha=SHA) is False

    @pytest.mark.asyncio
    async def test_false_when_the_working_tree_carries_an_unchecked_change(self):
        with (
            patch("demetra.services.daemons.deployer.get_checkout_head_sha", new_callable=AsyncMock) as mock_head,
            patch(
                "demetra.services.daemons.deployer.checkout_has_no_local_changes", new_callable=AsyncMock
            ) as mock_clean,
        ):
            mock_head.return_value = SHA
            mock_clean.return_value = False
            assert await checkout_matches_sha(checkout_path=Path("/srv/checkout"), sha=SHA) is False


class TestRunDeployStep:
    @pytest.mark.asyncio
    async def test_true_on_a_zero_exit(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, "ok", "")
            assert await run_deploy_step(name="build", command=["docker"], checkout_path=Path("/srv")) is True

    @pytest.mark.asyncio
    async def test_false_on_a_non_zero_exit(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (1, "", "boom")
            assert await run_deploy_step(name="build", command=["docker"], checkout_path=Path("/srv")) is False

    @pytest.mark.asyncio
    async def test_false_when_the_process_cannot_start(self):
        with patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run:
            mock_run.side_effect = OSError("No such file or directory")
            assert await run_deploy_step(name="nginx_reload", command=["missing"], checkout_path=Path("/srv")) is False


class TestRecreateDeployer:
    @pytest.mark.asyncio
    async def test_returns_true_only_when_helper_stack_command_succeeds(self):
        with (
            patch("demetra.services.daemons.deployer.prune_deployer_helpers", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run,
            patch(
                "demetra.services.daemons.deployer.wait_for_helper_container",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_wait,
        ):
            mock_run.return_value = (0, "helper-id\n", "")
            assert await recreate_deployer(checkout_path=Path("/srv/checkout"), image=image_tag(sha=SHA)) is True

        mock_wait.assert_awaited_once_with(checkout_path=Path("/srv/checkout"), container_id="helper-id")

    @pytest.mark.asyncio
    async def test_returns_false_when_helper_stack_command_fails_after_launch(self):
        with (
            patch("demetra.services.daemons.deployer.prune_deployer_helpers", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run,
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_swarm,
            patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_logs,
        ):
            mock_run.return_value = (0, "helper-id\n", "")
            mock_swarm.side_effect = [(True, "1"), (True, "helper-id")]
            mock_logs.return_value = (0, "", "stack deploy failed")
            assert await recreate_deployer(checkout_path=Path("/srv/checkout"), image=image_tag(sha=SHA)) is False

    @pytest.mark.asyncio
    async def test_logs_and_returns_false_when_the_helper_fails_to_launch(self):
        with (
            patch("demetra.services.daemons.deployer.prune_deployer_helpers", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_run,
        ):
            mock_run.return_value = (1, "", "Cannot connect to the Docker daemon")
            assert await recreate_deployer(checkout_path=Path("/srv/checkout"), image=DEPLOY_IMAGE) is False


class TestMakefileParity:
    def _recipe(self, target: str) -> list[str]:
        makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text().splitlines()
        variables = {
            name: value
            for line in makefile
            if (match := re.match(r"^(?:export\s+)?([A-Z_]+)\s*[?:]?=\s*(.*)$", line))
            for name, value in [(match.group(1), match.group(2))]
        }
        recipe, in_target = [], False
        for line in makefile:
            if line.startswith(f"{target}:"):
                in_target = True
                continue
            if in_target and line.startswith("\t"):
                recipe.append(line.strip())
            elif in_target and line.strip():
                break
        expanded = []
        for command in recipe:
            for _ in range(5):
                command = re.sub(
                    r"\$\(([A-Z_]+)\)", lambda match: variables.get(match.group(1), match.group(0)), command
                )
            expanded.append(command.replace("$$", "$"))
        return expanded

    def test_deploy_recipe_runs_under_the_shared_deploy_lock(self):
        recipe = self._recipe("deploy")

        assert len(recipe) == 1
        assert recipe[0].endswith("deploy-steps")
        assert "demetra.deploy_lock" in recipe[0]

    def test_major_deploy_bootstraps_fresh_host_then_takes_the_shared_deploy_lock(self):
        recipe = self._recipe("deploy-major")
        bootstrap = " ".join(self._recipe("bootstrap-lock-infra"))
        fresh_host = " ".join(self._recipe("bootstrap-fresh-host"))

        assert len(recipe) == 2
        assert recipe[0] == "$(MAKE) bootstrap-lock-infra"
        assert "demetra.deploy_lock" in recipe[1]
        assert recipe[1].endswith("deploy-major-steps")
        assert "com.docker.stack.namespace=demetra" in bootstrap
        assert "fcntl.flock" in bootstrap
        assert "stack-infra-steps" in fresh_host
        assert "wait-for-redis" in fresh_host

    def test_patch_deploy_migrates_before_rolling_the_stack(self):
        recipe = self._recipe("deploy-steps")

        assert recipe.index("$(MAKE) one-shots-steps") < recipe.index("$(MAKE) stack-deploy-steps")
        assert "$(MAKE) stack-deploy-steps" in recipe
        assert "$(MAKE) deployer-stack-steps" in recipe
        assert not any("compose" in command for command in recipe)

    def test_the_manual_build_labels_the_commit_like_the_daemon(self):
        makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
        build = next(line for line in makefile.splitlines() if line.startswith("BUILD_IMAGE :="))

        assert "--label org.opencontainers.image.revision=$$(git rev-parse HEAD)" in build

    def test_major_deploy_stops_consumers_while_migrating_and_starts_app_afterwards(self):
        recipe = self._recipe("deploy-major-steps")
        infra = " ".join(self._recipe("stack-infra-steps"))
        consumers_stopped = " ".join(self._recipe("wait-for-consumers-stopped"))

        infra_index = recipe.index("$(MAKE) stack-infra-steps")
        migrate_index = recipe.index("$(MAKE) one-shots-steps")
        app_start_index = recipe.index("$(MAKE) stack-deploy-steps UPDATE_PARALLELISM=0 UPDATE_ORDER=stop-first")

        assert infra_index < migrate_index < app_start_index
        assert "DEPLOY_APP_REPLICAS=0" in infra
        assert "DEPLOY_WORKER_REPLICAS=0" in infra
        assert "wait-for-consumers-stopped" in infra
        assert "for service in api worker watcher listener rq-dashboard" in consumers_stopped
        assert "$(MAKE) react-build-steps" in recipe

    def test_major_deploy_refuses_to_run_next_to_the_old_compose_project(self):
        recipe = self._recipe("deploy-major-steps")
        check = " ".join(self._recipe("check-no-compose-project"))

        assert recipe[0] == "$(MAKE) check-no-compose-project"
        assert "com.docker.compose.project=demetra" in check
        assert "make docker-down" in check

    def test_waits_for_a_healthy_postgres_before_migrating(self):
        recipe = " ".join(self._recipe("wait-for-postgres"))

        assert "--filter health=healthy" in recipe
        assert "com.docker.swarm.service.name=demetra_postgres" in recipe

    def test_the_worker_grace_is_derived_from_the_job_timeout(self, tmp_path):
        from demetra.services.persistence.queue import queue

        makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
        stack = yaml.safe_load((Path(__file__).resolve().parents[1] / "docker-stack.yaml").read_text())
        stack_grace = str(stack["services"]["worker"]["stop_grace_period"]).split(":-")[-1].rstrip("}")

        assert "WORKER_STOP_GRACE_PERIOD ?=" in makefile
        assert "SUBPROCESS_TIMEOUT" in makefile
        assert stack_grace.endswith("s")
        assert int(stack_grace.removesuffix("s")) >= queue._default_timeout

        (tmp_path / "Makefile").write_text(makefile + "\nprint-worker-grace:\n\t@echo $(WORKER_STOP_GRACE_PERIOD)\n")
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in {"WORKER_STOP_GRACE_PERIOD", "WORKER_STOP_GRACE_SECONDS", "MAKEFLAGS", "MAKELEVEL"}
        }
        result = subprocess.run(
            ["make", "-s", "--no-print-directory", "print-worker-grace"],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0, result.stderr
        derived = result.stdout.strip().splitlines()[-1]
        assert derived.endswith("s")
        assert int(derived.removesuffix("s")) >= queue._default_timeout
        recipe = " ".join(self._recipe("wait-for-consumers-stopped"))
        assert "WORKER_STOP_GRACE_PERIOD%s" in recipe

    def test_stack_step_matches_the_makefile_stack_deploy_target_and_verifies_api_rollout(self):
        recipe = " ".join(self._recipe("stack-deploy-steps"))
        wait_api = " ".join(self._recipe("wait-for-api"))
        daemon_stack = dict(build_deploy_steps(checkout_path=Path("/srv/checkout")))["stack"]

        assert "docker stack config -c docker-stack.yaml" in recipe
        assert "docker stack deploy -c - --resolve-image never --prune demetra" in recipe
        assert "DEPLOY_UPDATE_PARALLELISM=1" in recipe
        assert "DEPLOY_UPDATE_ORDER=start-first" in recipe
        assert "wait-for-api" in recipe
        assert ".UpdateStatus.State" in wait_api
        assert "rollback_completed" in wait_api
        assert "demetra_api" in wait_api
        assert "demetra_worker" not in wait_api
        assert daemon_stack[-1] == "demetra"
        assert "--prune" in daemon_stack

    def test_migrate_step_matches_the_makefile_one_shot(self):
        recipe = " ".join(self._recipe("one-shots-steps"))
        daemon_migrate = dict(build_deploy_steps(checkout_path=Path("/srv/checkout"), sha=SHA))["migrate"]

        assert "docker run --rm --network demetra_default" in recipe
        assert "--env-file .env.docker" in recipe
        assert "mantiby/demetra:$(git rev-parse HEAD)" in recipe
        assert " ".join(daemon_migrate[-3:]) in recipe

    def test_no_force_recreate_target_remains(self):
        makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text()

        assert "force-recreate-steps" not in makefile

    def test_the_local_compose_up_leaves_the_deploy_worker_out(self):
        recipe = " ".join(self._recipe("docker-up"))

        assert recipe.endswith("api worker watcher rq-dashboard")
        assert "deploy-worker" not in recipe
        assert "listener" not in recipe

    def test_deployer_stack_step_matches_the_daemon_helper(self):
        recipe = " ".join(self._recipe("deployer-stack-steps"))
        command = recreate_deployer_command(checkout_path=Path("/srv/checkout"), image=image_tag(sha=SHA))
        script = command[-1]

        assert "docker stack config -c docker-stack-deployer.yaml" in recipe
        assert "demetra-deployer" in recipe
        assert script.endswith("demetra-deployer")


class TestRunDeployCycle:
    @pytest.fixture
    def cycle_mocks(self, tmp_path: Path):
        lock = MagicMock()
        lock.acquire.return_value = True
        with (
            patch("demetra.services.daemons.deployer.default_state_path", return_value=tmp_path / "state.json"),
            patch("demetra.services.daemons.deployer.get_remote_master_sha", new_callable=AsyncMock) as mock_remote,
            patch("demetra.services.daemons.deployer.get_running_revision", new_callable=AsyncMock) as mock_revision,
            patch("demetra.services.daemons.deployer.get_origin_repository", new_callable=AsyncMock) as mock_repo,
            patch("demetra.services.daemons.deployer.get_ci_status", new_callable=AsyncMock) as mock_ci,
            patch("demetra.services.daemons.deployer.run_deploy", new_callable=AsyncMock) as mock_deploy,
            patch("demetra.services.daemons.deployer.recreate_deployer", new_callable=AsyncMock) as mock_recreate,
            patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_list_revisions,
            patch(
                "demetra.services.daemons.deployer.wait_for_revision",
                new_callable=AsyncMock,
            ) as mock_wait_revision,
            patch("demetra.services.daemons.deployer.prune_deployer_helpers", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.requeue_abandoned_jobs", return_value=[]) as mock_requeue,
            patch(
                "demetra.services.daemons.deployer.publish_worker_deploy_status", new_callable=AsyncMock
            ) as mock_publish,
            patch("demetra.services.daemons.deployer.connection") as mock_connection,
        ):
            mock_remote.return_value = SHA
            mock_revision.return_value = None
            mock_repo.return_value = "manti-by/demetra"
            mock_ci.return_value = CI_STATUS_PASSED
            mock_deploy.return_value = (True, SHA)
            mock_recreate.return_value = True
            mock_list_revisions.return_value = []
            mock_wait_revision.return_value = True
            mock_connection.lock.return_value = lock
            yield {
                "remote": mock_remote,
                "revision": mock_revision,
                "ci": mock_ci,
                "deploy": mock_deploy,
                "recreate": mock_recreate,
                "list_revisions": mock_list_revisions,
                "wait_revision": mock_wait_revision,
                "requeue": mock_requeue,
                "lock": lock,
                "connection": mock_connection,
                "publish": mock_publish,
                "state_path": tmp_path / "state.json",
            }

    def _assert_deployed(self, mocks: dict, *, sha: str) -> None:
        call = mocks["deploy"].await_args
        assert call.kwargs["checkout_path"] == DEPLOY["host_checkout"]
        assert call.kwargs["sha"] == sha

    @pytest.mark.asyncio
    async def test_deploys_a_new_commit_once(self, cycle_mocks):
        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 1
        self._assert_deployed(mocks=cycle_mocks, sha=SHA)
        assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha == SHA

    @pytest.mark.asyncio
    async def test_recovers_jobs_left_by_a_killed_worker(self, cycle_mocks):
        cycle_mocks["requeue"].return_value = ["job-1"]

        await run_deploy_cycle()

        cycle_mocks["requeue"].assert_called_once_with()

    @pytest.mark.asyncio
    async def test_holds_a_lock_covering_the_whole_deploy(self, cycle_mocks):
        await run_deploy_cycle()

        lock_timeout = cycle_mocks["connection"].lock.call_args.kwargs["timeout"]
        assert lock_timeout == deploy_lock_timeout(checkout_path=DEPLOY["host_checkout"])
        assert lock_timeout > DEPLOY["step_timeout"]

    @pytest.mark.asyncio
    async def test_recreates_the_deployer_after_a_successful_deploy(self, cycle_mocks):
        def _check_state(*, checkout_path, image):
            assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha == SHA
            assert image == image_tag(sha=SHA)
            return True

        cycle_mocks["recreate"].side_effect = _check_state

        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_awaited_once_with(
            checkout_path=DEPLOY["host_checkout"], image=image_tag(sha=SHA)
        )

    @pytest.mark.asyncio
    async def test_does_not_recreate_the_deployer_after_a_failed_deploy(self, cycle_mocks):
        cycle_mocks["deploy"].return_value = (False, None)

        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_redeploy_the_same_commit(self, cycle_mocks):
        save_state(path=cycle_mocks["state_path"], state=DeployState(last_deployed_sha=SHA))

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_seeds_the_state_from_the_running_image_revision(self, cycle_mocks):
        cycle_mocks["revision"].return_value = OTHER_SHA

        await run_deploy_cycle()

        assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha == SHA

    @pytest.mark.asyncio
    async def test_leaves_the_commit_eligible_without_a_deployed_revision(self, cycle_mocks):
        cycle_mocks["revision"].return_value = None

        await run_deploy_cycle()

        self._assert_deployed(mocks=cycle_mocks, sha=SHA)
        assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha == SHA

    @pytest.mark.asyncio
    async def test_does_not_seed_from_a_deployed_revision_that_is_already_current(self, cycle_mocks):
        cycle_mocks["revision"].return_value = SHA

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_skips_the_deploy_while_ci_is_pending(self, cycle_mocks):
        cycle_mocks["ci"].return_value = CI_STATUS_PENDING

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_skips_the_deploy_when_ci_failed_and_records_the_failure(self, cycle_mocks):
        cycle_mocks["ci"].return_value = CI_STATUS_FAILED

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0
        assert load_state(path=cycle_mocks["state_path"]).last_failed_sha == SHA

    @pytest.mark.asyncio
    async def test_skips_the_deploy_when_the_check_runs_cannot_be_read(self, cycle_mocks):
        cycle_mocks["ci"].return_value = CI_STATUS_UNKNOWN

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0
        state = load_state(path=cycle_mocks["state_path"])
        assert state.last_failed_sha is None
        assert state.last_error is None

    @pytest.mark.asyncio
    async def test_a_read_failure_does_not_block_the_next_cycle(self, cycle_mocks):
        cycle_mocks["ci"].side_effect = [CI_STATUS_UNKNOWN, CI_STATUS_PASSED]

        await run_deploy_cycle()
        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 1
        assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha == SHA

    @pytest.mark.asyncio
    async def test_clears_a_stale_ci_failure_when_the_gate_turns_green(self, cycle_mocks):
        save_state(
            path=cycle_mocks["state_path"],
            state=DeployState(last_deployed_sha=OTHER_SHA, last_failed_sha=SHA, last_error="CI checks failed"),
        )

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 1
        state = load_state(path=cycle_mocks["state_path"])
        assert state.last_deployed_sha == SHA
        assert state.last_failed_sha is None
        assert state.last_error is None

    @pytest.mark.asyncio
    async def test_defers_the_deploy_when_master_moved_while_checking_ci(self, cycle_mocks):
        cycle_mocks["remote"].side_effect = [SHA, OTHER_SHA]

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_skips_the_deploy_when_another_deploy_holds_the_lock(self, cycle_mocks):
        cycle_mocks["lock"].acquire.return_value = False

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_failed_deploy_is_retried_on_the_next_cycle(self, cycle_mocks):
        cycle_mocks["deploy"].return_value = (False, None)

        await run_deploy_cycle()

        state = load_state(path=cycle_mocks["state_path"])
        assert state.last_deployed_sha is None
        assert state.last_failed_sha == SHA
        assert state.last_error == "deploy failed"

    @pytest.mark.asyncio
    async def test_publishes_the_applied_worker_revision_after_a_later_step_fails(self, cycle_mocks):
        cycle_mocks["deploy"].return_value = (False, SHA)

        await run_deploy_cycle()

        assert cycle_mocks["publish"].await_args_list[-1].kwargs["target_revision"] == SHA
        assert load_state(path=cycle_mocks["state_path"]).last_deployed_sha is None

    @pytest.mark.asyncio
    async def test_publishes_the_deployed_revision_after_a_successful_deploy(self, cycle_mocks):
        await run_deploy_cycle()

        assert cycle_mocks["publish"].await_args_list[-1].kwargs["target_revision"] == SHA

    @pytest.mark.asyncio
    async def test_rechecks_the_state_after_acquiring_the_lock(self, cycle_mocks):
        def _concurrent_deploy(*, checkout_path):
            save_state(
                path=cycle_mocks["state_path"], state=DeployState(last_deployed_sha=SHA, last_deploy_at=time.time())
            )
            return SHA

        cycle_mocks["remote"].side_effect = _concurrent_deploy

        await run_deploy_cycle()

        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_preserves_a_deploy_completed_while_ci_was_awaited(self, cycle_mocks):
        def _other_daemon_deploys(*, sha, repository):
            save_state(
                path=cycle_mocks["state_path"],
                state=DeployState(last_deployed_sha=OTHER_SHA, last_deploy_at=123.5),
            )
            return CI_STATUS_FAILED

        cycle_mocks["ci"].side_effect = _other_daemon_deploys

        await run_deploy_cycle()

        state = load_state(path=cycle_mocks["state_path"])
        assert state.last_deployed_sha == OTHER_SHA
        assert state.last_deploy_at == 123.5
        assert state.last_failed_sha == SHA
        assert cycle_mocks["deploy"].await_count == 0

    @pytest.mark.asyncio
    async def test_records_a_pending_recreate_before_releasing_the_lock(self, cycle_mocks):
        seen: list[bool] = []

        def _check_lock(*, checkout_path, image):
            seen.append(cycle_mocks["lock"].release.called)
            return True

        cycle_mocks["recreate"].side_effect = _check_lock

        await run_deploy_cycle()

        assert seen == [True]
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is True

    @pytest.mark.asyncio
    async def test_keeps_pending_recreate_persisted_while_helper_runs(self, cycle_mocks):
        seen: list[bool] = []

        def _check_state(*, checkout_path, image):
            seen.append(load_state(path=cycle_mocks["state_path"]).pending_recreate)
            return True

        cycle_mocks["recreate"].side_effect = _check_state

        await run_deploy_cycle()

        assert seen == [True]
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is True

    @pytest.mark.asyncio
    async def test_keeps_the_recreate_pending_when_the_helper_fails(self, cycle_mocks):
        cycle_mocks["recreate"].return_value = False

        await run_deploy_cycle()

        state = load_state(path=cycle_mocks["state_path"])
        assert state.pending_recreate is True
        assert state.last_deployed_sha == SHA

    @pytest.mark.asyncio
    async def test_keeps_retry_available_when_helper_stack_command_fails_after_launch(self, cycle_mocks):
        with (
            patch("demetra.services.daemons.deployer.recreate_deployer", wraps=recreate_deployer) as spy_recreate,
            patch("demetra.services.daemons.deployer.run_command", new_callable=AsyncMock) as mock_launch,
            patch("demetra.services.daemons.swarm.run_swarm_command", new_callable=AsyncMock) as mock_swarm,
            patch("demetra.services.daemons.swarm.run_command", new_callable=AsyncMock) as mock_logs,
        ):
            mock_launch.return_value = (0, "helper-id\n", "")
            mock_swarm.side_effect = [
                (True, "1"),
                (True, "helper-id"),
                (True, "0"),
                (True, "helper-id"),
            ]
            mock_logs.return_value = (0, "", "docker stack deploy failed")

            await run_deploy_cycle()

            failed_state = load_state(path=cycle_mocks["state_path"])
            assert failed_state.last_deployed_sha == SHA
            assert failed_state.pending_recreate is True
            assert spy_recreate.await_count == 1

            await run_deploy_cycle()

            redispatched_state = load_state(path=cycle_mocks["state_path"])
            assert redispatched_state.pending_recreate is True
            assert spy_recreate.await_count == 2

    @pytest.mark.asyncio
    async def test_clears_pending_recreate_when_replacement_daemon_already_runs_deployed_sha(self, cycle_mocks):
        save_state(
            path=cycle_mocks["state_path"],
            state=DeployState(last_deployed_sha=SHA, pending_recreate=True),
        )
        cycle_mocks["list_revisions"].return_value = [SHA]
        cycle_mocks["wait_revision"].return_value = True

        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_not_awaited()
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is False

    @pytest.mark.asyncio
    async def test_retries_a_pending_recreate_without_a_new_deploy(self, cycle_mocks):
        save_state(
            path=cycle_mocks["state_path"],
            state=DeployState(last_deployed_sha=SHA, pending_recreate=True),
        )

        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_awaited_once_with(
            checkout_path=DEPLOY["host_checkout"], image=image_tag(sha=SHA)
        )
        assert cycle_mocks["deploy"].await_count == 0
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is True

    @pytest.mark.asyncio
    async def test_a_dispatched_update_does_not_wait_for_its_own_replacement(self, cycle_mocks):
        """The job runs on the worker the update replaces, so waiting would get it killed."""
        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_awaited_once()
        deployer_waits = [
            call
            for call in cycle_mocks["wait_revision"].await_args_list
            if call.kwargs.get("stack_name") == DEPLOYER_STACK_NAME
        ]
        assert deployer_waits == []

    @pytest.mark.asyncio
    async def test_the_replacement_worker_confirms_a_dispatched_update(self, cycle_mocks):
        await run_deploy_cycle()
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is True

        cycle_mocks["list_revisions"].return_value = [SHA]
        cycle_mocks["remote"].return_value = SHA
        await run_deploy_cycle()

        cycle_mocks["recreate"].assert_awaited_once()
        assert load_state(path=cycle_mocks["state_path"]).pending_recreate is False


class TestEnqueueDeployCycle:
    @pytest.mark.asyncio
    async def test_enqueues_a_cycle_with_bounded_ttls(self):
        """A persistent fault fails one cycle per poll, so failures must expire."""
        with (
            patch("demetra.services.daemons.deployer.is_deploy_cycle_pending", return_value=False),
            patch("demetra.services.daemons.deployer.deploy_job_timeout", return_value=540_000),
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
        ):
            await enqueue_deploy_cycle()

        mock_queue.enqueue.assert_called_once_with(
            run_deploy_cycle,
            job_timeout=540_000,
            failure_ttl=DEPLOY_JOB_FAILURE_TTL,
            result_ttl=DEPLOY_JOB_RESULT_TTL,
        )
        assert DEPLOY_JOB_FAILURE_TTL <= 86400

    @pytest.mark.asyncio
    async def test_the_job_timeout_outlives_the_lock_budget(self):
        with (
            patch("demetra.services.daemons.deployer.is_deploy_cycle_pending", return_value=False),
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
        ):
            await enqueue_deploy_cycle()

        expected = deploy_job_timeout(checkout_path=DEPLOY["host_checkout"])
        assert mock_queue.enqueue.call_args.kwargs["job_timeout"] == expected
        assert expected > deploy_lock_timeout(checkout_path=DEPLOY["host_checkout"])

    @pytest.mark.asyncio
    async def test_does_not_stack_a_second_cycle(self):
        with (
            patch("demetra.services.daemons.deployer.is_deploy_cycle_pending", return_value=True),
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
        ):
            await enqueue_deploy_cycle()

        mock_queue.enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_logs_and_contains_a_broker_failure(self):
        with (
            patch("demetra.services.daemons.deployer.is_deploy_cycle_pending", return_value=False),
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
        ):
            mock_queue.enqueue.side_effect = RedisError("connection refused")

            await enqueue_deploy_cycle()

    @pytest.mark.asyncio
    async def test_skips_the_cycle_when_the_lock_budget_cannot_be_computed(self):
        with (
            patch("demetra.services.daemons.deployer.is_deploy_cycle_pending", return_value=False),
            patch(
                "demetra.services.daemons.deployer.deploy_job_timeout",
                side_effect=FileNotFoundError("missing checkout"),
            ),
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
        ):
            await enqueue_deploy_cycle()

        mock_queue.enqueue.assert_not_called()


class TestIsDeployCyclePending:
    def test_reports_a_queued_cycle(self):
        with patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue:
            mock_queue.get_job_ids.return_value = ["job-1"]

            assert is_deploy_cycle_pending() is True

    def test_reports_a_cycle_a_live_worker_is_running(self):
        with (
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
            patch("demetra.services.daemons.deployer.StartedJobRegistry") as registry_class,
        ):
            mock_queue.get_job_ids.return_value = []
            registry_class.return_value.get_job_ids.return_value = ["job-live"]
            registry_class.return_value.get_expired_job_ids.return_value = []

            assert is_deploy_cycle_pending() is True

    def test_ignores_a_started_entry_whose_heartbeat_expired(self):
        """A deploy worker replaced by its own stack update leaves a dead entry behind."""
        with (
            patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue,
            patch("demetra.services.daemons.deployer.StartedJobRegistry") as registry_class,
        ):
            mock_queue.get_job_ids.return_value = []
            registry_class.return_value.get_job_ids.return_value = ["job-dead"]
            registry_class.return_value.get_expired_job_ids.return_value = ["job-dead"]

            assert is_deploy_cycle_pending() is False

    def test_reads_an_unreachable_broker_as_not_pending(self):
        with patch("demetra.services.daemons.deployer.deploy_queue") as mock_queue:
            mock_queue.get_job_ids.side_effect = RedisError("connection refused")

            assert is_deploy_cycle_pending() is False


class TestGetRunningWorkerRevision:
    @pytest.mark.asyncio
    async def test_reads_the_single_worker_revision(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [SHA, SHA]

            assert await get_running_worker_revision(checkout_path=Path("/tmp/checkout")) == SHA

        mock_revisions.assert_awaited_once_with(checkout_path=Path("/tmp/checkout"), service="worker")

    @pytest.mark.asyncio
    async def test_returns_none_without_a_running_container(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = []

            assert await get_running_worker_revision(checkout_path=Path("/tmp/checkout")) is None

    @pytest.mark.asyncio
    async def test_returns_none_when_the_label_is_absent(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [NO_LABEL_VALUE]

            assert await get_running_worker_revision(checkout_path=Path("/tmp/checkout")) is None

    @pytest.mark.asyncio
    async def test_returns_none_for_a_mixed_rolling_update(self):
        with patch("demetra.services.daemons.deployer.list_revisions", new_callable=AsyncMock) as mock_revisions:
            mock_revisions.return_value = [SHA, OTHER_SHA]

            assert await get_running_worker_revision(checkout_path=Path("/tmp/checkout")) is None


class TestPublishWorkerDeployStatus:
    CHECKOUT = Path("/tmp/checkout")

    @staticmethod
    def _counts(updated: int, busy: int) -> dict[str, int]:
        return {"updated": updated, "busy": busy, "total": updated + busy}

    @pytest.mark.asyncio
    async def test_publishes_the_rollout_counts(self):
        with (
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock) as mock_state,
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_counts.return_value = self._counts(updated=2, busy=1)
            mock_state.return_value = "completed"

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState(), target_revision=SHA)

        mock_counts.assert_awaited_once_with(checkout_path=self.CHECKOUT, service="worker", target_revision=SHA)
        mock_publish.assert_awaited_once_with(
            status=DeployStatus(updated=2, busy=1, total=3, target_revision=SHA, state="completed")
        )

    @pytest.mark.asyncio
    async def test_all_workers_updated_reads_as_idle(self):
        with (
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_counts.return_value = self._counts(updated=4, busy=0)

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState(), target_revision=SHA)

        published = mock_publish.await_args_list[-1].kwargs["status"]
        assert published.is_idle is True
        assert published.updated == 4

    @pytest.mark.asyncio
    async def test_all_workers_busy_reads_as_in_progress(self):
        with (
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_counts.return_value = self._counts(updated=0, busy=4)

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState(), target_revision=SHA)

        published = mock_publish.await_args_list[-1].kwargs["status"]
        assert published.is_idle is False
        assert published.busy == 4

    @pytest.mark.asyncio
    async def test_uses_the_last_deployed_sha_when_no_target_is_given(self):
        with (
            patch("demetra.services.daemons.deployer.get_service_image_revision", new_callable=AsyncMock) as mock_image,
            patch(
                "demetra.services.daemons.deployer.get_running_worker_revision", new_callable=AsyncMock
            ) as mock_running,
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_image.return_value = None
            mock_running.return_value = None
            mock_counts.return_value = self._counts(updated=4, busy=0)

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState(last_deployed_sha=SHA))

        mock_counts.assert_awaited_once_with(checkout_path=self.CHECKOUT, service="worker", target_revision=SHA)
        assert mock_publish.await_args_list[-1].kwargs["status"].target_revision == SHA

    @pytest.mark.asyncio
    async def test_prefers_the_revision_the_worker_service_converges_on(self):
        with (
            patch("demetra.services.daemons.deployer.get_service_image_revision", new_callable=AsyncMock) as mock_image,
            patch(
                "demetra.services.daemons.deployer.get_running_worker_revision", new_callable=AsyncMock
            ) as mock_running,
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_image.return_value = SHA
            mock_counts.return_value = self._counts(updated=4, busy=0)

            await publish_worker_deploy_status(
                checkout_path=self.CHECKOUT, state=DeployState(last_deployed_sha="b" * 40)
            )

        mock_running.assert_not_awaited()
        mock_counts.assert_awaited_once_with(checkout_path=self.CHECKOUT, service="worker", target_revision=SHA)
        assert mock_publish.await_args_list[-1].kwargs["status"].target_revision == SHA

    @pytest.mark.asyncio
    async def test_falls_back_to_the_running_worker_revision(self):
        with (
            patch("demetra.services.daemons.deployer.get_service_image_revision", new_callable=AsyncMock) as mock_image,
            patch(
                "demetra.services.daemons.deployer.get_running_worker_revision", new_callable=AsyncMock
            ) as mock_running,
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.get_service_update_state", new_callable=AsyncMock),
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_image.return_value = None
            mock_running.return_value = SHA
            mock_counts.return_value = self._counts(updated=4, busy=0)

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState())

        mock_counts.assert_awaited_once_with(checkout_path=self.CHECKOUT, service="worker", target_revision=SHA)
        assert mock_publish.await_args_list[-1].kwargs["status"].target_revision == SHA

    @pytest.mark.asyncio
    async def test_a_docker_failure_publishes_an_empty_status(self):
        with (
            patch("demetra.services.daemons.deployer.count_service_revisions", new_callable=AsyncMock) as mock_counts,
            patch("demetra.services.daemons.deployer.publish_deploy_status", new_callable=AsyncMock) as mock_publish,
        ):
            mock_counts.return_value = None

            await publish_worker_deploy_status(checkout_path=self.CHECKOUT, state=DeployState(), target_revision=SHA)

        mock_publish.assert_awaited_once_with(status=DeployStatus(target_revision=SHA))
