from datetime import datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from demetra.library.models import LinearTask, SessionResumeState
from demetra.services.daemons.watcher import process_tasks
from demetra.services.runtime.project import parse_github_url
from demetra.services.runtime.tui import print_message


class TestTuiService:
    @pytest.mark.parametrize(
        "style",
        ["heading", "result", "info", "error", None],
    )
    def test_print_message_escapes_rich_markup(self, style):
        from rich.markup import escape as rich_escape

        from demetra.services.runtime.tui import console as real_console

        message = (
            '`frontend/src/sw.ts:19` — `new NavigationRoute(createHandlerBoundToURL("/static/index.html"))` '
            r"matches every navigation inside the root scope. Pass a `denylist` as the second argument, "
            r"e.g. `{ denylist: [/^\/admin/, /^\/api/, /^\/static/, /^\/media/] }`."
        )
        expected = rich_escape(message)

        with patch.object(real_console, "print") as mock_print:
            print_message(message, style=style)

            printed = [call.args[0] for call in mock_print.call_args_list if call.args]
            assert expected in printed, f"escaped message not found in {printed}"


class TestProjectService:
    def test_parse_github_url_ssh(self, faker):

        url = f"git@github.com:{faker.word()}/{faker.word()}"
        result = parse_github_url(url)
        assert result is not None

    def test_parse_github_url_invalid(self):

        result = parse_github_url("not-a-url")
        assert result is None


class TestWatcherService:
    @pytest.fixture
    def mock_get_pending_session_task_ids(self):
        with patch(
            "demetra.services.daemons.watcher.get_pending_session_task_ids",
            new_callable=AsyncMock,
            return_value=[],
        ):
            yield

    @pytest.fixture
    def mock_upsert_pending_session(self):
        with patch("demetra.services.daemons.watcher.upsert_pending_session", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_update_ticket_status(self):
        with patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_resolve_linear_state(self):
        with patch("demetra.services.daemons.watcher.resolve_linear_state", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_delay_run_workflow(self):
        with patch("demetra.services.daemons.watcher.delay_run_workflow", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_get_exhausted_session_task_ids(self):
        with patch(
            "demetra.services.daemons.watcher.get_exhausted_session_task_ids",
            new_callable=AsyncMock,
            return_value=set(),
        ) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_reset_run_attempts(self):
        with patch("demetra.services.daemons.watcher.reset_run_attempts", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_get_session_steps(self):
        with patch(
            "demetra.services.daemons.watcher.get_session_steps",
            new_callable=AsyncMock,
            return_value={},
        ) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_update_session_step(self):
        with patch("demetra.services.daemons.watcher.update_session_step", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_get_sessions_awaiting_resume(self):
        with patch(
            "demetra.services.daemons.watcher.get_sessions_awaiting_resume",
            new_callable=AsyncMock,
            return_value={},
        ) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_clear_session_build_plan(self):
        with patch("demetra.services.daemons.watcher.clear_session_build_plan", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_max_run_attempts(self):
        with patch("demetra.services.daemons.watcher.MAX_ATTEMPTS", {"run": 3}):
            yield

    def _task(self, faker, **kwargs):
        return LinearTask(
            id=str(uuid4()),
            identifier="MNT-123",
            title=faker.sentence(),
            description=faker.text(),
            priority=1,
            created_at=datetime.now().isoformat(),
            **kwargs,
        )

    @pytest.mark.asyncio
    async def test_process_tasks_filters_missing_project_name(self, faker, mock_get_pending_session_task_ids):
        task = self._task(faker, project_name=None)

        await process_tasks(tasks=[task])

    @pytest.mark.asyncio
    async def test_process_tasks_skips_missing_project_id(self, faker, mock_get_pending_session_task_ids):
        task = self._task(faker, project_name="demetra", project_id=None)

        await process_tasks(tasks=[task])

    @pytest.mark.asyncio
    async def test_process_tasks_moves_existing_pending_to_in_progress(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
    ):
        # A task already pending (e.g. bounced back to TODO after a failed run)
        # skips the session upsert but is still re-moved to in_progress so it does
        # not get stuck in TODO on re-pickup.
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = "in-progress-state"
        with patch("demetra.services.daemons.watcher.get_pending_session_task_ids", new_callable=AsyncMock) as mock_ids:
            mock_ids.return_value = {task.id}

            await process_tasks(tasks=[task])

        mock_upsert_pending_session.assert_not_awaited()
        mock_resolve_linear_state.assert_awaited_once_with("in_progress", user_id="user-1", project_id="project-1")
        mock_update_ticket_status.assert_awaited_once_with(task_id=task.id, state_id="in-progress-state")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_logs_and_continues_when_in_progress_state_missing(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = None

        await process_tasks(tasks=[task])

        mock_update_ticket_status.assert_not_awaited()
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_logs_and_continues_when_update_fails(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = "in-progress-state"
        mock_update_ticket_status.return_value = False

        await process_tasks(tasks=[task])

        mock_update_ticket_status.assert_awaited_once_with(task_id=task.id, state_id="in-progress-state")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_resets_attempts_for_reopened_task(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_exhausted_session_task_ids,
        mock_reset_run_attempts,
        mock_update_session_step,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_get_exhausted_session_task_ids.return_value = {task.id}

        await process_tasks(tasks=[task])

        mock_reset_run_attempts.assert_awaited_once_with(task_id=task.id)
        mock_update_session_step.assert_awaited_once_with(task_id=task.id, step="initial")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_keeps_an_exhausted_session_parked_for_revalidation(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_exhausted_session_task_ids,
        mock_reset_run_attempts,
        mock_update_session_step,
        mock_get_session_steps,
        mock_get_sessions_awaiting_resume,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_get_exhausted_session_task_ids.return_value = {task.id}
        mock_get_session_steps.return_value = {task.id: "awaiting_input"}
        mock_get_sessions_awaiting_resume.return_value = {
            task.id: SessionResumeState(step="awaiting_input", has_build_plan=False, posted_to_linear=False),
        }

        await process_tasks(tasks=[task])

        mock_reset_run_attempts.assert_awaited_once_with(task_id=task.id)
        mock_update_session_step.assert_awaited_once_with(task_id=task.id, step="plan")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_resets_an_exhausted_session_in_another_step(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_exhausted_session_task_ids,
        mock_reset_run_attempts,
        mock_update_session_step,
        mock_get_session_steps,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_get_exhausted_session_task_ids.return_value = {task.id}
        mock_get_session_steps.return_value = {task.id: "failed"}

        await process_tasks(tasks=[task])

        mock_reset_run_attempts.assert_awaited_once_with(task_id=task.id)
        mock_update_session_step.assert_awaited_once_with(task_id=task.id, step="initial")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_does_not_reset_without_recorded_exhaustion(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_exhausted_session_task_ids,
        mock_reset_run_attempts,
        mock_update_session_step,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_get_exhausted_session_task_ids.return_value = set()

        await process_tasks(tasks=[task])

        mock_reset_run_attempts.assert_not_awaited()
        mock_update_session_step.assert_not_awaited()
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_replans_a_parked_session_without_approval(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_sessions_awaiting_resume,
        mock_clear_session_build_plan,
        mock_update_session_step,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = "in-progress-state"
        mock_get_sessions_awaiting_resume.return_value = {
            task.id: SessionResumeState(step="awaiting_input", has_build_plan=True, posted_to_linear=False),
        }

        await process_tasks(tasks=[task])

        mock_clear_session_build_plan.assert_awaited_once_with(task_id=task.id)
        mock_update_session_step.assert_awaited_once_with(task_id=task.id, step="plan")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_resumes_an_approved_parked_session_at_build(
        self,
        faker,
        mock_get_pending_session_task_ids,
        mock_upsert_pending_session,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_sessions_awaiting_resume,
        mock_clear_session_build_plan,
        mock_update_session_step,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = "in-progress-state"
        mock_get_sessions_awaiting_resume.return_value = {
            task.id: SessionResumeState(step="awaiting_input", has_build_plan=True, posted_to_linear=True),
        }

        await process_tasks(tasks=[task])

        mock_clear_session_build_plan.assert_not_awaited()
        mock_update_session_step.assert_awaited_once_with(task_id=task.id, step="build")
        mock_delay_run_workflow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_tasks_requeues_a_timed_out_ticket_without_exhausting_it(
        self,
        faker,
        mock_resolve_linear_state,
        mock_update_ticket_status,
        mock_delay_run_workflow,
        mock_get_exhausted_session_task_ids,
        mock_reset_run_attempts,
        mock_update_session_step,
    ):
        task = self._task(faker, project_name="demetra", project_id="project-1", user_id="user-1")
        mock_resolve_linear_state.return_value = "in-progress-state"
        mock_update_ticket_status.return_value = True
        mock_get_exhausted_session_task_ids.return_value = set()

        with (
            patch(
                "demetra.services.daemons.watcher.get_pending_session_task_ids",
                new_callable=AsyncMock,
                return_value={task.id},
            ),
            patch("demetra.services.daemons.watcher.handle_exhausted_attempts", new_callable=AsyncMock) as mock_handle,
        ):
            await process_tasks(tasks=[task])

        mock_delay_run_workflow.assert_awaited_once_with(project_name="demetra", task_id=task.id)
        mock_update_ticket_status.assert_awaited_once_with(task_id=task.id, state_id="in-progress-state")
        mock_handle.assert_not_awaited()
        mock_reset_run_attempts.assert_not_awaited()
        assert all(call.kwargs.get("step") != "initial" for call in mock_update_session_step.await_args_list)
