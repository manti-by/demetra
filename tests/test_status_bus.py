import json
from dataclasses import asdict
from unittest.mock import MagicMock, patch

from redis.exceptions import RedisError

from demetra.library.models import DeployStatus, SessionState
from demetra.services.persistence.status_bus import (
    SOCKET_TIMEOUT,
    connection,
    decode_deploy_status,
    decode_status,
    deleted_session_state,
    encode_deploy_status,
    encode_status,
    publish_deploy_status,
    publish_session_status,
    read_deploy_status,
    subscribe_deploy_status,
    subscribe_session_statuses,
)
from demetra.settings import DEPLOY_STATUS_KEY, REDIS_URL, STATUS_BUS_CHANNEL, STATUS_BUS_DEPLOY_CHANNEL


class FakePubSub:
    def __init__(self, messages: list[dict]) -> None:
        self.messages = list(messages)
        self.channel: str | None = None
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        self.channel = channel
        self.messages.insert(0, {"type": "subscribe", "channel": channel, "data": 1})

    async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float | None) -> dict | None:
        if not self.messages:
            return None
        return self.messages.pop(0)

    async def aclose(self) -> None:
        self.closed = True


class FakeAsyncClient:
    def __init__(self, pubsub: FakePubSub) -> None:
        self.pubsub_instance = pubsub
        self.closed = False

    def pubsub(self) -> FakePubSub:
        return self.pubsub_instance

    async def aclose(self) -> None:
        self.closed = True


class TestEncodeStatus:
    def test_encodes_the_task_id_its_owner_and_the_state(self):
        state = SessionState(step="build", name="Test Session", is_research=True)

        payload = json.loads(encode_status(task_id="TASK-1", user_id="user-1", state=state))

        assert payload == {"task_id": "TASK-1", "user_id": "user-1", "state": asdict(state)}

    def test_encodes_an_ownerless_session(self):
        payload = json.loads(encode_status(task_id="TASK-1", user_id=None, state=SessionState(step="plan", name="")))

        assert payload["user_id"] is None

    def test_the_encoded_state_carries_its_revision(self):
        state = SessionState(step="build", name="Test Session", revision=42)

        payload = json.loads(encode_status(task_id="TASK-1", user_id="user-1", state=state))

        assert payload["state"]["revision"] == 42

    def test_deleted_state_is_the_step_the_frontend_closes_on(self):
        assert deleted_session_state() == SessionState(step="deleted", name="")


class TestDecodeStatus:
    def test_decodes_a_payload_encoded_by_the_publisher(self):
        state = SessionState(step="review", name="Test Session", feedback_loops={"review": 2, "test": 1})

        assert decode_status(encode_status(task_id="TASK-1", user_id="user-1", state=state)) == (
            "TASK-1",
            "user-1",
            state,
        )

    def test_decodes_bytes_payloads(self):
        state = SessionState(step="plan", name="Test Session")
        payload = encode_status(task_id="TASK-1", user_id=None, state=state)

        assert decode_status(payload.encode()) == ("TASK-1", None, state)

    def test_round_trips_the_revision(self):
        state = SessionState(step="review", name="Test Session", revision=1234)

        decoded = decode_status(encode_status(task_id="TASK-1", user_id="user-1", state=state))

        assert decoded is not None
        assert decoded[2].revision == 1234

    def test_defaults_an_unreadable_revision(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "revision": "later"}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert decoded[2].revision == 0

    def test_defaults_a_non_finite_revision(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "revision": float("inf")}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert decoded[2].revision == 0

    def test_discards_invalid_json(self):
        assert decode_status("{not json") is None

    def test_discards_payloads_without_a_task_id_or_state(self):
        assert decode_status(json.dumps({"state": {"step": "plan"}})) is None
        assert decode_status(json.dumps({"task_id": "TASK-1"})) is None
        assert decode_status(json.dumps(["TASK-1"])) is None

    def test_discards_a_state_that_is_not_a_mapping(self):
        assert decode_status(json.dumps({"task_id": "TASK-1", "state": "build"})) is None

    def test_discards_a_state_without_a_step(self):
        assert decode_status(json.dumps({"task_id": "TASK-1", "state": {"name": "Test"}})) is None

    def test_ignores_fields_a_newer_publisher_may_add(self):
        payload = json.dumps(
            {"task_id": "TASK-1", "user_id": "user-1", "state": {"step": "build", "name": "Test", "extra": 1}}
        )

        assert decode_status(payload) == ("TASK-1", "user-1", SessionState(step="build", name="Test"))

    def test_defaults_missing_optional_state_fields(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "feedback_loops": {"review": "2"}}})

        assert decode_status(payload) == (
            "TASK-1",
            None,
            SessionState(step="build", name="", feedback_loops={"review": 2, "test": 0}),
        )

    def test_defaults_unreadable_feedback_loops(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "feedback_loops": {"review": "x"}}})

        assert decode_status(payload) == ("TASK-1", None, SessionState(step="build", name=""))

    def test_defaults_non_finite_feedback_loops(self):
        payload = json.dumps(
            {"task_id": "TASK-1", "state": {"step": "build", "feedback_loops": {"review": float("inf")}}}
        )

        assert decode_status(payload) == ("TASK-1", None, SessionState(step="build", name=""))


class TestActiveStepsRoundTrip:
    """Covers the concurrent agent steps travelling over the status bus."""

    def test_round_trips_two_active_steps_in_order(self):
        state = SessionState(step="build", name="S", active_steps=["build", "tests"])

        decoded = decode_status(encode_status(task_id="TASK-1", user_id="user-1", state=state))

        assert decoded is not None
        assert decoded[2] == state
        assert decoded[2].active_steps == ["build", "tests"]
        assert decoded[2].revision == state.revision

    def test_round_trips_duplicate_active_steps(self):
        state = SessionState(step="review", name="S", active_steps=["review", "review"])

        decoded = decode_status(encode_status(task_id="TASK-1", user_id=None, state=state))

        assert decoded is not None
        assert decoded[2].active_steps == ["review", "review"]
        assert len(decoded[2].active_steps) == 2


class TestDecodeActiveSteps:
    """Covers reading the concurrent agent steps from an arbitrary publisher."""

    def test_a_publisher_without_the_field_decodes_to_an_empty_set(self):
        payload = json.dumps({"task_id": "TASK-1", "user_id": "user-1", "state": {"step": "build", "name": "S"}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].active_steps) == []
        assert decoded[2].step == "build"

    def test_a_null_active_steps_value_decodes_to_an_empty_set(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "active_steps": None}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].active_steps) == []

    def test_a_non_list_active_steps_value_never_raises(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "active_steps": "build"}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].active_steps) == []

    def test_unusable_entries_are_dropped_from_the_list(self):
        payload = json.dumps(
            {
                "task_id": "TASK-1",
                "state": {"step": "build", "active_steps": ["build", None, 3, {"step": "tests"}, "tests"]},
            }
        )

        decoded = decode_status(payload)

        assert decoded is not None
        assert decoded[2].active_steps == ["build", "tests"]

    def test_a_state_without_a_step_is_still_discarded(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"active_steps": ["build", "tests"]}})

        assert decode_status(payload) is None


class TestSessionLabelsRoundTrip:
    """Covers the flow verdict travelling over the status bus."""

    def test_round_trips_the_labels(self):
        state = SessionState(step="build", name="S", labels=["FastTrack"])

        decoded = decode_status(encode_status(task_id="TASK-1", user_id="user-1", state=state))

        assert decoded is not None
        assert decoded[2].labels == ["FastTrack"]
        assert decoded[2].step == "build"


class TestDecodeLabels:
    """Covers reading the flow verdict from an arbitrary publisher."""

    def test_a_publisher_without_the_field_decodes_to_an_empty_set(self):
        payload = json.dumps({"task_id": "TASK-1", "user_id": "user-1", "state": {"step": "build", "name": "S"}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].labels) == []
        assert decoded[2].step == "build"

    def test_a_null_labels_value_decodes_to_an_empty_set(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "labels": None}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].labels) == []

    def test_a_non_list_labels_value_never_raises(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"step": "build", "labels": "FastTrack"}})

        decoded = decode_status(payload)

        assert decoded is not None
        assert list(decoded[2].labels) == []

    def test_unusable_entries_are_dropped_from_the_list(self):
        payload = json.dumps(
            {
                "task_id": "TASK-1",
                "state": {"step": "build", "labels": ["FastTrack", None, 3, {"a": 1}, "FullFlow"]},
            }
        )

        decoded = decode_status(payload)

        assert decoded is not None
        assert decoded[2].labels == ["FastTrack", "FullFlow"]

    def test_a_state_without_a_step_is_still_discarded(self):
        payload = json.dumps({"task_id": "TASK-1", "state": {"labels": ["FastTrack"]}})

        assert decode_status(payload) is None


class TestConnectionTimeouts:
    def test_the_publisher_client_bounds_both_socket_operations(self):
        kwargs = connection.connection_pool.connection_kwargs

        assert kwargs["socket_connect_timeout"] == SOCKET_TIMEOUT
        assert kwargs["socket_timeout"] == SOCKET_TIMEOUT


class TestPublishSessionStatus:
    async def test_publishes_the_encoded_state_on_the_status_channel(self):
        state = SessionState(step="build", name="Test Session")

        with patch("demetra.services.persistence.status_bus.connection") as connection:
            await publish_session_status(task_id="TASK-1", user_id="user-1", state=state)

        expected = encode_status(task_id="TASK-1", user_id="user-1", state=state)
        connection.publish.assert_called_once_with(STATUS_BUS_CHANNEL, expected)

    async def test_a_broker_failure_does_not_fail_the_publisher(self):
        connection = MagicMock()
        connection.publish.side_effect = RedisError("broker down")

        with patch("demetra.services.persistence.status_bus.connection", connection):
            await publish_session_status(
                task_id="TASK-1", user_id="user-1", state=SessionState(step="build", name="Test Session")
            )

        connection.publish.assert_called_once()


class TestSubscribeSessionStatuses:
    @staticmethod
    def _message(task_id: str, state: SessionState, user_id: str | None = "user-1") -> dict:
        return {"type": "message", "data": encode_status(task_id=task_id, user_id=user_id, state=state)}

    async def test_yields_every_published_status(self):
        first = self._message("TASK-1", SessionState(step="plan", name="One"))
        second = self._message("TASK-2", SessionState(step="build", name="Two"))
        pubsub = FakePubSub([first, second])
        client = FakeAsyncClient(pubsub)

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = client
            stream = subscribe_session_statuses()
            try:
                assert await anext(stream) == ("TASK-1", "user-1", SessionState(step="plan", name="One"))
                assert await anext(stream) == ("TASK-2", "user-1", SessionState(step="build", name="Two"))
            finally:
                await stream.aclose()

        client_class.from_url.assert_called_once_with(
            url=REDIS_URL, decode_responses=True, socket_connect_timeout=SOCKET_TIMEOUT
        )
        assert pubsub.channel == STATUS_BUS_CHANNEL
        assert pubsub.closed is True
        assert client.closed is True

    async def test_skips_corrupt_payloads_instead_of_ending_the_subscription(self):
        pubsub = FakePubSub(
            [
                {"type": "message", "data": "{not json"},
                self._message("TASK-1", SessionState(step="review", name="One")),
            ]
        )
        client = FakeAsyncClient(pubsub)

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = client
            stream = subscribe_session_statuses()
            try:
                assert await anext(stream) == ("TASK-1", "user-1", SessionState(step="review", name="One"))
            finally:
                await stream.aclose()

    async def test_signals_readiness_only_after_redis_confirms_the_subscription(self):
        events: list[str] = []

        class RecordingPubSub(FakePubSub):
            async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float | None) -> dict | None:
                message = await super().get_message(
                    ignore_subscribe_messages=ignore_subscribe_messages, timeout=timeout
                )
                if message is not None and message["type"] == "subscribe":
                    events.append("confirmed")
                return message

        pubsub = RecordingPubSub([self._message("TASK-1", SessionState(step="plan", name="One"))])
        client = FakeAsyncClient(pubsub)

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = client
            stream = subscribe_session_statuses(on_ready=lambda: events.append("ready"))
            try:
                assert await anext(stream) == ("TASK-1", "user-1", SessionState(step="plan", name="One"))
            finally:
                await stream.aclose()

        assert events == ["confirmed", "ready"]

    async def test_a_broker_failure_propagates_to_the_subscriber(self):
        class FailingPubSub(FakePubSub):
            async def subscribe(self, channel: str) -> None:
                raise RedisError("broker down")

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = FakeAsyncClient(FailingPubSub([]))
            stream = subscribe_session_statuses()
            try:
                await anext(stream)
            except RedisError:
                pass
            else:
                raise AssertionError("a broker failure must reach the subscriber")


class TestEncodeDeployStatus:
    def test_encodes_the_rollout_counts(self):
        status = DeployStatus(updated=2, busy=1, total=3, target_revision="abc", state="completed")

        payload = json.loads(encode_deploy_status(status=status))

        assert payload == {
            "status": {"updated": 2, "busy": 1, "total": 3, "target_revision": "abc", "state": "completed"}
        }


class TestDecodeDeployStatus:
    def test_round_trips_a_status(self):
        status = DeployStatus(updated=1, busy=2, total=3, target_revision="abc", state="paused")

        assert decode_deploy_status(encode_deploy_status(status=status)) == status

    def test_decodes_a_bytes_payload(self):
        status = DeployStatus(updated=4, busy=0, total=4)

        assert decode_deploy_status(encode_deploy_status(status=status).encode()) == status

    def test_defaults_missing_and_unreadable_counts(self):
        payload = json.dumps({"status": {"updated": "x", "busy": -2, "target_revision": 5, "state": []}})

        assert decode_deploy_status(payload) == DeployStatus(updated=0, busy=0, total=0)

    def test_ignores_fields_a_newer_publisher_may_add(self):
        payload = json.dumps({"status": {"updated": 1, "busy": 0, "total": 1, "extra": True}})

        assert decode_deploy_status(payload) == DeployStatus(updated=1, busy=0, total=1)

    def test_discards_invalid_json(self):
        assert decode_deploy_status("{not json") is None

    def test_discards_a_payload_without_a_status_mapping(self):
        assert decode_deploy_status(json.dumps({"status": "idle"})) is None
        assert decode_deploy_status(json.dumps({"updated": 1})) is None
        assert decode_deploy_status(json.dumps(["idle"])) is None


class TestPublishDeployStatus:
    async def test_publishes_and_stores_the_encoded_status_in_one_transaction(self):
        status = DeployStatus(updated=1, busy=1, total=2, target_revision="abc")
        connection = MagicMock()
        pipe = connection.pipeline.return_value.__enter__.return_value

        with patch("demetra.services.persistence.status_bus.connection", connection):
            await publish_deploy_status(status=status)

        expected = encode_deploy_status(status=status)
        connection.pipeline.assert_called_once_with(transaction=True)
        pipe.set.assert_called_once_with(DEPLOY_STATUS_KEY, expected)
        pipe.publish.assert_called_once_with(STATUS_BUS_DEPLOY_CHANNEL, expected)
        pipe.execute.assert_called_once_with()

    async def test_a_broker_failure_does_not_fail_the_publisher(self):
        connection = MagicMock()
        connection.pipeline.return_value.__enter__.return_value.execute.side_effect = RedisError("broker down")

        with patch("demetra.services.persistence.status_bus.connection", connection):
            await publish_deploy_status(status=DeployStatus())

        connection.pipeline.return_value.__enter__.return_value.execute.assert_called_once()


class TestReadDeployStatus:
    async def test_returns_the_stored_status(self):
        status = DeployStatus(updated=3, busy=0, total=3, target_revision="abc")

        with patch("demetra.services.persistence.status_bus.connection") as connection:
            connection.get.return_value = encode_deploy_status(status=status)
            assert await read_deploy_status() == status

        connection.get.assert_called_once_with(DEPLOY_STATUS_KEY)

    async def test_returns_an_empty_status_when_the_key_is_absent(self):
        with patch("demetra.services.persistence.status_bus.connection") as connection:
            connection.get.return_value = None
            assert await read_deploy_status() == DeployStatus()

    async def test_returns_an_empty_status_when_the_broker_is_unreachable(self):
        connection = MagicMock()
        connection.get.side_effect = RedisError("broker down")

        with patch("demetra.services.persistence.status_bus.connection", connection):
            assert await read_deploy_status() == DeployStatus()


class TestSubscribeDeployStatus:
    @staticmethod
    def _message(status: DeployStatus) -> dict:
        return {"type": "message", "data": encode_deploy_status(status=status)}

    async def test_yields_every_published_status(self):
        first = self._message(DeployStatus(updated=1, busy=1, total=2))
        second = self._message(DeployStatus(updated=2, busy=0, total=2))
        pubsub = FakePubSub([first, second])
        client = FakeAsyncClient(pubsub)

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = client
            stream = subscribe_deploy_status()
            try:
                assert await anext(stream) == DeployStatus(updated=1, busy=1, total=2)
                assert await anext(stream) == DeployStatus(updated=2, busy=0, total=2)
            finally:
                await stream.aclose()

        assert pubsub.channel == STATUS_BUS_DEPLOY_CHANNEL
        assert pubsub.closed is True
        assert client.closed is True

    async def test_skips_corrupt_payloads_instead_of_ending_the_subscription(self):
        pubsub = FakePubSub(
            [
                {"type": "message", "data": "{not json"},
                self._message(DeployStatus(updated=1, busy=0, total=1)),
            ]
        )
        client = FakeAsyncClient(pubsub)

        with patch("demetra.services.persistence.status_bus.AsyncRedis") as client_class:
            client_class.from_url.return_value = client
            stream = subscribe_deploy_status()
            try:
                assert await anext(stream) == DeployStatus(updated=1, busy=0, total=1)
            finally:
                await stream.aclose()
