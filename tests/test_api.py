import asyncio
import tempfile
import time
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from demetra.api.watcher import watcher_logs
from demetra.app import app
from demetra.library.exceptions import LinearError
from demetra.library.models import SessionHistory, SessionState, ToolUsage, UserResponse
from demetra.services.linear import create_linear_ticket
from demetra.services.persistence.status_bus import deleted_session_state


class TestLinearService:
    @pytest.fixture
    def mock_linear_full(self, linear_full_settings):
        with (
            patch("demetra.settings.LINEAR", linear_full_settings),
            patch("demetra.services.linear.LINEAR", linear_full_settings),
        ):
            yield

    @pytest.mark.asyncio
    async def test_create_linear_ticket_returns_ticket_info(
        self,
        mock_linear_full,
        linear_issue_id: str,
        linear_identifier: str,
        linear_graphql_response_success: dict,
    ):
        with (
            patch("demetra.services.linear.get_query", new_callable=AsyncMock, return_value="mutation IssueCreate..."),
            patch(
                "demetra.services.linear.graphql_request",
                new_callable=AsyncMock,
                return_value=linear_graphql_response_success,
            ),
        ):
            result = await create_linear_ticket("Test", "Desc", "Req", "AC")

        assert result["ticket_id"] == linear_issue_id
        assert result["identifier"] == linear_identifier
        assert "title" in result

    @pytest.mark.asyncio
    async def test_create_linear_ticket_raises_on_failure(
        self,
        mock_linear_full,
        linear_graphql_response_failure: dict,
    ):
        with (
            patch("demetra.services.linear.get_query", new_callable=AsyncMock, return_value="mutation IssueCreate..."),
            patch(
                "demetra.services.linear.graphql_request",
                new_callable=AsyncMock,
                return_value=linear_graphql_response_failure,
            ),
        ):
            with pytest.raises(LinearError, match="Failed to create Linear ticket"):
                await create_linear_ticket("Test", "Desc", "Req", "AC")


class TestWatcherLogsWebSocket:
    WS_PATH = "/ws/v1/watcher/logs"
    TASK_ID = "00000000-0000-4000-8000-000000000001"

    @pytest.mark.asyncio
    async def test_websocket_rejects_missing_auth_token(self):
        with TestClient(app).websocket_connect(self.WS_PATH) as ws:
            message = ws.receive()
            assert message["type"] == "websocket.close"
            assert message["code"] == 4001

    @pytest.mark.asyncio
    async def test_websocket_rejects_invalid_auth_token(self):
        with patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = None

            with TestClient(app).websocket_connect(
                f"{self.WS_PATH}?task_id={self.TASK_ID}",
                cookies={"auth_token": "valid_token"},
            ) as ws:
                message = ws.receive()
                assert message["type"] == "websocket.close"
                assert message["code"] == 4003

    @pytest.mark.asyncio
    async def test_websocket_rejects_task_id_with_trailing_newline(self):
        with patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")

            with TestClient(app).websocket_connect(
                f"{self.WS_PATH}?task_id={self.TASK_ID}%0A",
                cookies={"auth_token": "valid_token"},
            ) as ws:
                message = ws.receive()
                assert message["type"] == "websocket.close"
                assert message["code"] == 4000

    @pytest.mark.asyncio
    async def test_websocket_emits_log_envelope(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir)
            session_dir = log_dir / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            log_file = session_dir / f"{self.TASK_ID}.log"
            log_file.write_text("test log line\n")

            with (
                patch("demetra.api.watcher.LOG_DIR", log_dir),
                patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user,
                patch("demetra.api.watcher.get_session_state", new_callable=AsyncMock) as mock_step,
            ):
                mock_get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")
                mock_step.return_value = SessionState(step="initial", name="Test Session")

                with TestClient(app).websocket_connect(
                    f"{self.WS_PATH}?task_id={self.TASK_ID}",
                    cookies={"auth_token": "valid_token"},
                ) as ws:
                    # First message should be initial status
                    status_msg = ws.receive_json()
                    assert status_msg["type"] == "status"
                    assert status_msg["data"]["step"] == "initial"
                    assert status_msg["data"]["name"] == "Test Session"
                    assert status_msg["data"]["is_research"] is False

                    # Next should be the log line
                    log_msg = ws.receive_json()
                    assert log_msg["type"] == "log"
                    assert log_msg["data"]["text"] == "test log line"

    @pytest.mark.asyncio
    async def test_websocket_streams_logs_for_pending_session_without_session_id(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A session row without an opencode session id (e.g. still on the plan
        step) must still connect and stream its log file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir)
            session_dir = log_dir / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            log_file = session_dir / f"{self.TASK_ID}.log"
            log_file.write_text("plan step log line\n")

            with (
                patch("demetra.api.watcher.LOG_DIR", log_dir),
                patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user,
                patch("demetra.api.watcher.get_session_state", new_callable=AsyncMock) as mock_step,
            ):
                mock_get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")
                mock_step.return_value = SessionState(step="plan", name="Test Session")

                with TestClient(app).websocket_connect(
                    f"{self.WS_PATH}?task_id={self.TASK_ID}",
                    cookies={"auth_token": "valid_token"},
                ) as ws:
                    status_msg = ws.receive_json()
                    assert status_msg["type"] == "status"
                    assert status_msg["data"]["step"] == "plan"

                    log_msg = ws.receive_json()
                    assert log_msg["type"] == "log"
                    assert log_msg["data"]["text"] == "plan step log line"

    @pytest.mark.asyncio
    async def test_websocket_streams_logs_before_session_row_exists(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A task without a session row yet must still stream its task-keyed
        log file, since the log file is created before the session row."""
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir)
            session_dir = log_dir / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            log_file = session_dir / f"{self.TASK_ID}.log"
            log_file.write_text("early log line\n")

            with (
                patch("demetra.api.watcher.LOG_DIR", log_dir),
                patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user,
                patch("demetra.api.watcher.get_session_state", new_callable=AsyncMock) as mock_step,
                patch("demetra.api.watcher.asyncio.sleep", new_callable=AsyncMock),
            ):
                mock_get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")
                mock_step.return_value = None

                with TestClient(app).websocket_connect(
                    f"{self.WS_PATH}?task_id={self.TASK_ID}",
                    cookies={"auth_token": "valid_token"},
                ) as ws:
                    log_msg = ws.receive_json()
                    assert log_msg["type"] == "log"
                    assert log_msg["data"]["text"] == "early log line"

    @staticmethod
    @contextmanager
    def _watched_socket(statuses, *, broker_down: bool = False, session_hook=None):
        """Open an authenticated socket over a temporary log dir and a fake subscription.

        A deleted status makes the endpoint close the socket itself, which
        starlette's test client reports as a cancellation while tearing the
        websocket session down; that is the behaviour under test, so it is
        ignored.

        Args:
            statuses: The async generator the subscription patch returns.
            broker_down: Whether to patch the loop's sleep so the polling fallback runs hot.
            session_hook: Optional side effect for the session-state lookup.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir)
            session_dir = log_dir / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            (session_dir / f"{TestWatcherLogsWebSocket.TASK_ID}.log").touch()

            with ExitStack() as stack:
                stack.enter_context(patch("demetra.api.watcher.LOG_DIR", log_dir))
                get_user = stack.enter_context(patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock))
                get_state = stack.enter_context(patch("demetra.api.watcher.get_session_state", new_callable=AsyncMock))
                stack.enter_context(patch("demetra.api.watcher.subscribe_session_statuses", statuses))
                if broker_down:
                    stack.enter_context(patch("demetra.api.watcher.asyncio.sleep", new_callable=AsyncMock))

                get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")
                if session_hook is None:
                    get_state.return_value = SessionState(step="initial", name="Test Session")
                else:
                    get_state.side_effect = session_hook

                try:
                    with TestClient(app).websocket_connect(
                        f"{TestWatcherLogsWebSocket.WS_PATH}?task_id={TestWatcherLogsWebSocket.TASK_ID}",
                        cookies={"auth_token": "valid_token"},
                    ) as ws:
                        yield ws, get_state
                except CancelledError:
                    pass

    @pytest.mark.asyncio
    async def test_websocket_emits_published_status_change(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            msg1 = ws.receive_json()
            assert msg1["type"] == "status"
            assert msg1["data"]["step"] == "initial"
            assert msg1["data"]["feedback_loops"] == {"review": 0, "test": 0}

            msg2 = ws.receive_json()
            assert msg2["type"] == "status"
            assert msg2["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_ignores_statuses_of_another_task(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield ("00000000-0000-4000-8000-000000000009", "user-123", SessionState(step="review", name="Other"))
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"
            assert ws.receive_json()["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_ignores_statuses_owned_by_another_user(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A task can be watched before its session row exists, so ownership is
        re-checked on every published status, not only at connect time."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, "other-user", SessionState(step="review", name="Other User Session"))
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"
            assert ws.receive_json()["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_drops_ownerless_statuses(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """An ownerless session is invisible to the user-scoped snapshot, so its
        status must not reach a socket the snapshot would not have shown it to."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, None, SessionState(step="plan", name="Ownerless Session"))
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"
            assert ws.receive_json()["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_drops_a_status_published_out_of_order(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A broadcaster that read the session before a fresher one must not move
        the client backwards when it publishes last."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, "user-123", SessionState(step="completed", name="Test Session", revision=20))
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session", revision=10))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"
            assert ws.receive_json()["data"]["step"] == "completed"

    @pytest.mark.asyncio
    async def test_websocket_keeps_a_newer_status_with_the_same_content(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A same-content status still advances the ordering mark, so a later
        status with a revision between the two cannot be applied."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session", revision=30))
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session", revision=20))
            yield (self.TASK_ID, "user-123", SessionState(step="review", name="Test Session", revision=25))
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"
            assert ws.receive_json()["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_does_not_poll_the_session_continuously_when_subscribed(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            await asyncio.Event().wait()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

        with self._watched_socket(published_statuses) as (ws, get_state):
            assert ws.receive_json()["data"]["step"] == "initial"
            reads = get_state.await_count
            time.sleep(1.2)

            assert get_state.await_count == reads
            get_state.assert_awaited_with(task_id=self.TASK_ID, user_id="user-123")

    @pytest.mark.asyncio
    async def test_websocket_reconciles_a_lost_publication_while_subscribed(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A publication lost on the producer side never ends the subscription, so
        the status is still re-read at the reconciliation cadence."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            await asyncio.Event().wait()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

        step_call_count = 0

        async def session_states(task_id: str, user_id: str | None = None):
            nonlocal step_call_count
            step_call_count += 1
            step = "initial" if step_call_count <= 2 else "build"
            return SessionState(step=step, name="Test Session")

        with (
            patch("demetra.api.watcher.STATUS_RECONCILE_TICKS", 1),
            patch("demetra.api.watcher.LOG_POLL_INTERVAL", 0.02),
            self._watched_socket(published_statuses, session_hook=session_states) as (ws, _),
        ):
            assert ws.receive_json()["data"]["step"] == "initial"

            msg2 = ws.receive_json()
            assert msg2["type"] == "status"
            assert msg2["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_snapshots_the_state_after_subscribing(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A transition committed while the connection was being set up must not
        be lost: the snapshot is read only once the subscription is live."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            await asyncio.Event().wait()
            yield (self.TASK_ID, "user-123", SessionState(step="completed", name="Test Session"))

        read_count = 0

        async def session_states(task_id: str, user_id: str | None = None):
            nonlocal read_count
            read_count += 1
            step = "initial" if read_count == 1 else "completed"
            return SessionState(step=step, name="Test Session")

        with self._watched_socket(published_statuses, session_hook=session_states) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "completed"

    @pytest.mark.asyncio
    async def test_websocket_closes_when_session_deleted(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield (self.TASK_ID, "user-123", deleted_session_state())
            await asyncio.Event().wait()

        with self._watched_socket(published_statuses) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"

            msg2 = ws.receive_json()
            assert msg2["type"] == "status"
            assert msg2["data"]["step"] == "deleted"

    @pytest.mark.asyncio
    async def test_websocket_polls_the_session_when_the_broker_is_unavailable(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        async def failing_statuses(*, on_ready=None):
            raise RedisError("broker down")
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

        step_call_count = 0

        async def session_states(task_id: str, user_id: str | None = None):
            nonlocal step_call_count
            step_call_count += 1
            step = "initial" if step_call_count <= 2 else "build"
            return SessionState(step=step, name="Test Session")

        with self._watched_socket(failing_statuses, broker_down=True, session_hook=session_states) as (ws, _):
            assert ws.receive_json()["data"]["step"] == "initial"

            msg2 = ws.receive_json()
            assert msg2["type"] == "status"
            assert msg2["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_closes_when_the_session_is_deleted_while_connecting(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A session deleted after the ownership check must end the stream, since
        its deletion publication can precede the subscription being registered."""

        async def published_statuses(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            await asyncio.Event().wait()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

        read_count = 0

        async def session_states(task_id: str, user_id: str | None = None):
            nonlocal read_count
            read_count += 1
            return SessionState(step="initial", name="Test Session") if read_count == 1 else None

        with self._watched_socket(published_statuses, session_hook=session_states) as (ws, _):
            msg = ws.receive_json()
            assert msg["type"] == "status"
            assert msg["data"]["step"] == "deleted"

    @pytest.mark.asyncio
    async def test_websocket_polls_when_the_subscription_never_becomes_ready(
        self,
        mock_create_linear_ticket: AsyncMock,
    ):
        """A broker that accepts the connection but never completes SUBSCRIBE must
        still produce updates instead of a permanently stale stream."""

        async def stalled_statuses(*, on_ready=None):
            await asyncio.Event().wait()
            yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

        step_call_count = 0

        async def session_states(task_id: str, user_id: str | None = None):
            nonlocal step_call_count
            step_call_count += 1
            step = "initial" if step_call_count <= 2 else "build"
            return SessionState(step=step, name="Test Session")

        with (
            patch("demetra.api.watcher.SUBSCRIPTION_READY_TIMEOUT", 0.05),
            self._watched_socket(stalled_statuses, broker_down=True, session_hook=session_states) as (ws, _),
        ):
            assert ws.receive_json()["data"]["step"] == "initial"

            msg2 = ws.receive_json()
            assert msg2["type"] == "status"
            assert msg2["data"]["step"] == "build"

    @pytest.mark.asyncio
    async def test_websocket_stops_streaming_when_client_disconnects(self):
        class DisconnectingWebSocket:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def accept(self) -> None:
                return None

            async def receive(self) -> dict:
                return {"type": "websocket.disconnect", "code": 1000}

            async def send_json(self, data: dict) -> None:
                self.sent.append(data)

            async def close(self, code: int = 1000, reason: str | None = None) -> None:
                return None

        websocket = DisconnectingWebSocket()

        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir)
            session_dir = log_dir / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            log_file = session_dir / f"{self.TASK_ID}.log"
            log_file.write_text("test log line\n")

            async def published_statuses(*, on_ready=None):
                if on_ready is not None:
                    on_ready()
                await asyncio.Event().wait()
                yield (self.TASK_ID, "user-123", SessionState(step="build", name="Test Session"))

            with (
                patch("demetra.api.watcher.LOG_DIR", log_dir),
                patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user,
                patch("demetra.api.watcher.get_session_state", new_callable=AsyncMock) as mock_step,
                patch("demetra.api.watcher.subscribe_session_statuses", published_statuses),
            ):
                mock_get_user.return_value = UserResponse(id="user-123", github_username="testuser", role="admin")
                mock_step.return_value = SessionState(step="initial", name="Test Session")

                await asyncio.wait_for(
                    watcher_logs(
                        websocket=cast(WebSocket, websocket),
                        auth_token="valid_token",
                        task_id=self.TASK_ID,
                        token=None,
                    ),
                    timeout=5,
                )

        assert [message["type"] for message in websocket.sent] == ["status", "log"]


class TestUserKeysEndpoint:
    def test_update_keys_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.patch("/api/v1/users/me/keys", json={"keys": {"some_key": "some_value"}})

        assert response.status_code == 401

    def test_update_keys_returns_401_with_invalid_token(self):
        with patch("demetra.services.auth.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = None

            client = TestClient(app, raise_server_exceptions=False)
            response = client.patch(
                "/api/v1/users/me/keys",
                json={"keys": {"some_key": "some_value"}},
                cookies={"auth_token": "invalid_token"},
            )

            assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_update_keys_returns_success_on_valid_data(
        self,
        authenticated_client: TestClient,
    ):
        with patch("demetra.api.users.update_user_keys", new_callable=AsyncMock) as mock_update_keys:
            response = authenticated_client.patch(
                "/api/v1/users/me/keys",
                json={"keys": {"some_key": "some_value"}},
            )

            assert response.status_code == 200
            assert response.json()["message"] == "Keys updated successfully"
            mock_update_keys.assert_called_once_with(user_id="test_user_id", keys={"some_key": "some_value"})


class TestProjectEndpoints:
    def test_list_projects_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/api/v1/projects")

        assert response.status_code == 401

    def test_list_projects_returns_401_with_invalid_token(self):
        with patch("demetra.services.auth.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = None

            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/api/v1/projects", cookies={"auth_token": "invalid_token"})

            assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_list_projects_returns_projects_for_authenticated_user(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.get_projects_by_user",
            new_callable=AsyncMock,
        ) as mock_get_projects:
            mock_get_projects.return_value = [
                {
                    "id": "project-1",
                    "user_id": "test_user_id",
                    "linear_project_id": "linear-123",
                    "name": "Test Project",
                    "state": "active",
                    "repository_url": "https://github.com/test/repo",
                    "repository_name": "repo",
                    "repository_owner": "test",
                    "local_path": "/home/user/projects/test/repo",
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
            ]

            response = authenticated_client.get("/api/v1/projects")

            assert response.status_code == 200
            data = response.json()
            assert len(data) == 1
            assert data[0]["name"] == "Test Project"

    def test_create_project_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/api/v1/projects",
            json={"name": "Test", "repository_url": "https://github.com/test/repo"},
        )

        assert response.status_code == 401

    def test_create_project_returns_400_on_empty_name(self, authenticated_client: TestClient):
        response = authenticated_client.post(
            "/api/v1/projects",
            json={"name": "  ", "repository_url": "https://github.com/test/repo"},
        )

        assert response.status_code == 400
        assert "name" in response.json()["detail"].lower()

    def test_create_project_returns_400_on_empty_url(self, authenticated_client: TestClient):
        response = authenticated_client.post(
            "/api/v1/projects",
            json={"name": "Test", "repository_url": "  "},
        )

        assert response.status_code == 400
        assert "url" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_create_project_creates_project_for_authenticated_user(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.setup_project",
            new_callable=AsyncMock,
        ) as mock_setup_project:
            with patch(
                "demetra.api.projects.create_project",
                new_callable=AsyncMock,
            ) as mock_create_project:
                with patch(
                    "demetra.api.projects.update_project",
                    new_callable=AsyncMock,
                ) as mock_update_project:
                    mock_setup_project.return_value = {
                        "local_path": "/home/user/projects/test/repo",
                        "db_name": "test",
                        "db_user": "test",
                        "db_password": "test-password",
                    }
                    mock_create_project.return_value = {
                        "id": "new-project-id",
                        "user_id": "test_user_id",
                        "linear_project_id": None,
                        "name": "New Project",
                        "repository_url": "https://github.com/test/repo",
                        "local_path": None,
                        "state": "provisioning",
                        "created_at": "2026-01-01T00:00:00",
                        "updated_at": "2026-01-01T00:00:00",
                    }
                    mock_update_project.return_value = {
                        "id": "new-project-id",
                        "user_id": "test_user_id",
                        "linear_project_id": None,
                        "name": "New Project",
                        "repository_url": "https://github.com/test/repo",
                        "local_path": "/home/user/projects/test/repo",
                        "state": "active",
                        "created_at": "2026-01-01T00:00:00",
                        "updated_at": "2026-01-01T00:00:00",
                    }

                    response = authenticated_client.post(
                        "/api/v1/projects",
                        json={"name": "New Project", "repository_url": "https://github.com/test/repo"},
                    )

                    assert response.status_code == 200

    def test_delete_project_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.delete("/api/v1/projects/project-id")

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_delete_project_deletes_project_for_authenticated_user(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.delete_project",
            new_callable=AsyncMock,
        ) as mock_delete_project:
            response = authenticated_client.delete("/api/v1/projects/project-id")

            assert response.status_code == 200
            mock_delete_project.assert_called_once_with(project_id="project-id", user_id="test_user_id")


class TestProjectEnvironmentEndpoints:
    def test_list_environment_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/api/v1/projects/project-id/environment")

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_list_environment_returns_entries(
        self,
        authenticated_client: TestClient,
    ):
        with (
            patch(
                "demetra.api.projects.get_project_by_id",
                new_callable=AsyncMock,
                return_value={"id": "project-id"},
            ),
            patch(
                "demetra.api.projects.list_project_environments",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "id": "env-1",
                        "project_id": "project-id",
                        "key": "DATABASE_URL",
                        "value": "postgres://localhost/db",
                        "type": "text",
                    }
                ],
            ) as mock_list,
        ):
            response = authenticated_client.get("/api/v1/projects/project-id/environment")

            assert response.status_code == 200
            data = response.json()
            assert len(data) == 1
            assert data[0]["key"] == "DATABASE_URL"
            assert data[0]["value"] == "postgres://localhost/db"
            assert data[0]["type"] == "text"
            assert data[0]["project_id"] == "project-id"
            mock_list.assert_called_once_with(project_id="project-id", user_id="test_user_id")

    @pytest.mark.asyncio
    async def test_list_environment_masks_encrypted_values(
        self,
        authenticated_client: TestClient,
    ):
        with (
            patch(
                "demetra.api.projects.get_project_by_id",
                new_callable=AsyncMock,
                return_value={"id": "project-id"},
            ),
            patch(
                "demetra.api.projects.list_project_environments",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "id": "env-1",
                        "project_id": "project-id",
                        "key": "API_KEY",
                        "value": "********",
                        "type": "encrypted",
                    }
                ],
            ),
        ):
            response = authenticated_client.get("/api/v1/projects/project-id/environment")

            assert response.status_code == 200
            data = response.json()
            assert data[0]["value"] == "********"
            assert data[0]["type"] == "encrypted"

    @pytest.mark.asyncio
    async def test_list_environment_masks_sensitive_plaintext_keys(
        self,
        authenticated_client: TestClient,
    ):
        with (
            patch(
                "demetra.api.projects.get_project_by_id",
                new_callable=AsyncMock,
                return_value={"id": "project-id"},
            ),
            patch(
                "demetra.api.projects.list_project_environments",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "id": "env-1",
                        "project_id": "project-id",
                        "key": "STRIPE_API_KEY",
                        "value": "sk_live_123",
                        "type": "text",
                    },
                    {
                        "id": "env-2",
                        "project_id": "project-id",
                        "key": "DATABASE_URL",
                        "value": "postgres://localhost/db",
                        "type": "text",
                    },
                ],
            ),
        ):
            response = authenticated_client.get("/api/v1/projects/project-id/environment")

            assert response.status_code == 200
            data = response.json()
            by_key = {entry["key"]: entry for entry in data}
            assert by_key["STRIPE_API_KEY"]["value"] == "********"
            assert by_key["DATABASE_URL"]["value"] == "postgres://localhost/db"

    @pytest.mark.asyncio
    async def test_list_environment_returns_404_for_missing_project(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.list_project_environments",
            new_callable=AsyncMock,
            side_effect=LookupError("missing"),
        ):
            response = authenticated_client.get("/api/v1/projects/project-id/environment")

            assert response.status_code == 404

    def test_upsert_environment_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.put(
            "/api/v1/projects/project-id/environment/API_KEY",
            json={"value": "secret"},
        )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_upsert_environment_creates_entry(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.upsert_project_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "project_id": "project-id",
                "key": "DATABASE_URL",
                "value": "postgres://localhost/db",
                "type": "text",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/projects/project-id/environment/DATABASE_URL",
                json={"value": "postgres://localhost/db"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["key"] == "DATABASE_URL"
            assert data["value"] == "postgres://localhost/db"
            assert data["type"] == "text"
            mock_upsert.assert_called_once_with(
                project_id="project-id",
                user_id="test_user_id",
                key="DATABASE_URL",
                value="postgres://localhost/db",
                env_type="text",
                previous_key=None,
            )

    @pytest.mark.asyncio
    async def test_upsert_environment_masks_sensitive_plaintext_key(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.upsert_project_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "project_id": "project-id",
                "key": "API_KEY",
                "value": "secret",
                "type": "text",
            },
        ):
            response = authenticated_client.put(
                "/api/v1/projects/project-id/environment/API_KEY",
                json={"value": "secret"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["key"] == "API_KEY"
            assert data["value"] == "********"
            assert data["type"] == "text"

    @pytest.mark.asyncio
    async def test_upsert_environment_with_encrypted_type(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.upsert_project_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "project_id": "project-id",
                "key": "API_KEY",
                "value": "********",
                "type": "encrypted",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/projects/project-id/environment/API_KEY",
                json={"value": "secret", "type": "encrypted"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["type"] == "encrypted"
            assert data["value"] == "********"
            mock_upsert.assert_called_once_with(
                project_id="project-id",
                user_id="test_user_id",
                key="API_KEY",
                value="secret",
                env_type="encrypted",
                previous_key=None,
            )

    def test_upsert_environment_rejects_invalid_type(
        self,
        authenticated_client: TestClient,
    ):
        response = authenticated_client.put(
            "/api/v1/projects/project-id/environment/API_KEY",
            json={"value": "secret", "type": "binary"},
        )

        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_upsert_environment_passes_previous_key(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.upsert_project_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "project_id": "project-id",
                "key": "API_KEY_V2",
                "value": "********",
                "type": "encrypted",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/projects/project-id/environment/API_KEY_V2",
                json={"value": "", "type": "encrypted", "previous_key": "API_KEY"},
            )

            assert response.status_code == 200
            mock_upsert.assert_called_once_with(
                project_id="project-id",
                user_id="test_user_id",
                key="API_KEY_V2",
                value="",
                env_type="encrypted",
                previous_key="API_KEY",
            )

    @pytest.mark.asyncio
    async def test_upsert_environment_returns_404_for_missing_project(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.upsert_project_environment",
            new_callable=AsyncMock,
            side_effect=LookupError("missing"),
        ):
            response = authenticated_client.put(
                "/api/v1/projects/project-id/environment/API_KEY",
                json={"value": "secret"},
            )

            assert response.status_code == 404

    def test_delete_environment_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.delete("/api/v1/projects/project-id/environment/API_KEY")

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_delete_environment_removes_entry(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.delete_project_environment",
            new_callable=AsyncMock,
        ) as mock_delete:
            response = authenticated_client.delete("/api/v1/projects/project-id/environment/API_KEY")

            assert response.status_code == 200
            assert response.json()["message"] == "Environment variable deleted successfully"
            mock_delete.assert_called_once_with(
                project_id="project-id",
                user_id="test_user_id",
                key="API_KEY",
            )

    @pytest.mark.asyncio
    async def test_delete_environment_returns_404_for_missing_project(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.projects.delete_project_environment",
            new_callable=AsyncMock,
            side_effect=LookupError("missing"),
        ):
            response = authenticated_client.delete("/api/v1/projects/project-id/environment/API_KEY")

            assert response.status_code == 404


class TestUserEnvironmentEndpoint:
    def test_list_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/api/v1/users/me/env")

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_list_returns_user_entries(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.list_user_environments",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "env-1",
                    "user_id": "test_user_id",
                    "key": "SHARED_KEY",
                    "value": "shared-value",
                    "type": "text",
                }
            ],
        ) as mock_list:
            response = authenticated_client.get("/api/v1/users/me/env")

            assert response.status_code == 200
            data = response.json()
            assert len(data) == 1
            assert data[0]["key"] == "SHARED_KEY"
            assert data[0]["value"] == "shared-value"
            assert data[0]["type"] == "text"
            assert data[0]["scope"] == "user"
            mock_list.assert_called_once_with(user_id="test_user_id")

    def test_upsert_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.put(
            "/api/v1/users/me/env/SHARED_KEY",
            json={"value": "secret"},
        )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_upsert_creates_entry(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.upsert_user_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "user_id": "test_user_id",
                "key": "SHARED_KEY",
                "value": "secret",
                "type": "text",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/users/me/env/SHARED_KEY",
                json={"value": "secret"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["key"] == "SHARED_KEY"
            assert data["value"] == "secret"
            assert data["type"] == "text"
            assert data["scope"] == "user"
            mock_upsert.assert_called_once_with(
                user_id="test_user_id",
                key="SHARED_KEY",
                value="secret",
                env_type="text",
                previous_key=None,
            )

    @pytest.mark.asyncio
    async def test_upsert_passes_previous_key(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.upsert_user_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "user_id": "test_user_id",
                "key": "SHARED_KEY_V2",
                "value": "********",
                "type": "encrypted",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/users/me/env/SHARED_KEY_V2",
                json={"value": "", "type": "encrypted", "previous_key": "SHARED_KEY"},
            )

            assert response.status_code == 200
            mock_upsert.assert_called_once_with(
                user_id="test_user_id",
                key="SHARED_KEY_V2",
                value="",
                env_type="encrypted",
                previous_key="SHARED_KEY",
            )

    @pytest.mark.asyncio
    async def test_upsert_with_encrypted_type(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.upsert_user_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "user_id": "test_user_id",
                "key": "API_TOKEN",
                "value": "********",
                "type": "encrypted",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/users/me/env/API_TOKEN",
                json={"value": "secret", "type": "encrypted"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["type"] == "encrypted"
            assert data["value"] == "********"
            mock_upsert.assert_called_once_with(
                user_id="test_user_id",
                key="API_TOKEN",
                value="secret",
                env_type="encrypted",
                previous_key=None,
            )

    def test_upsert_rejects_invalid_type(
        self,
        authenticated_client: TestClient,
    ):
        response = authenticated_client.put(
            "/api/v1/users/me/env/API_TOKEN",
            json={"value": "secret", "type": "binary"},
        )

        assert response.status_code in (400, 422)

    def test_upsert_rejects_overlong_value(
        self,
        authenticated_client: TestClient,
    ):
        response = authenticated_client.put(
            "/api/v1/users/me/env/API_TOKEN",
            json={"value": "x" * 8193},
        )

        assert response.status_code == 400
        assert "at most 8192" in response.json()["detail"]

    def test_upsert_accepts_value_at_length_boundary(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.upsert_user_environment",
            new_callable=AsyncMock,
            return_value={
                "id": "env-1",
                "user_id": "test_user_id",
                "key": "API_TOKEN",
                "value": "********",
                "type": "encrypted",
            },
        ) as mock_upsert:
            response = authenticated_client.put(
                "/api/v1/users/me/env/API_TOKEN",
                json={"value": "x" * 8192, "type": "encrypted"},
            )

            assert response.status_code == 200
            mock_upsert.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_upsert_returns_404_for_missing_user(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.upsert_user_environment",
            new_callable=AsyncMock,
            side_effect=LookupError("missing"),
        ):
            response = authenticated_client.put(
                "/api/v1/users/me/env/API_TOKEN",
                json={"value": "secret"},
            )

            assert response.status_code == 404

    def test_delete_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.delete("/api/v1/users/me/env/SHARED_KEY")

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_delete_removes_entry(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.delete_user_environment",
            new_callable=AsyncMock,
        ) as mock_delete:
            response = authenticated_client.delete("/api/v1/users/me/env/SHARED_KEY")

            assert response.status_code == 200
            assert response.json()["message"] == "Environment variable deleted successfully"
            mock_delete.assert_called_once_with(user_id="test_user_id", key="SHARED_KEY")

    @pytest.mark.asyncio
    async def test_delete_returns_404_for_missing_user(
        self,
        authenticated_client: TestClient,
    ):
        with patch(
            "demetra.api.users.delete_user_environment",
            new_callable=AsyncMock,
            side_effect=LookupError("missing"),
        ):
            response = authenticated_client.delete("/api/v1/users/me/env/SHARED_KEY")

            assert response.status_code == 404


class TestSessionHistoryEndpoint:
    def test_returns_401_without_auth_token(self):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/api/v1/sessions/TASK-123/history")
        assert response.status_code == 401

    def test_returns_401_with_invalid_token(self):
        with patch("demetra.services.auth.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = None

            client = TestClient(app, raise_server_exceptions=False)
            response = client.get(
                "/api/v1/sessions/TASK-123/history",
                cookies={"auth_token": "invalid_token"},
            )
            assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_returns_404_when_session_id_not_found(self, authenticated_client: TestClient):
        with patch(
            "demetra.api.sessions.get_session_state",
            new_callable=AsyncMock,
            return_value=None,
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")
            assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_returns_total_and_history(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                kind="invocation",
                step="plan",
                created_at="2026-01-01T00:00:00Z",
                length=1000,
                input_tokens=500,
                output_tokens=300,
                reasoning_tokens=100,
                cache_read_tokens=50,
                cache_write_tokens=50,
                tool_usage=[
                    ToolUsage(name="bash", calls=3, succeeded=2, failed=1, duration_ms=70),
                    ToolUsage(name="read", calls=1, succeeded=1, duration_ms=5),
                ],
                cost=0.05,
                price={"input": 0.3, "output": 1.2, "cache_read": 0.06, "cache_write": 0.0},
            ),
            SessionHistory(
                id="h2",
                session_id="session-abc",
                kind="invocation",
                step="build",
                created_at="2026-01-01T01:00:00Z",
                length=2500,
                input_tokens=1200,
                output_tokens=800,
                reasoning_tokens=300,
                cache_read_tokens=100,
                cache_write_tokens=100,
                tool_usage=[ToolUsage(name="bash", calls=2, succeeded=2, duration_ms=30)],
                cost=0.10,
                message="Plan agent failed (exit 1): quota exceeded",
            ),
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert set(data.keys()) == {"total", "tool_usage", "history"}
            assert data["total"] == {
                "length": 3500,
                "input_tokens": 1700,
                "output_tokens": 1100,
                "reasoning_tokens": 400,
                "cache_read_tokens": 150,
                "cache_write_tokens": 150,
                "cost": pytest.approx(0.15),
            }
            assert data["tool_usage"] == [
                {"name": "bash", "calls": 5, "succeeded": 4, "failed": 1, "duration_ms": 100},
                {"name": "read", "calls": 1, "succeeded": 1, "failed": 0, "duration_ms": 5},
            ]
            assert len(data["history"]) == 2
            assert data["history"][0]["step"] == "plan"
            assert data["history"][0]["input_tokens"] == 500
            assert data["history"][0]["output_tokens"] == 300
            assert data["history"][0]["price"] == {
                "input": 0.3,
                "output": 1.2,
                "cache_read": 0.06,
                "cache_write": 0.0,
            }
            assert data["history"][0]["tool_usage"] == [
                {"name": "bash", "calls": 3, "succeeded": 2, "failed": 1, "duration_ms": 70},
                {"name": "read", "calls": 1, "succeeded": 1, "failed": 0, "duration_ms": 5},
            ]
            assert data["history"][0]["message"] is None
            assert data["history"][1]["step"] == "build"
            assert data["history"][1]["input_tokens"] == 1200
            assert data["history"][1]["message"] == "Plan agent failed (exit 1): quota exceeded"

    @pytest.mark.asyncio
    async def test_tool_usage_ignores_step_rows(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                kind="step",
                step="plan",
                created_at="2026-01-01T00:00:00Z",
                tool_usage=[ToolUsage(name="bash", calls=9, succeeded=9)],
            )
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["tool_usage"] == []
            assert data["history"][0]["tool_usage"] == [
                {"name": "bash", "calls": 9, "succeeded": 9, "failed": 0, "duration_ms": 0}
            ]

    @pytest.mark.asyncio
    async def test_total_treats_null_tokens_as_zero(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                kind="invocation",
                step="plan",
                created_at="2026-01-01T00:00:00Z",
                length=1000,
                input_tokens=500,
                output_tokens=None,
                reasoning_tokens=None,
                cache_read_tokens=50,
                cache_write_tokens=None,
            ),
            SessionHistory(
                id="h2",
                session_id="session-abc",
                kind="invocation",
                step="build",
                created_at="2026-01-01T01:00:00Z",
                length=None,
                input_tokens=1200,
                output_tokens=800,
                reasoning_tokens=None,
                cache_read_tokens=None,
                cache_write_tokens=100,
            ),
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["total"] == {
                "length": 2650,
                "input_tokens": 1700,
                "output_tokens": 800,
                "reasoning_tokens": 0,
                "cache_read_tokens": 50,
                "cache_write_tokens": 100,
                "cost": 0.0,
            }

    @pytest.mark.asyncio
    async def test_total_for_empty_history_is_all_zeros(self, authenticated_client: TestClient):
        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["history"] == []
            assert data["total"] == {
                "length": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "cost": 0.0,
            }

    @pytest.mark.asyncio
    async def test_total_ignores_step_rows(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                step="plan",
                created_at="2026-01-01T00:00:00Z",
                length=100,
            ),
            SessionHistory(
                id="h2",
                session_id="session-abc",
                step="build",
                created_at="2026-01-01T01:00:00Z",
                length=350,
            ),
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["total"]["length"] == 0
            assert data["total"]["input_tokens"] == 0

    @pytest.mark.asyncio
    async def test_total_sums_only_invocation_rows(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                kind="invocation",
                step="plan",
                created_at="2026-01-01T00:00:00Z",
                input_tokens=500,
                output_tokens=200,
            ),
            SessionHistory(
                id="h2",
                session_id="session-abc",
                kind="step",
                step="completed",
                created_at="2026-01-01T01:00:00Z",
                input_tokens=999,
                output_tokens=999,
            ),
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["total"]["length"] == 700
            assert data["total"]["input_tokens"] == 500
            assert data["total"]["output_tokens"] == 200

    @pytest.mark.asyncio
    async def test_total_includes_llm_call_rows(self, authenticated_client: TestClient):
        mock_rows = [
            SessionHistory(
                id="h1",
                session_id="session-abc",
                kind="invocation",
                step="build",
                created_at="2026-01-01T00:00:00Z",
                input_tokens=500,
                output_tokens=200,
            ),
            SessionHistory(
                id="h2",
                session_id=None,
                task_id="TASK-123",
                kind="llm_call",
                step="summarize_plan",
                created_at="2026-01-01T00:30:00Z",
                length=400,
                input_tokens=300,
                output_tokens=100,
                cost=0.00042,
                price={"input": 0.3, "output": 1.2, "cache_read": 0.06, "cache_write": 0.0},
                model="openai/gpt-oss-120b",
                agent="openrouter",
            ),
        ]

        with (
            patch(
                "demetra.api.sessions.get_session_state",
                new_callable=AsyncMock,
                return_value={"task_id": "TASK-123"},
            ),
            patch(
                "demetra.api.sessions.get_session_history",
                new_callable=AsyncMock,
                return_value=mock_rows,
            ),
        ):
            response = authenticated_client.get("/api/v1/sessions/TASK-123/history")

            assert response.status_code == 200
            data = response.json()
            assert data["total"]["length"] == 1100
            assert data["total"]["input_tokens"] == 800
            assert data["total"]["output_tokens"] == 300
            assert data["total"]["cost"] == pytest.approx(0.00042)
            assert data["history"][1]["kind"] == "llm_call"
            assert data["history"][1]["step"] == "summarize_plan"
            assert data["history"][1]["model"] == "openai/gpt-oss-120b"
            assert data["history"][1]["agent"] == "openrouter"
            assert data["history"][1]["tool_usage"] == []
            assert data["tool_usage"] == []
