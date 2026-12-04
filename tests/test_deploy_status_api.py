import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from demetra.app import app
from demetra.library.models import DeployStatus, UserResponse


DEPLOY_PATH = "/api/v1/deploy/status"

WS_PATH = "/ws/v1/watcher/deploy"


def _user() -> UserResponse:
    return UserResponse(id="user-1", github_username="tester", email="tester@example.com", role="user")


class TestDeployStatusEndpoint:
    def test_returns_the_version_and_the_rollout_counts(self):
        status = DeployStatus(updated=2, busy=1, total=3, target_revision="abc", state="completed")

        with (
            patch("demetra.api.deploy.read_app_version", return_value="1.2.3"),
            patch("demetra.api.deploy.read_deploy_status", new_callable=AsyncMock, return_value=status),
        ):
            response = TestClient(app).get(DEPLOY_PATH)

        assert response.status_code == 200
        assert response.json() == {
            "version": "1.2.3",
            "deploy": {"updated": 2, "busy": 1, "total": 3, "target_revision": "abc", "state": "completed"},
        }

    def test_degrades_to_an_empty_status_when_the_broker_is_unreachable(self):
        connection = MagicMock()
        connection.get.side_effect = RedisError("broker down")

        with (
            patch("demetra.api.deploy.read_app_version", return_value="1.2.3"),
            patch("demetra.services.persistence.status_bus.connection", connection),
        ):
            response = TestClient(app).get(DEPLOY_PATH)

        assert response.status_code == 200
        assert response.json()["deploy"] == {
            "updated": 0,
            "busy": 0,
            "total": 0,
            "target_revision": None,
            "state": None,
        }


class TestDeployWebsocket:
    def test_rejects_missing_auth_token(self):
        with TestClient(app).websocket_connect(WS_PATH) as ws:
            message = ws.receive()

        assert message["type"] == "websocket.close"
        assert message["code"] == 4001

    def test_rejects_an_invalid_auth_token(self):
        with patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock) as mock_get_user:
            mock_get_user.return_value = None

            with TestClient(app).websocket_connect(WS_PATH, cookies={"auth_token": "invalid"}) as ws:
                message = ws.receive()

        assert message["type"] == "websocket.close"
        assert message["code"] == 4003

    def test_sends_the_snapshot_then_the_published_status(self):
        published = DeployStatus(updated=2, busy=0, total=2, target_revision="abc")
        snapshot = DeployStatus(updated=1, busy=1, total=2)

        async def stream(*, on_ready=None):
            if on_ready is not None:
                on_ready()
            yield published
            await asyncio.Event().wait()

        with (
            patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock, return_value=_user()),
            patch("demetra.api.watcher.read_deploy_status", new_callable=AsyncMock, return_value=snapshot),
            patch("demetra.api.watcher.subscribe_deploy_status", side_effect=stream),
        ):
            with TestClient(app).websocket_connect(WS_PATH, cookies={"auth_token": "valid"}) as ws:
                first = ws.receive_json()
                second = ws.receive_json()

        assert first == {
            "type": "deploy",
            "data": {"updated": 1, "busy": 1, "total": 2, "target_revision": None, "state": None},
        }
        assert second == {
            "type": "deploy",
            "data": {"updated": 2, "busy": 0, "total": 2, "target_revision": "abc", "state": None},
        }

    def test_reads_the_snapshot_only_after_the_subscription_is_live(self):
        order: list[str] = []
        snapshot = DeployStatus(updated=1, busy=0, total=1)

        async def stream(*, on_ready=None):
            order.append("subscribed")
            if on_ready is not None:
                on_ready()
            await asyncio.Event().wait()
            yield DeployStatus()

        async def read_status():
            order.append("snapshot")
            return snapshot

        with (
            patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock, return_value=_user()),
            patch("demetra.api.watcher.read_deploy_status", side_effect=read_status),
            patch("demetra.api.watcher.subscribe_deploy_status", side_effect=stream),
        ):
            with TestClient(app).websocket_connect(WS_PATH, cookies={"auth_token": "valid"}) as ws:
                ws.receive_json()

        assert order == ["subscribed", "snapshot"]

    def test_closes_when_the_subscription_never_becomes_live(self):
        async def stream(*, on_ready=None):
            await asyncio.Event().wait()
            yield DeployStatus()

        with (
            patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock, return_value=_user()),
            patch("demetra.api.watcher.subscribe_deploy_status", side_effect=stream),
            patch("demetra.api.watcher.SUBSCRIPTION_READY_TIMEOUT", 0.01),
        ):
            with TestClient(app).websocket_connect(WS_PATH, cookies={"auth_token": "valid"}) as ws:
                message = ws.receive()

        assert message["type"] == "websocket.close"
        assert message["code"] == 4002
