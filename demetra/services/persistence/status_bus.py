import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from dataclasses import asdict
from typing import Any

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import RedisError

from demetra.library.models import SessionState, empty_feedback_loops
from demetra.library.types import FeedbackLoops
from demetra.settings import REDIS_URL, STATUS_BUS_CHANNEL


logger = logging.getLogger(__name__)

SOCKET_TIMEOUT = 5.0

connection = Redis.from_url(
    url=REDIS_URL,
    socket_connect_timeout=SOCKET_TIMEOUT,
    socket_timeout=SOCKET_TIMEOUT,
)


def deleted_session_state() -> SessionState:
    """Return the status broadcast for a session that has been deleted.

    Returns:
        SessionState: The sentinel state the frontend renders as a closed session.
    """
    return SessionState(step="deleted", name="")


def encode_status(*, task_id: str, user_id: str | None, state: SessionState) -> str:
    """Serialize a session status into its transport payload.

    The payload carries the task id and its owner next to the state so one
    channel can serve every session; subscribers filter on the task they are
    watching and on its owner, then forward the state unchanged. The owner
    travels with the status because a session can be watched before its row
    exists, when the connection has no way to settle ownership on its own.

    Args:
        task_id: The task identifier the status belongs to.
        user_id: The id of the user owning the session, or None when it has none.
        state: The session state to broadcast.

    Returns:
        str: The JSON payload published on the channel.
    """
    return json.dumps({"task_id": task_id, "user_id": user_id, "state": asdict(state)})


def _decode_feedback_loops(raw: Any) -> FeedbackLoops:
    """Coerce a published feedback-loop mapping, defaulting the counters to zero.

    Args:
        raw: The value the payload carried under ``feedback_loops``.

    Returns:
        FeedbackLoops: The counts, or the zeroed pair when the value is unusable.
    """
    if not isinstance(raw, dict):
        return empty_feedback_loops()
    try:
        return FeedbackLoops(review=int(raw.get("review") or 0), test=int(raw.get("test") or 0))
    except (OverflowError, TypeError, ValueError):
        return empty_feedback_loops()


def _decode_revision(raw: Any) -> int:
    """Coerce a published revision, defaulting to zero when it is unusable.

    Args:
        raw: The value the payload carried under ``revision``.

    Returns:
        int: The revision, or zero when the value cannot be read.
    """
    try:
        return int(raw or 0)
    except (OverflowError, TypeError, ValueError):
        return 0


def _decode_state(raw: Any) -> SessionState | None:
    """Build a session state from the published mapping.

    Only the fields the envelope defines are read, so a publisher from another
    version cannot make the subscriber fail on an unexpected key, and a payload
    whose ``step`` is missing is rejected instead of raising.

    Args:
        raw: The value the payload carried under ``state``.

    Returns:
        SessionState | None: The decoded state, or None when it is unreadable.
    """
    if not isinstance(raw, dict):
        return None
    try:
        return SessionState(
            step=str(raw["step"]),
            name=str(raw.get("name") or ""),
            is_research=bool(raw.get("is_research", False)),
            is_chat=bool(raw.get("is_chat", False)),
            feedback_loops=_decode_feedback_loops(raw.get("feedback_loops")),
            revision=_decode_revision(raw.get("revision")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def decode_status(payload: str | bytes) -> tuple[str, str | None, SessionState] | None:
    """Decode a transport payload into its task id, owner and session state.

    Args:
        payload: The raw payload read from the channel.

    Returns:
        tuple[str, str | None, SessionState] | None: The task id, its owner and
            the decoded state, or None when the payload is corrupt or has the
            wrong shape.
    """
    if isinstance(payload, bytes):
        try:
            payload = payload.decode()
        except UnicodeDecodeError:
            logger.warning("Discarding a session status payload that is not valid UTF-8")
            return None
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError:
        logger.warning("Discarding a session status payload that is not valid JSON")
        return None
    if not isinstance(decoded, dict):
        return None
    task_id = decoded.get("task_id")
    user_id = decoded.get("user_id")
    if not isinstance(task_id, str):
        return None
    if user_id is not None and not isinstance(user_id, str):
        return None
    state = _decode_state(decoded.get("state"))
    if state is None:
        logger.warning("Discarding a session status payload with an unreadable state")
        return None
    return task_id, user_id, state


def _publish_status(payload: str) -> None:
    """Publish one payload, containing broker failures.

    A status broadcast is best-effort: a broker outage must never fail the
    workflow step that produced the status, so the error is logged and the
    workflow continues.

    Args:
        payload: The encoded status to publish.
    """
    try:
        connection.publish(STATUS_BUS_CHANNEL, payload)
    except (RedisError, OSError) as e:
        logger.warning(f"Failed to publish session status: {e}")


async def publish_session_status(*, task_id: str, user_id: str | None, state: SessionState) -> None:
    """Broadcast the status of a session to its subscribers.

    The publish runs in a worker thread because the broker client is
    synchronous, and it never raises: a workflow step write must succeed even
    when Redis is unreachable. The client's socket timeouts are bounded, so a
    broker that accepts the connection and then stalls fails into the logged
    path instead of blocking the caller indefinitely.

    Args:
        task_id: The task identifier the status belongs to.
        user_id: The id of the user owning the session, or None when it has none.
        state: The session state to broadcast.
    """
    payload = encode_status(task_id=task_id, user_id=user_id, state=state)
    await asyncio.to_thread(_publish_status, payload)


async def subscribe_session_statuses(
    *, on_ready: Callable[[], None] | None = None
) -> AsyncGenerator[tuple[str, str | None, SessionState]]:
    """Yield every session status published after the subscription starts.

    Corrupt payloads are discarded instead of ending the subscription. A broker
    failure propagates to the caller, which is expected to fall back to reading
    the session state directly.

    Args:
        on_ready: Optional callback invoked once Redis confirms the subscription,
            so a caller can take its snapshot knowing that nothing published
            from that point on can be missed.

    Yields:
        tuple[str, str | None, SessionState]: One status, with its task id and owner.
    """
    client = AsyncRedis.from_url(url=REDIS_URL, decode_responses=True, socket_connect_timeout=SOCKET_TIMEOUT)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(STATUS_BUS_CHANNEL)
        while True:
            reply = await pubsub.get_message(ignore_subscribe_messages=False, timeout=None)
            if reply is not None and reply["type"] == "subscribe":
                break
        if on_ready is not None:
            on_ready()
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=None)
            if message is None:
                continue
            decoded = decode_status(payload=message["data"])
            if decoded is not None:
                yield decoded
    finally:
        with suppress(RedisError, OSError, RuntimeError):
            await pubsub.aclose()
        with suppress(RedisError, OSError, RuntimeError):
            await client.aclose()
