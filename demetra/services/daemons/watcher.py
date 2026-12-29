import asyncio
import logging.config
import os
import sys
from collections.abc import Sequence

from rq.job import Job
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import EnvironmentConfigError, LinearError, StreamLineLimitError
from demetra.library.models import SessionEnvironment, Task
from demetra.services.chat import is_chat_task, record_chat_message, record_chat_status
from demetra.services.linear import (
    get_todo_issues,
    get_user_environments_decrypted,
    post_comment,
    record_linear_comment,
    resolve_state_id,
    update_ticket_status,
)
from demetra.services.persistence.database import (
    clear_session_build_plan,
    get_exhausted_session_task_ids,
    get_pending_session_task_ids,
    get_project_environments,
    get_session,
    get_session_steps,
    get_sessions_awaiting_resume,
    increment_run_attempts,
    mark_attempts_exhausted,
    reset_run_attempts,
    update_session_step,
    upsert_pending_session,
)
from demetra.services.persistence.queue import enqueue_workflow
from demetra.services.runtime.subprocess import terminate_process_tree
from demetra.services.runtime.utils import log_stream
from demetra.settings import BASE_PATH, DEFAULT_USER_ID, LOG_DIR, LOGGING, MAX_ATTEMPTS, SUBPROCESS_TIMEOUT


logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)

TIMEOUT = SUBPROCESS_TIMEOUT
TIMED_OUT_STEP = "timed_out"
TIMED_OUT_MESSAGE = f"Workflow timed out after {TIMEOUT}s and was stopped"


async def resolve_linear_state(name: str, user_id: str | None, project_id: str | None = None) -> str | None:
    """Resolve a Linear state id for a user, or None when it is unconfigured.

    Args:
        name: The Linear state name, e.g. ``"awaiting_input"``.
        user_id: The user id whose shared environment is consulted.
        project_id: Optional project id whose environment is consulted first.

    Returns:
        str | None: The resolved state id, or None when no layer provides it.
    """
    environment = await _session_environment(user_id=user_id, project_id=project_id)
    try:
        return environment.linear_state(name)
    except EnvironmentConfigError:
        return None


async def _session_environment(user_id: str | None, project_id: str | None = None) -> SessionEnvironment:
    """Build the environment resolver for a task's owner and project.

    Args:
        user_id: The user id whose shared environment is consulted.
        project_id: Optional project id whose environment is consulted first.

    Returns:
        SessionEnvironment: The resolver over the project and user-shared env.
    """
    user_environment = await get_user_environments_decrypted(user_id=user_id) if user_id else {}
    project_environment = await get_project_environments(project_id=project_id) if project_id else {}
    return SessionEnvironment(project_environment=project_environment, user_environment=user_environment)


async def resolve_awaiting_input_state(
    user_id: str | None, project_id: str | None = None
) -> tuple[str | None, str | None]:
    """Resolve the Awaiting Input column id for a task's environment.

    Prefers the team column named *Awaiting Input* over the configured
    ``LINEAR_STATE_AWAITING_INPUT_ID``, so a mis-pointed id cannot park a ticket
    in a different column.

    Args:
        user_id: The user id whose shared environment is consulted.
        project_id: Optional project id whose environment is consulted first.

    Returns:
        tuple[str | None, str | None]: The state id (None when no layer
            configures it) and an optional mismatch warning.
    """
    environment = await _session_environment(user_id=user_id, project_id=project_id)
    try:
        configured_id = environment.linear_state("awaiting_input")
    except EnvironmentConfigError:
        return None, None
    try:
        team_id = environment.linear_value("team_id")
    except EnvironmentConfigError:
        team_id = None
    return await resolve_state_id(name="awaiting_input", configured_id=configured_id, team_id=team_id)


async def handle_exhausted_attempts(
    task_id: str, user_id: str | None, project_id: str | None, max_run_attempts: int
) -> None:
    """Notify that a task exhausted its run-attempt budget.

    Chat-mode tasks record the message and the ``awaiting_input`` step on their
    own thread; Linear tasks post a comment and move the ticket.

    Args:
        task_id: The task identifier.
        user_id: The user id whose environment resolves the Linear state.
        project_id: The project id whose environment is consulted first.
        max_run_attempts: The configured run-attempt budget.
    """
    logger.warning(f"Max run attempts ({max_run_attempts}) reached for task {task_id}, moving to Awaiting Input")
    if await is_chat_task(task_id=task_id):
        await record_chat_message(task_id=task_id, body="Max run attempts reached", kind="failure")
        await record_chat_status(task_id=task_id, state="awaiting_input")
        return

    comment_id = await post_comment(task_id=task_id, body="Max run attempts reached")
    if comment_id:
        await record_linear_comment(
            task_id=task_id, body="Max run attempts reached", kind="failure", external_id=comment_id
        )
    state_id, warning = await resolve_awaiting_input_state(user_id=user_id, project_id=project_id)
    if warning:
        logger.warning(warning)
    if state_id is None:
        logger.error("Linear state 'awaiting_input' is not configured")
        return
    if not await update_ticket_status(task_id=task_id, state_id=state_id):
        logger.warning(f"Failed to move task {task_id} to 'awaiting_input'")
        return
    await update_session_step(task_id=task_id, step="awaiting_input")
    # Durable marker, set only after the ticket move succeeded: a later move
    # back to TODO is a fresh lifecycle (new attempt budget) only when this
    # transition was recorded, never inferred from the step alone.
    await mark_attempts_exhausted(task_id=task_id)


async def handle_timed_out_workflow(task_id: str, user_id: str | None, project_id: str | None) -> None:
    """Park a task whose workflow run outlived the workflow budget.

    The ``timed_out`` step is written before any notification, so the root
    cause is recorded even when Linear is unreachable or the job budget runs
    out first. Chat-mode tasks record the message on their own thread; Linear
    tasks post a comment and move the ticket to Awaiting Input.

    Args:
        task_id: The task identifier.
        user_id: The user id whose environment resolves the Linear state.
        project_id: The project id whose environment is consulted first.
    """
    logger.warning(f"Workflow timed out after {TIMEOUT}s for task {task_id}, parking in Awaiting Input")
    if await is_chat_task(task_id=task_id):
        await record_chat_status(task_id=task_id, state=TIMED_OUT_STEP)
        try:
            await record_chat_message(task_id=task_id, body=TIMED_OUT_MESSAGE, kind="failure")
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Failed to record the timeout message for chat task {task_id}: {e}")
        return

    await update_session_step(task_id=task_id, step=TIMED_OUT_STEP)
    try:
        comment_id = await post_comment(task_id=task_id, body=TIMED_OUT_MESSAGE)
        if comment_id:
            await record_linear_comment(task_id=task_id, body=TIMED_OUT_MESSAGE, kind="failure", external_id=comment_id)
        state_id, warning = await resolve_awaiting_input_state(user_id=user_id, project_id=project_id)
        if warning:
            logger.warning(warning)
        if state_id is None:
            logger.error("Linear state 'awaiting_input' is not configured")
            return
        if not await update_ticket_status(task_id=task_id, state_id=state_id):
            logger.warning(f"Failed to move task {task_id} to 'awaiting_input'")
    except (LinearError, OSError, SQLAlchemyError) as e:
        logger.error(f"Failed to notify Linear about the timeout of task {task_id}: {e}")


async def revalidate_awaiting_input_sessions(task_ids: Sequence[str]) -> None:
    """Set the step a re-picked Awaiting Input session resumes from.

    A ticket parked in Awaiting Input carries the questions the plan agent
    asked, or the run that timed out. Once the ticket is back in TODO the
    session must report the step the run will actually start from instead of
    the parked one, and the stale plan must not be reused: a session whose plan
    was never approved (it was not posted to the ticket) has its build plan
    discarded and resumes at ``plan``, so the plan agent revalidates the ticket
    against the answers; a session whose plan was approved resumes at
    ``build``. A session in a step parked by a timeout is handled the same way.
    A session in any other step is left untouched.

    Args:
        task_ids: The task ids picked from TODO.
    """
    parked_steps = {"awaiting_input", TIMED_OUT_STEP}
    states = await get_sessions_awaiting_resume(task_ids=list(task_ids))
    for task_id in task_ids:
        state = states.get(task_id)
        if state is None or state.step not in parked_steps:
            continue
        if state.posted_to_linear and state.has_build_plan:
            await update_session_step(task_id=task_id, step="build")
            logger.info(f"Resuming awaiting-input session {task_id} at build, plan already approved")
            continue
        await clear_session_build_plan(task_id=task_id)
        await update_session_step(task_id=task_id, step="plan")
        logger.info(f"Resuming awaiting-input session {task_id} at plan, revalidating the build plan")


async def forward_streams(*, stdout: asyncio.StreamReader | None, stderr: asyncio.StreamReader | None) -> None:
    """Forward a workflow's stdout and stderr to the log until both reach EOF.

    A pipe the process does not expose is skipped, and the other one is still
    drained. When one reader raises, the other is cancelled and awaited before
    the error propagates, so no reader outlives the run and no reader exception
    is left unretrieved.

    Args:
        stdout: The workflow's stdout stream, logged at INFO.
        stderr: The workflow's stderr stream, logged at ERROR.
    """
    readers = [
        asyncio.create_task(log_stream(stream=stream, logger_callable=logger_callable))
        for stream, logger_callable in ((stdout, logger.info), (stderr, logger.error))
        if stream is not None
    ]
    try:
        await asyncio.gather(*readers)
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)


async def run_workflow(project_name: str, task_id: str) -> bool:
    """Run the main workflow for a task as a subprocess.

    Enforces the run-attempt limit, spawns ``main.py`` with the project name
    and task id, streams its logs, and increments the run-attempt counter on
    failure. Tasks that exceed the limit are moved to Awaiting Input. The
    budget is ``SUBPROCESS_TIMEOUT`` and covers the log streaming as well as the
    exit, so a workflow that hangs with its pipes open is stopped instead of
    blocking the job. A run that hits the budget has its process tree stopped
    and is parked as ``timed_out`` in Awaiting Input instead of being counted as
    a failed attempt, so RQ does not re-run it.

    Args:
        project_name: The name of the project the task belongs to.
        task_id: The Linear task identifier.

    Returns:
        bool: True when the workflow completed successfully.
    """
    if not task_id:
        logger.error(f"Task ID is empty: {task_id}")
        return False

    max_run_attempts = MAX_ATTEMPTS["run"]
    session = await get_session(task_id)
    user_id = session.user_id if session else DEFAULT_USER_ID
    project_id = session.project_id if session else None
    if session and session.run_attempts > max_run_attempts:
        await handle_exhausted_attempts(
            task_id=task_id,
            user_id=user_id,
            project_id=project_id,
            max_run_attempts=max_run_attempts,
        )
        return False

    process = None
    try:
        env = os.environ.copy()
        log_path = LOG_DIR / f"sessions/{task_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env["LOG_PATH"] = str(log_path)

        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(BASE_PATH / "main.py"),
            "--project-name",
            project_name,
            "--task-id",
            task_id,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(BASE_PATH),
            **({"start_new_session": True} if hasattr(os, "setsid") else {}),
        )

        async with asyncio.timeout(TIMEOUT):
            await forward_streams(stdout=process.stdout, stderr=process.stderr)
            returncode = await process.wait()
        if returncode == 0:
            logger.info(f"Workflow completed successfully for task: {task_id}")
            return True

        logger.error(f"Workflow failed for task {task_id} with exit code {returncode}")

    except TimeoutError:
        logger.error(f"Workflow timed out for task {task_id} after {TIMEOUT}s")
        if process:
            await terminate_process_tree(process=process)
        await handle_timed_out_workflow(task_id=task_id, user_id=user_id, project_id=project_id)
        return False

    except StreamLineLimitError as e:
        logger.error(f"Workflow for task {task_id} was stopped: {e}")
        if process:
            await terminate_process_tree(process=process)

    except (RuntimeError, OSError) as e:
        logger.error(f"Process creation/execution error for task {task_id}: {e}")

    attempts = await increment_run_attempts(task_id)
    if attempts > max_run_attempts:
        await handle_exhausted_attempts(
            task_id=task_id,
            user_id=user_id,
            project_id=project_id,
            max_run_attempts=max_run_attempts,
        )
        return False

    return False


async def delay_run_workflow(project_name: str, task_id: str) -> Job:
    """Enqueue a workflow run for a task on the RQ queue.

    Args:
        project_name: The name of the project the task belongs to.
        task_id: The Linear task identifier.

    Returns:
        Job: The enqueued RQ job.
    """
    return enqueue_workflow(project_name=project_name, task_id=task_id)


async def process_tasks(tasks: Sequence[Task]) -> None:
    """Process a batch of TODO tasks, upserting sessions and queueing workflows.

    Tasks already pending keep their session; new tasks get a pending session
    row, are moved to ``in_progress`` in Linear and then have their workflow
    enqueued. The watcher attempts to move every accepted TODO task to
    ``in_progress``, including on re-pickup: a task can return to TODO while
    still pending after a failed run and the status update can fail transiently,
    and re-applying the same state each poll is idempotent in Linear. A task
    that exhausted its budget and whose move to ``awaiting_input`` was recorded
    (``attempts_exhausted``) gets a fresh attempt budget when it returns to TODO,
    keeping its ``awaiting_input`` step so the run resumes at plan or build
    instead of starting over.

    Args:
        tasks: The TODO tasks to process.
    """
    pending_ids = await get_pending_session_task_ids()
    exhausted_ids = await get_exhausted_session_task_ids(task_ids=[task.id for task in tasks])
    exhausted_steps = await get_session_steps(task_ids=list(exhausted_ids)) if exhausted_ids else {}
    logger.info(f"Processing {len(tasks)} TODO tasks ({len(pending_ids)} pending)")

    for task in tasks:
        if not task.project_name:
            logger.warning(f"Received task without project name: {task.full_title}")
            continue

        user_id = task.user_id or DEFAULT_USER_ID
        if task.id not in pending_ids:
            if not task.project_id or not user_id:
                logger.warning(f"Skipping task {task.id}: missing project_id={task.project_id}, user_id={user_id}")
                continue
            await upsert_pending_session(
                task_id=task.id,
                session_id=None,
                project_id=task.project_id,
                user_id=user_id,
                name=task.full_title,
                linear_link=task.url,
            )

        if task.id in exhausted_ids:
            # The exhaustion transition was recorded and the task is back in
            # TODO, so grant a fresh budget for this run instead of bouncing it
            # again. Resetting also clears the marker. A session parked in
            # ``awaiting_input`` keeps that step so the revalidation below can
            # still resume it at plan or build; only a session in another step
            # falls back to the bare initial state.
            await reset_run_attempts(task_id=task.id)
            if exhausted_steps.get(task.id) != "awaiting_input":
                await update_session_step(task_id=task.id, step="initial")

        # A ticket that returns from Awaiting Input resumes at plan or build,
        # decided after the reset so the visible step is the one the run starts
        # from.
        await revalidate_awaiting_input_sessions(task_ids=[task.id])

        # Always move an accepted TODO task to ``in_progress``, even on re-pickup:
        # a task can return to TODO while still pending (session_id="") after a
        # failed run, and update_ticket_status can fail transiently. Re-applying
        # the same state each poll is idempotent in Linear.
        state_id = await resolve_linear_state("in_progress", user_id=user_id, project_id=task.project_id)
        if state_id is None:
            logger.error(f"Linear state 'in_progress' is not configured for task {task.id}")
        elif not await update_ticket_status(task_id=task.id, state_id=state_id):
            logger.warning(f"Failed to move task {task.id} to 'in_progress'")

        logger.info(f"Starting workflow for {task.project_name} (task: {task.id})")
        await delay_run_workflow(project_name=task.project_name, task_id=task.id)


async def poll_todo_issues() -> None:
    """Poll Linear for TODO issues and enqueue a workflow run for each."""
    logger.debug("Polling Linear API for TODO issues")
    tasks = await get_todo_issues()
    if tasks:
        await process_tasks(tasks=tasks)
    else:
        logger.info("No TODO issues found")
