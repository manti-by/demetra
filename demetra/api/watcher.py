import asyncio
import logging
import os
import re
from dataclasses import asdict
from typing import Annotated

import aiofiles
from fastapi import APIRouter, Cookie, Query, WebSocket, WebSocketDisconnect
from redis.exceptions import RedisError

from demetra.library.models import DeployStatus, SessionState
from demetra.services.auth import get_current_user
from demetra.services.persistence.database import get_session_state
from demetra.services.persistence.status_bus import (
    read_deploy_status,
    subscribe_deploy_status,
    subscribe_session_statuses,
)
from demetra.settings import DEBUG, LOG_DIR


UUID_PATTERN = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|CH-\d+)$", re.IGNORECASE)

LOG_POLL_INTERVAL = 0.5

STATUS_FALLBACK_TICKS = 2

STATUS_RECONCILE_TICKS = 20

SUBSCRIPTION_READY_TIMEOUT = 5.0

DEPLOY_STREAM_TICK = 1.0

router = APIRouter(prefix="/ws/v1/watcher")


async def send_log(websocket: WebSocket, line: str) -> None:
    """Send a single log line over the websocket as a "log" envelope.

    Args:
        websocket: The connected websocket.
        line: The log line to send.
    """
    await websocket.send_json({"type": "log", "data": {"text": line}})


async def send_status(websocket: WebSocket, state: SessionState) -> None:
    """Send a session status update over the websocket as a "status" envelope.

    A state without labels leaves the field out of the envelope: a publisher
    from an older revision omits it, so forwarding an empty list instead would
    clear the flow labels the client already shows. The client keeps its current
    value whenever the field is absent.

    Args:
        websocket: The connected websocket.
        state: The session state to send.
    """
    data = asdict(state)
    if not state.labels:
        data.pop("labels")
    await websocket.send_json({"type": "status", "data": data})


async def send_deploy_status(websocket: WebSocket, status: DeployStatus) -> None:
    """Send a worker rollout status over the websocket as a "deploy" envelope.

    Args:
        websocket: The connected websocket.
        status: The deploy status to send.
    """
    await websocket.send_json({"type": "deploy", "data": asdict(status)})


async def send_deleted(websocket: WebSocket) -> None:
    """Notify the client that the session has been deleted.

    Args:
        websocket: The connected websocket.
    """
    await send_status(websocket=websocket, state=SessionState(step="deleted", name=""))


async def reject_connection(websocket: WebSocket, *, code: int, reason: str) -> None:
    """Accept the connection before closing so the application close code reaches the client.

    Closing before accepting only fails the HTTP handshake, and servers like uvicorn
    deliver an HTTP 403 instead of the requested close code (e.g. 4001, 4003, 4000, 4004).
    """
    try:
        await websocket.accept()
        await websocket.close(code=code, reason=reason)
    except RuntimeError:
        pass


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    """Return once the client closes the websocket connection.

    Args:
        websocket: The connected websocket.
    """
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


async def _forward_statuses(
    *, task_id: str, user_id: str, queue: asyncio.Queue[SessionState], ready: asyncio.Event
) -> None:
    """Queue the session statuses published for one task owned by the caller.

    The subscription runs beside the log tail loop so a status change reaches
    the client without the connection polling the database. ``ready`` is set
    once the subscription is live, which lets the caller take its snapshot
    without a publication falling into the gap. A broker failure ends the task,
    which the caller detects to fall back to polling.

    The owner is checked here as well as at connect time: a task can be watched
    before its session row exists, so the connection cannot always settle
    ownership when it opens, and a status belonging to another user — or to no
    user at all — must never reach this socket. An ownerless session is invisible
    to the user-scoped snapshot, so forwarding its status would show the task
    name and step the snapshot withholds.

    Args:
        task_id: The task whose statuses are forwarded.
        user_id: The authenticated user the socket was opened for.
        queue: The queue the streaming loop drains.
        ready: Event set once the subscription can receive publications.
    """
    try:
        async for published_task_id, owner_id, state in subscribe_session_statuses(on_ready=ready.set):
            if published_task_id != task_id:
                continue
            if owner_id != user_id:
                continue
            await queue.put(state)
    except (RedisError, OSError):
        logging.warning("Session status subscription failed, falling back to polling")


async def _wait_for_subscription(*, ready: asyncio.Event, status_task: asyncio.Task[None]) -> None:
    """Return once the status subscription is live or the subscription task ended.

    Waiting is bounded so a broker that accepts the connection but never answers
    cannot delay the first snapshot indefinitely. A subscription that neither
    became ready nor died is treated as unavailable by the tail loop, which
    polls the session state instead of waiting on a silent broker.

    Args:
        ready: Event set by the subscription once it can receive publications.
        status_task: The task running the subscription.
    """
    waiter = asyncio.create_task(ready.wait())
    await asyncio.wait({waiter, status_task}, timeout=SUBSCRIPTION_READY_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


async def _send_published_statuses(
    *, websocket: WebSocket, queue: asyncio.Queue[SessionState], last_seen: SessionState | None
) -> tuple[SessionState | None, bool]:
    """Send the statuses published since the previous tick.

    A status whose revision is lower than the last one handled was read before a
    fresher broadcast and published after it, so it is dropped instead of moving
    the client backwards. A status with the same content as the last one still
    advances the high-water mark.

    Args:
        websocket: The connected websocket.
        queue: The queue filled by the subscription.
        last_seen: The last status sent on this connection.

    Returns:
        tuple[SessionState | None, bool]: The last status sent and whether the
            session was deleted, which ends the stream.
    """
    while not queue.empty():
        state = queue.get_nowait()
        if state.step == "deleted":
            await send_deleted(websocket=websocket)
            return last_seen, True
        if last_seen is not None and state.revision < last_seen.revision:
            continue
        if state != last_seen:
            await send_status(websocket=websocket, state=state)
        last_seen = state
    return last_seen, False


@router.websocket("/logs")
async def watcher_logs(
    websocket: WebSocket,
    auth_token: str | None = Cookie(default=None),
    task_id: Annotated[str | None, Query()] = None,
    token: Annotated[str | None, Query()] = None,
) -> None:
    """Stream log files and session status via WebSocket in real-time.

    Authenticates the user and validates the task_id as a UUID or a chat
    ``CH-<id>``. Logs are
    streamed from the task-keyed session log file, so a task can be watched
    before its session row exists. A session that already exists must belong
    to the authenticated user. Sends JSON envelopes with type "log"
    (data.text) for log lines and "status" (data.step, data.name) for session
    step changes. Includes path traversal protection.

    A fresh connection subscribes first and then reads the current status as a
    snapshot, so a transition published while the connection was being set up is
    never missed, and the changes that follow arrive from the shared status
    broadcaster instead of being polled. The status is still re-read at a slow
    cadence to reconcile a publication lost on the producer side, and at the
    fallback cadence while the broker is unreachable, so the stream degrades to
    polling rather than going stale.
    """
    if DEBUG and not auth_token:
        auth_token = token

    if not auth_token:
        await reject_connection(websocket=websocket, code=4001, reason="Not authenticated")
        return

    user = await get_current_user(token=auth_token)
    if not user:
        await reject_connection(websocket=websocket, code=4003, reason="Forbidden")
        return

    if not task_id or not UUID_PATTERN.fullmatch(task_id):
        await reject_connection(websocket=websocket, code=4000, reason="Invalid or missing task_id")
        return

    status_info = await get_session_state(task_id=task_id, user_id=user.id)
    if status_info is None and await get_session_state(task_id=task_id):
        # The task has a session row, but it belongs to another user.
        await reject_connection(websocket=websocket, code=4004, reason="Session not found")
        return

    log_path = LOG_DIR / f"sessions/{task_id}.log"
    if LOG_DIR.name == "sessions":
        log_path = LOG_DIR / f"{task_id}.log"

    try:
        resolved_path = log_path.resolve()
        log_dir_resolved = LOG_DIR.resolve()
    except OSError:
        await reject_connection(websocket=websocket, code=4000, reason="Invalid log path")
        return

    if not resolved_path.is_relative_to(log_dir_resolved):
        await reject_connection(websocket=websocket, code=4000, reason="Invalid log path")
        return

    resolved_path.parent.mkdir(parents=True, exist_ok=True)

    await websocket.accept()

    last_seen: SessionState | None = None

    disconnect_task = asyncio.create_task(_wait_for_disconnect(websocket=websocket))
    status_queue: asyncio.Queue[SessionState] = asyncio.Queue()
    ready = asyncio.Event()
    status_task = asyncio.create_task(
        _forward_statuses(task_id=task_id, user_id=user.id, queue=status_queue, ready=ready)
    )

    try:
        # Subscribe before taking the snapshot: anything published from here on
        # is queued, and the read below covers everything published before, so
        # no transition can fall into the gap between the two.
        await _wait_for_subscription(ready=ready, status_task=status_task)
        snapshot = await get_session_state(task_id=task_id, user_id=user.id)
        if snapshot is None and status_info is not None:
            # The session was deleted after the ownership check. Its deletion
            # publication can precede the broker registering this subscription,
            # so the stream ends here rather than tailing a deleted session.
            await send_deleted(websocket=websocket)
            return
        if snapshot is not None:
            last_seen = snapshot
            await send_status(websocket=websocket, state=snapshot)

        try:
            async with aiofiles.open(resolved_path) as f:
                content = await f.read()
                lines = content.splitlines()
                last_1000_lines = lines[-1000:] if len(lines) > 1000 else lines
                for line in last_1000_lines:
                    await send_log(websocket=websocket, line=line)
        except FileNotFoundError:
            pass

        async with aiofiles.open(resolved_path, mode="a+") as f:
            await f.seek(0, os.SEEK_END)
            current_position = await f.tell()

            status_ticks = 0
            while not disconnect_task.done():
                await asyncio.sleep(LOG_POLL_INTERVAL)

                async with aiofiles.open(resolved_path, mode="a+") as file:
                    await file.seek(0, os.SEEK_END)
                    file_size = await file.tell()

                    if current_position > file_size:
                        current_position = file_size

                    await file.seek(current_position)
                    new_content = await file.read()
                    current_position = await file.tell()

                if new_content:
                    lines = new_content.strip().split("\n")
                    for line in lines:
                        if line:
                            await send_log(websocket=websocket, line=line)

                last_seen, deleted = await _send_published_statuses(
                    websocket=websocket, queue=status_queue, last_seen=last_seen
                )
                if deleted:
                    break

                # A publication can be lost when its database read or its
                # publish leg fails, and a subscription that died or never became
                # ready leaves the stream without a source at all. The session is
                # therefore re-read at the fallback cadence while the subscription
                # is unavailable, and rarely enough otherwise to reconcile a lost
                # publication without polling per connection.
                status_ticks += 1
                subscription_unavailable = status_task.done() or not ready.is_set()
                ticks = STATUS_FALLBACK_TICKS if subscription_unavailable else STATUS_RECONCILE_TICKS
                if status_ticks >= ticks:
                    status_ticks = 0
                    status_info = await get_session_state(task_id=task_id, user_id=user.id)
                    if status_info is None:
                        if last_seen is not None:
                            await send_deleted(websocket=websocket)
                            break
                    else:
                        if status_info != last_seen:
                            await send_status(websocket=websocket, state=status_info)
                        last_seen = status_info

    except WebSocketDisconnect:
        pass

    except OSError as e:
        logging.exception("Error streaming logs: %s", e)
        await websocket.close(code=4002, reason="Stream error")
        return

    finally:
        disconnect_task.cancel()
        status_task.cancel()
        await asyncio.gather(disconnect_task, status_task, return_exceptions=True)


async def _forward_deploy_statuses(*, queue: asyncio.Queue[DeployStatus], ready: asyncio.Event) -> None:
    """Queue the deploy statuses published while the socket is open.

    A broker failure ends this task, which the streaming loop detects to close
    the socket with a stream error instead of leaving it silent. ``ready`` is
    set once the subscription is live, so the caller can take its snapshot
    without a publication falling into the handshake gap.

    Args:
        queue: The queue the streaming loop drains.
        ready: Event set once the subscription can receive publications.
    """
    async for status in subscribe_deploy_status(on_ready=ready.set):
        await queue.put(status)


@router.websocket("/deploy")
async def watcher_deploy(
    websocket: WebSocket,
    auth_token: str | None = Cookie(default=None),
    token: Annotated[str | None, Query()] = None,
) -> None:
    """Stream the worker rollout status over WebSocket in real-time.

    Sends the last published status as a snapshot, then forwards every change
    the deployer broadcasts. The status carries no user data, so the socket
    needs no task id and no ownership check, but it still authenticates like
    the log stream so the surface stays consistent. Sends JSON envelopes with
    type "deploy" (data.updated, data.busy, data.total, data.target_revision,
    data.state). A broker failure closes the socket with the 4002 stream error
    instead of leaving a silent connection.

    The subscription is confirmed before the snapshot is read, so a status
    published while the connection is being set up is not dropped: it is
    already in the snapshot key and is queued for the streaming loop too.
    """
    if DEBUG and not auth_token:
        auth_token = token

    if not auth_token:
        await reject_connection(websocket=websocket, code=4001, reason="Not authenticated")
        return

    user = await get_current_user(token=auth_token)
    if not user:
        await reject_connection(websocket=websocket, code=4003, reason="Forbidden")
        return

    await websocket.accept()

    disconnect_task = asyncio.create_task(_wait_for_disconnect(websocket=websocket))
    status_queue: asyncio.Queue[DeployStatus] = asyncio.Queue()
    ready = asyncio.Event()
    status_task = asyncio.create_task(_forward_deploy_statuses(queue=status_queue, ready=ready))

    try:
        await _wait_for_subscription(ready=ready, status_task=status_task)
        if not ready.is_set():
            # A subscription that never became live has no source to stream
            # from; closing lets the badge reconnect and fall back to polling.
            await websocket.close(code=4002, reason="Stream error")
            return
        await send_deploy_status(websocket=websocket, status=await read_deploy_status())

        while not disconnect_task.done():
            if status_task.done() and status_queue.empty():
                await websocket.close(code=4002, reason="Stream error")
                return
            try:
                status = await asyncio.wait_for(status_queue.get(), timeout=DEPLOY_STREAM_TICK)
            except TimeoutError:
                continue
            await send_deploy_status(websocket=websocket, status=status)

    except WebSocketDisconnect:
        pass

    finally:
        disconnect_task.cancel()
        status_task.cancel()
        await asyncio.gather(disconnect_task, status_task, return_exceptions=True)
