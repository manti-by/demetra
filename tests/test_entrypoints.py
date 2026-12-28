import argparse
import inspect
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import (
    AutoCancelledError,
    EnvironmentConfigError,
    LinearError,
    PullRequestError,
)
from demetra.library.models import Context, LinearTask, Project, Session
from demetra.settings import DEFAULT_USER_ID, WATCHER_POLL_INTERVAL


class TestWatcher:
    def test_registry_exposes_every_source_with_its_interval(self):
        from demetra.services.daemons.registry import build_sources
        from demetra.settings import DEPLOY, LISTENER_POLL_INTERVAL

        intervals = {source.name: source.interval for source in build_sources()}

        assert intervals == {
            "linear_todo": WATCHER_POLL_INTERVAL,
            "linear_done": WATCHER_POLL_INTERVAL,
            "github_notifications": LISTENER_POLL_INTERVAL,
            "github_merged_prs": LISTENER_POLL_INTERVAL,
            "deploy": DEPLOY["poll_interval"],
        }


class TestWorker:
    def test_consumes_the_default_queue_by_default(self):
        from demetra.worker import parse_queues

        assert parse_queues(arguments=[]) == ["default"]

    def test_consumes_the_configured_queues(self):
        from demetra.worker import parse_queues

        assert parse_queues(arguments=["--queues", "deploy"]) == ["deploy"]
        assert parse_queues(arguments=["--queues", "deploy,default"]) == ["deploy", "default"]


class TestMainEntrypoint:
    def test_main_argparser_accepts_plan_loop(self):
        from main import parser

        assert isinstance(parser, argparse.ArgumentParser)
        args = parser.parse_args(["--project-name", "demetra", "--plan-loop"])
        assert args.plan_loop is True

    def test_main_function_accepts_plan_loop_kwarg(self):
        from main import main

        sig = inspect.signature(main)
        assert "plan_loop" in sig.parameters


def _build_context(*, step, build_plan, is_research=False) -> Context:
    linear_task = LinearTask(
        id=str(uuid4()),
        identifier="MNT-128",
        title="Create Bare React Application",
        description="desc",
        priority=1,
        created_at=datetime.now().isoformat(),
    )
    project = Project(
        id=str(uuid4()),
        user_id=str(uuid4()),
        linear_project_id=None,
        name="demetra",
        state="active",
        repository_url="https://github.com/test/demetra",
        repository_name="demetra",
        repository_owner="test",
        local_path=Path("/tmp/demetra"),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
    )
    session = Session(
        task_id=linear_task.id,
        build_plan=build_plan,
        posted_to_linear=bool(build_plan),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
        step=step,
        is_research=is_research,
    )
    return Context(
        project=project,
        auto_mode=True,
        task=linear_task,
        branch_name="mnt-128-create-bare-react-application",
        worktree_path=Path("/tmp/worktree/mnt-128-create-bare-react-application"),
        session=session,
        is_research=is_research,
    )


class TestMainReplanning:
    """A run that fails before a plan is saved leaves the session step at 'failed' with an
    empty build_plan. main() must re-run the plan step in that case, not only when step is
    'initial' — otherwise the workflow loops forever on 'Empty build plan, exiting.'"""

    @pytest.fixture
    def mock_main_deps(self):
        with (
            patch("main.init_db", new_callable=AsyncMock),
            patch("main.setup_workflow", new_callable=AsyncMock) as mock_setup_workflow,
            patch("main.setup_session_logging", new_callable=AsyncMock),
            patch("main.verify_opencode_cli", new_callable=AsyncMock),
            patch("main.update_ticket_status", new_callable=AsyncMock) as mock_update_ticket_status,
            patch("demetra.services.linear.get_user_environments_decrypted", new_callable=AsyncMock, return_value={}),
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_post_comment,
            patch("main.mark_session_posted", new_callable=AsyncMock),
            patch("main.upsert_pending_session", new_callable=AsyncMock) as mock_upsert_pending_session,
            patch("main.update_session_is_research", new_callable=AsyncMock) as mock_update_session_is_research,
            patch("main.resolve_fasttrack", new_callable=AsyncMock, return_value=False),
            patch("main.run_plan_step", new_callable=AsyncMock) as mock_run_plan_step,
            patch("main.run_build_step", new_callable=AsyncMock) as mock_run_build_step,
            patch("main.commit_and_push", new_callable=AsyncMock) as mock_commit_and_push,
            patch("main.process_pr_failure", new_callable=AsyncMock) as mock_process_pr_failure,
            patch("main.process_build_failure", new_callable=AsyncMock) as mock_process_build_failure,
            patch("main.process_agent_failure", new_callable=AsyncMock) as mock_process_agent_failure,
            patch("main.process_agent_network_failure", new_callable=AsyncMock) as mock_process_agent_network_failure,
            patch("main.process_wiki_failure", new_callable=AsyncMock) as mock_process_wiki_failure,
            patch("main.cleanup_workflow", new_callable=AsyncMock) as mock_cleanup_workflow,
        ):
            mock_commit_and_push.return_value = True
            yield {
                "setup_workflow": mock_setup_workflow,
                "update_ticket_status": mock_update_ticket_status,
                "post_comment": mock_post_comment,
                "upsert_pending_session": mock_upsert_pending_session,
                "update_session_is_research": mock_update_session_is_research,
                "run_plan_step": mock_run_plan_step,
                "run_build_step": mock_run_build_step,
                "commit_and_push": mock_commit_and_push,
                "process_pr_failure": mock_process_pr_failure,
                "process_build_failure": mock_process_build_failure,
                "process_agent_failure": mock_process_agent_failure,
                "process_agent_network_failure": mock_process_agent_network_failure,
                "process_wiki_failure": mock_process_wiki_failure,
                "cleanup_workflow": mock_cleanup_workflow,
            }

    @pytest.mark.asyncio
    async def test_main_replans_when_step_failed_but_build_plan_empty(self, mock_main_deps):
        from main import main

        context = _build_context(step="failed", build_plan="")

        async def fake_run_plan_step(context):
            context.session.build_plan = "generated build plan"
            return "generated build plan"

        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_plan_step"].side_effect = fake_run_plan_step

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["run_plan_step"].assert_awaited_once_with(context=context)
        mock_main_deps["run_build_step"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_main_replans_when_the_saved_plan_was_never_posted(self, mock_main_deps):
        """A plan saved before its questions were answered must not be built from."""
        from main import main

        context = _build_context(step="failed", build_plan="stale build plan")
        assert context.session is not None
        context.session.posted_to_linear = False

        async def fake_run_plan_step(context):
            context.session.build_plan = "generated build plan"
            return "generated build plan"

        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_plan_step"].side_effect = fake_run_plan_step

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["run_plan_step"].assert_awaited_once_with(context=context)
        mock_main_deps["run_build_step"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_main_reuses_a_posted_build_plan(self, mock_main_deps):
        from main import main

        context = _build_context(step="build", build_plan="approved build plan")
        mock_main_deps["setup_workflow"].return_value = context

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["run_plan_step"].assert_not_awaited()
        mock_main_deps["run_build_step"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_main_sets_awaiting_input_on_auto_cancelled(self, mock_main_deps):
        from main import main

        context = _build_context(step="initial", build_plan="")
        mock_main_deps["setup_workflow"].return_value = context

        mock_main_deps["run_plan_step"].side_effect = AutoCancelledError

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message=None,
        )

    @pytest.mark.asyncio
    async def test_main_records_a_failed_park_as_awaiting_input(self, mock_main_deps):
        """A park that could not move the ticket must leave the ticket in place
        for manual recovery and record the terminal awaiting_input step, so the
        watcher neither retries it nor reports an exhausted budget on it."""
        from main import main

        from demetra.library.exceptions import AwaitingInputError

        context = _build_context(step="plan", build_plan="")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_plan_step"].side_effect = AwaitingInputError("Failed to move the ticket to Awaiting Input")

        exit_code = await main(project_name="demetra", auto_mode=True)

        assert exit_code == 0
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Failed to move the ticket to Awaiting Input",
        )

    @pytest.mark.asyncio
    async def test_main_delegates_pr_creation_failure_to_failure_step(self, mock_main_deps):
        from main import main

        context = _build_context(step="push", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["commit_and_push"].side_effect = PullRequestError("gh: could not create PR")

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_pr_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_pr_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], PullRequestError)
        assert "gh: could not create PR" in str(call_kwargs["error"])
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="gh: could not create PR",
        )

    @pytest.mark.asyncio
    async def test_main_delegates_pr_description_failure_to_its_own_step(self, mock_main_deps):
        """A description failure happens before the push, so it must not get the manual-PR instructions."""
        from main import main

        from demetra.library.exceptions import PrDescriptionError

        context = _build_context(step="push", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["commit_and_push"].side_effect = PrDescriptionError("Failed to generate the PR description")

        with patch("main.process_pr_description_failure", new_callable=AsyncMock) as mock_process_description:
            await main(project_name="demetra", auto_mode=True)

        mock_process_description.assert_awaited_once()
        mock_main_deps["process_pr_failure"].assert_not_awaited()
        call_kwargs = mock_process_description.call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], PrDescriptionError)
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Failed to generate the PR description",
        )

    @pytest.mark.asyncio
    async def test_main_delegates_review_failure_to_failure_step(self, mock_main_deps):
        from main import main

        from demetra.library.exceptions import ReviewError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_build_step"].side_effect = ReviewError("Failed to summarize the review")

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_pr_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_pr_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], ReviewError)
        assert "Failed to summarize the review" in str(call_kwargs["error"])
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Failed to summarize the review",
        )

    @pytest.mark.asyncio
    async def test_main_delegates_build_failure_to_failure_step(self, mock_main_deps):
        from main import main

        from demetra.library.exceptions import BuildError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_build_step"].side_effect = BuildError("Unexpected server error")

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_build_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_build_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], BuildError)
        assert "Unexpected server error" in str(call_kwargs["error"])
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Unexpected server error",
        )

    @pytest.mark.asyncio
    async def test_main_delegates_agent_network_failure_to_failure_step(self, mock_main_deps):
        from main import main

        from demetra.library.exceptions import AgentNetworkError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_build_step"].side_effect = AgentNetworkError(agent="build-agent", stderr="read ECONNRESET")

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_agent_network_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_agent_network_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], AgentNetworkError)
        assert call_kwargs["error"].agent == "build-agent"
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Agent 'build-agent' failed with a network error: read ECONNRESET",
        )
        mock_main_deps["process_agent_failure"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_main_delegates_classified_agent_failure_to_failure_step(self, mock_main_deps):
        from main import main

        from demetra.library.exceptions import AgentQuotaError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        error = AgentQuotaError(agent="build-agent", stderr="credits exhausted")
        mock_main_deps["run_build_step"].side_effect = error

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_agent_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_agent_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert call_kwargs["error"] is error
        mock_main_deps["process_agent_network_failure"].assert_not_awaited()
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message=str(error),
        )

    @pytest.mark.parametrize(
        "report_error",
        [
            OSError("template file missing"),
            KeyError("retry_hint"),
            LinearError("Linear API error"),
            EnvironmentConfigError("state id missing"),
            SQLAlchemyError("database is down"),
        ],
    )
    @pytest.mark.asyncio
    async def test_main_keeps_terminal_state_when_agent_failure_reporting_fails(self, mock_main_deps, report_error):
        from main import main

        from demetra.library.exceptions import AgentQuotaError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        error = AgentQuotaError(agent="build-agent", stderr="credits exhausted")
        mock_main_deps["run_build_step"].side_effect = error
        mock_main_deps["process_agent_failure"].side_effect = report_error

        with patch("main.print_message") as mock_print_message:
            result = await main(project_name="demetra", auto_mode=True)

        assert result == 0
        assert any("Failed to report agent failure" in call.args[0] for call in mock_print_message.call_args_list)
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message=str(error),
        )

    @pytest.mark.asyncio
    async def test_main_creates_pending_session_when_session_missing(self, mock_main_deps):
        """A console run without a session row must upsert a pending session."""
        from main import main

        context = _build_context(step="initial", build_plan="")
        context.session = None
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_plan_step"].return_value = None
        mock_main_deps["upsert_pending_session"].return_value = Session(
            task_id=context.task.id,
            build_plan="",
            posted_to_linear=False,
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
            step="initial",
        )

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["upsert_pending_session"].assert_awaited_once_with(
            task_id=context.task.id,
            session_id=None,
            project_id=context.project.id,
            user_id=context.task.user_id or DEFAULT_USER_ID,
            name=context.task.full_title,
            linear_link=context.task.url,
            kind=context.task.kind,
        )

    @pytest.mark.asyncio
    async def test_main_skips_pending_session_when_session_exists(self, mock_main_deps):
        """A watcher-created pending session must not be upserted again."""
        from main import main

        context = _build_context(step="initial", build_plan="")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_plan_step"].return_value = None

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["upsert_pending_session"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_main_records_regular_flow(self, mock_main_deps):
        """A regular task must persist is_research=False on its session."""
        from main import main

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["update_session_is_research"].assert_awaited_once_with(
            task_id=context.task.id,
            is_research=False,
        )

    @pytest.mark.asyncio
    async def test_main_records_research_flow(self, mock_main_deps):
        """A research task must persist is_research=True on its session."""
        from main import main

        context = _build_context(step="research", build_plan="", is_research=True)
        mock_main_deps["setup_workflow"].return_value = context

        with (
            patch("main.is_research_ticket", return_value=True),
            patch("main.run_research_step", new_callable=AsyncMock) as mock_run_research_step,
        ):
            mock_run_research_step.return_value = "research report"
            await main(project_name="demetra", auto_mode=True)

        mock_main_deps["update_session_is_research"].assert_awaited_once_with(
            task_id=context.task.id,
            is_research=True,
        )
        mock_run_research_step.assert_awaited_once_with(context=context)

    @pytest.mark.asyncio
    async def test_main_writes_wiki_before_commit(self, mock_main_deps):
        """On the success path the wiki page is written inside commit_and_push, so
        commit_and_push must run before the workflow completes."""
        from main import main

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["run_build_step"].assert_awaited_once()
        mock_main_deps["commit_and_push"].assert_awaited_once_with(context=context)
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=True,
            should_update_linear_status=True,
            failure_step="failed",
            failure_message=None,
        )

    @pytest.mark.asyncio
    async def test_main_handles_wiki_failure(self, mock_main_deps):
        from main import main

        from demetra.library.exceptions import WikiError

        context = _build_context(step="build", build_plan="existing build plan")
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["commit_and_push"].side_effect = WikiError("Failed to write wiki page")

        await main(project_name="demetra", auto_mode=True)

        mock_main_deps["process_wiki_failure"].assert_awaited_once()
        call_kwargs = mock_main_deps["process_wiki_failure"].call_args.kwargs
        assert call_kwargs["context"] is context
        assert isinstance(call_kwargs["error"], WikiError)
        mock_main_deps["cleanup_workflow"].assert_awaited_once_with(
            context=context,
            is_success=False,
            should_update_linear_status=False,
            failure_step="awaiting_input",
            failure_message="Failed to write wiki page",
        )


class TestMainFastTrackDecision:
    """Covers the decider running before the flow and never for research."""

    @pytest.fixture
    def mock_main_deps(self):
        with (
            patch("main.init_db", new_callable=AsyncMock),
            patch("main.setup_workflow", new_callable=AsyncMock) as mock_setup_workflow,
            patch("main.setup_session_logging", new_callable=AsyncMock),
            patch("main.verify_opencode_cli", new_callable=AsyncMock),
            patch("main.update_ticket_status", new_callable=AsyncMock),
            patch("demetra.services.linear.get_user_environments_decrypted", new_callable=AsyncMock, return_value={}),
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock),
            patch("main.mark_session_posted", new_callable=AsyncMock),
            patch("main.upsert_pending_session", new_callable=AsyncMock),
            patch("main.update_session_is_research", new_callable=AsyncMock),
            patch("main.resolve_fasttrack", new_callable=AsyncMock) as mock_resolve_fasttrack,
            patch("main.run_plan_step", new_callable=AsyncMock) as mock_run_plan_step,
            patch("main.run_build_step", new_callable=AsyncMock) as mock_run_build_step,
            patch("main.commit_and_push", new_callable=AsyncMock) as mock_commit_and_push,
            patch("main.run_research_step", new_callable=AsyncMock) as mock_run_research_step,
            patch("main.cleanup_workflow", new_callable=AsyncMock),
        ):
            mock_commit_and_push.return_value = True
            yield {
                "setup_workflow": mock_setup_workflow,
                "resolve_fasttrack": mock_resolve_fasttrack,
                "run_plan_step": mock_run_plan_step,
                "run_build_step": mock_run_build_step,
                "commit_and_push": mock_commit_and_push,
                "run_research_step": mock_run_research_step,
            }

    @pytest.mark.asyncio
    async def test_the_flow_is_decided_before_the_plan_step(self, mock_main_deps):
        from main import main

        context = _build_context(step="initial", build_plan="")
        order: list[str] = []

        async def fake_resolve(*, context):
            order.append("fasttrack")
            return True

        async def fake_run_plan_step(*, context):
            order.append("plan")
            context.session.build_plan = "generated build plan"
            return "generated build plan"

        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["resolve_fasttrack"].side_effect = fake_resolve
        mock_main_deps["run_plan_step"].side_effect = fake_run_plan_step

        await main(project_name="demetra", auto_mode=True)

        assert order == ["fasttrack", "plan"]
        mock_main_deps["resolve_fasttrack"].assert_awaited_once_with(context=context)

    @pytest.mark.asyncio
    async def test_no_context_never_runs_the_decider(self, mock_main_deps):
        from main import main

        mock_main_deps["setup_workflow"].return_value = None

        result = await main(project_name="demetra", auto_mode=True)

        assert result == 1
        mock_main_deps["resolve_fasttrack"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_research_run_never_touches_the_decider(self, mock_main_deps):
        from main import main

        context = _build_context(step="research", build_plan="", is_research=True)
        context.task.tags = ["Research"]
        mock_main_deps["setup_workflow"].return_value = context
        mock_main_deps["run_research_step"].return_value = "research report"

        result = await main(project_name="demetra", auto_mode=True)

        assert result == 0
        mock_main_deps["resolve_fasttrack"].assert_not_awaited()
        mock_main_deps["run_research_step"].assert_awaited_once_with(context=context)
        mock_main_deps["run_plan_step"].assert_not_awaited()
        mock_main_deps["run_build_step"].assert_not_awaited()
