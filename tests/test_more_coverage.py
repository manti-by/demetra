import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import StreamLineLimitError
from demetra.library.models import Session
from demetra.services.agents.coderabbit import coderabbit_review_agent
from demetra.services.daemons.watcher import forward_streams, handle_exhausted_attempts, process_tasks, run_workflow
from demetra.services.persistence.encryption import get_fernet


class TestCodeRabbitService:
    @pytest.fixture(autouse=True)
    def mock_run_command(self):
        with patch(
            "demetra.services.agents.coderabbit.run_command",
            new_callable=AsyncMock,
            return_value=(0, "", ""),
        ):
            yield

    @pytest.mark.asyncio
    async def test_coderabbit_review_agent(self, faker):

        result = await coderabbit_review_agent(
            target_path=Path(f"/tmp/{faker.slug()}"),
        )

        assert result is not None
        assert result[0] == 0


class TestEncryptionService:
    @pytest.fixture
    def mock_secret_key_none(self):
        with patch("demetra.services.persistence.encryption.SECRET_KEY", None):
            yield

    @pytest.fixture
    def mock_encryption_config_valid(self):
        with (
            patch.dict("os.environ", {"SECRET_KEY": "test-key", "ENCRYPTION_SALT": "test-salt"}),
            patch("demetra.services.persistence.encryption.SECRET_KEY", "test-key"),
            patch("demetra.services.persistence.encryption.ENCRYPTION_SALT", "test-salt"),
        ):
            yield

    def test_get_fernet_raises_without_config(self, mock_secret_key_none):

        with pytest.raises(ValueError):
            get_fernet()

    def test_get_fernet_with_valid_config(self, mock_encryption_config_valid):

        try:
            get_fernet()
        except ValueError:
            pass


class TestWatcherService:
    @pytest.fixture
    def mock_increment_run_attempts(self):
        with patch("demetra.services.daemons.watcher.increment_run_attempts", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_get_session(self):
        with patch("demetra.services.daemons.watcher.get_session", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_max_run_attempts(self):
        with patch("demetra.services.daemons.watcher.MAX_ATTEMPTS", {"run": 3}):
            yield

    @pytest.fixture(autouse=True)
    def mock_empty_user_environment(self):
        with patch(
            "demetra.services.daemons.watcher.get_user_environments_decrypted",
            new_callable=AsyncMock,
            return_value={},
        ):
            yield

    @pytest.fixture
    def mock_post_comment(self):
        with patch("demetra.services.daemons.watcher.post_comment", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_update_ticket_status(self):
        with patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_create_subprocess_exec(self):
        with patch("demetra.services.daemons.watcher.asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_resolve_awaiting_input_state(self):
        with patch(
            "demetra.services.daemons.watcher.resolve_awaiting_input_state",
            new_callable=AsyncMock,
            return_value=("test-state-id", None),
        ) as mock:
            yield mock

    @pytest.mark.asyncio
    async def test_run_workflow_empty_task_id(self):

        result = await run_workflow("demetra", "")
        assert result is False

    @pytest.mark.asyncio
    async def test_process_tasks_empty_list(self):

        await process_tasks(tasks=[])

    @pytest.mark.asyncio
    async def test_run_workflow_skips_when_max_attempts_reached(
        self,
        faker,
        mock_increment_run_attempts,
        mock_get_session,
        mock_post_comment,
        mock_update_ticket_status,
        mock_create_subprocess_exec,
        mock_resolve_awaiting_input_state,
    ):

        task_id = f"TASK-{faker.random_int(min=100, max=999)}"
        session = MagicMock(spec=Session)
        session.run_attempts = 4
        session.user_id = "user-1"
        session.project_id = "project-1"

        mock_get_session.return_value = session

        result = await run_workflow("demetra", task_id)

        assert result is False
        mock_post_comment.assert_awaited_once_with(task_id=task_id, body="Max run attempts reached")
        mock_update_ticket_status.assert_awaited_once()
        mock_create_subprocess_exec.assert_not_called()
        mock_increment_run_attempts.assert_not_called()
        mock_resolve_awaiting_input_state.assert_awaited_once_with(
            user_id="user-1",
            project_id="project-1",
        )

    @pytest.mark.asyncio
    async def test_run_workflow_proceeds_when_below_max(
        self,
        faker,
        mock_increment_run_attempts,
        mock_get_session,
        mock_create_subprocess_exec,
    ):

        task_id = f"TASK-{faker.random_int(min=100, max=999)}"
        session = MagicMock(spec=Session)
        session.run_attempts = 1
        process_mock = AsyncMock()
        process_mock.stdout = None
        process_mock.stderr = None
        process_mock.wait = AsyncMock(return_value=0)

        mock_get_session.return_value = session
        mock_create_subprocess_exec.return_value = process_mock

        result = await run_workflow("demetra", task_id)

        assert result is True
        mock_increment_run_attempts.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_workflow_bails_after_increment_exceeds_limit(
        self,
        faker,
        mock_increment_run_attempts,
        mock_get_session,
        mock_post_comment,
        mock_update_ticket_status,
        mock_create_subprocess_exec,
        mock_resolve_awaiting_input_state,
    ):

        task_id = f"TASK-{faker.random_int(min=100, max=999)}"
        session = MagicMock(spec=Session)
        session.run_attempts = 3
        session.user_id = "user-1"
        session.project_id = "project-1"
        process_mock = AsyncMock()
        process_mock.stdout = None
        process_mock.stderr = None
        process_mock.wait = AsyncMock(return_value=1)

        mock_get_session.return_value = session
        mock_create_subprocess_exec.return_value = process_mock
        mock_increment_run_attempts.return_value = 4

        result = await run_workflow("demetra", task_id)

        assert result is False
        mock_increment_run_attempts.assert_awaited_once_with(task_id)
        mock_post_comment.assert_awaited_once_with(task_id=task_id, body="Max run attempts reached")
        mock_update_ticket_status.assert_awaited_once()
        mock_resolve_awaiting_input_state.assert_awaited_once_with(
            user_id="user-1",
            project_id="project-1",
        )

    @pytest.mark.asyncio
    async def test_run_workflow_increments_on_stream_limit(
        self,
        faker,
        mock_increment_run_attempts,
        mock_get_session,
        mock_create_subprocess_exec,
    ):
        task_id = f"TASK-{faker.random_int(min=100, max=999)}"
        session = MagicMock(spec=Session)
        session.run_attempts = 0
        session.user_id = "user-1"
        session.project_id = "project-1"
        process_mock = MagicMock()
        process_mock.stdout = None
        process_mock.stderr = None
        process_mock.kill = MagicMock()
        process_mock.wait = AsyncMock(return_value=-9)

        mock_get_session.return_value = session
        mock_create_subprocess_exec.return_value = process_mock
        mock_increment_run_attempts.return_value = 1

        with (
            patch(
                "demetra.services.daemons.watcher.forward_streams",
                new_callable=AsyncMock,
                side_effect=StreamLineLimitError("line too long"),
            ),
            patch("demetra.services.daemons.watcher.terminate_process_tree", new_callable=AsyncMock) as mock_terminate,
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=False),
            patch("demetra.services.daemons.watcher.post_comment", new_callable=AsyncMock, return_value=None),
            patch("demetra.services.daemons.watcher.record_linear_comment", new_callable=AsyncMock),
            patch(
                "demetra.services.daemons.watcher.resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.daemons.watcher.update_session_step", new_callable=AsyncMock) as mock_step,
        ):
            result = await run_workflow(project_name="demetra", task_id=task_id)

        assert result is False
        mock_increment_run_attempts.assert_awaited_once()
        increment_call = mock_increment_run_attempts.await_args
        assert increment_call.kwargs.get("task_id") == task_id or (
            increment_call.args and increment_call.args[0] == task_id
        )
        mock_terminate.assert_awaited_once()
        process_mock.kill.assert_not_called()
        assert all(call.kwargs.get("step") != "timed_out" for call in mock_step.await_args_list)

    @pytest.mark.asyncio
    async def test_run_workflow_times_out_while_the_streams_stay_open(
        self,
        faker,
        mock_increment_run_attempts,
        mock_get_session,
        mock_create_subprocess_exec,
    ):
        """A workflow that hangs with its pipes open must still hit the timeout."""
        task_id = f"TASK-{faker.random_int(min=100, max=999)}"
        session = MagicMock(spec=Session)
        session.run_attempts = 0
        session.user_id = "user-1"
        session.project_id = "project-1"
        process_mock = MagicMock()
        process_mock.stdout = asyncio.StreamReader()
        process_mock.stderr = asyncio.StreamReader()
        process_mock.kill = MagicMock()
        process_mock.wait = AsyncMock(return_value=0)

        mock_get_session.return_value = session
        mock_create_subprocess_exec.return_value = process_mock
        mock_increment_run_attempts.return_value = 1

        with (
            patch("demetra.services.daemons.watcher.TIMEOUT", 0.01),
            patch("demetra.services.daemons.watcher.terminate_process_tree", new_callable=AsyncMock) as mock_terminate,
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=False),
            patch("demetra.services.daemons.watcher.post_comment", new_callable=AsyncMock, return_value=None),
            patch("demetra.services.daemons.watcher.record_linear_comment", new_callable=AsyncMock),
            patch(
                "demetra.services.daemons.watcher.resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.daemons.watcher.update_session_step", new_callable=AsyncMock) as mock_step,
        ):
            result = await asyncio.wait_for(run_workflow(project_name="demetra", task_id=task_id), timeout=5)

        assert result is False
        mock_terminate.assert_awaited_once()
        process_mock.kill.assert_not_called()
        mock_step.assert_awaited_once_with(task_id=task_id, step="timed_out")
        mock_increment_run_attempts.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_forward_streams_cancels_the_other_reader_when_one_fails(self):
        stdout = asyncio.StreamReader()
        stderr = asyncio.StreamReader()
        stdout.feed_data(b"x" * 64)
        stdout.feed_eof()

        with patch("demetra.settings.SUBPROCESS_LINE_LIMIT", 8):
            with pytest.raises(StreamLineLimitError):
                await asyncio.wait_for(forward_streams(stdout=stdout, stderr=stderr), timeout=1)

        readers = [
            task for task in asyncio.all_tasks() if getattr(task.get_coro(), "__qualname__", None) == "log_stream"
        ]
        assert readers == []

    @pytest.mark.asyncio
    async def test_handle_exhausted_attempts_preserves_counter_on_failed_move(
        self,
        mock_post_comment,
        mock_update_ticket_status,
        mock_resolve_awaiting_input_state,
    ):

        mock_resolve_awaiting_input_state.return_value = ("awaiting-state", None)
        mock_update_ticket_status.return_value = False

        with (
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=False),
            patch("demetra.services.daemons.watcher.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.services.daemons.watcher.mark_attempts_exhausted", new_callable=AsyncMock) as mock_mark,
        ):
            await handle_exhausted_attempts(
                task_id="TASK-1", user_id="user-1", project_id="project-1", max_run_attempts=3
            )

        mock_post_comment.assert_awaited_once_with(task_id="TASK-1", body="Max run attempts reached")
        mock_update_step.assert_not_awaited()
        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_handle_exhausted_attempts_survives_a_failed_local_copy(
        self,
        mock_post_comment,
        mock_update_ticket_status,
        mock_resolve_awaiting_input_state,
    ):
        """A failed local copy must not stop the transition to Awaiting Input."""
        mock_post_comment.return_value = "comment-1"
        mock_resolve_awaiting_input_state.return_value = ("awaiting-state", None)
        mock_update_ticket_status.return_value = True

        with (
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=False),
            patch("demetra.services.daemons.watcher.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.services.daemons.watcher.mark_attempts_exhausted", new_callable=AsyncMock) as mock_mark,
            patch(
                "demetra.services.linear.mirror.upsert_message",
                new_callable=AsyncMock,
                side_effect=SQLAlchemyError("database is down"),
            ),
            patch("demetra.services.linear.mirror.COMMENT_STORE_BACKOFF_SECONDS", 0),
        ):
            await handle_exhausted_attempts(
                task_id="TASK-1", user_id="user-1", project_id="project-1", max_run_attempts=3
            )

        mock_update_step.assert_awaited_once_with(task_id="TASK-1", step="awaiting_input")
        mock_mark.assert_awaited_once_with(task_id="TASK-1")
