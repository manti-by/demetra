"""Linear status listener — mark a session merged once its ticket reaches Done."""

import logging
from collections.abc import Sequence

from demetra.library.models import LinearTask
from demetra.services.linear import get_issues_by_state
from demetra.services.persistence.database import get_session_steps, update_session_step_with_history


logger = logging.getLogger(__name__)

MERGED_STEP = "merged"

MERGED_FROM_STEPS = frozenset({"wiki", "push", "completed"})


async def get_done_issues() -> list[LinearTask]:
    """Fetch the Linear issues currently in the Done state.

    Every page of the Done column is read: tickets accumulate there, so a
    ticket that entered Done behind more than 100 newer closures would never be
    reconciled by a first-page-only poll.

    Returns:
        list[LinearTask]: The Done issues that belong to a linked project.
    """
    return await get_issues_by_state(state_name="done", paginate=True)


def is_mergeable_step(step: str | None) -> bool:
    """Return whether a session in this step may be marked merged.

    Only a session that reached the end of its workflow can be merged, so a
    ticket a human closed afterwards records the merge. A session parked in
    ``failed`` or ``awaiting_input`` keeps that marker: Done is not proof its
    pull request landed, and rewriting the step would erase why the run
    stopped.

    Args:
        step: The session's current workflow step, or None when it has none.

    Returns:
        bool: True when the step is one a successful run finishes with.
    """
    return step in MERGED_FROM_STEPS


async def mark_sessions_merged(tasks: Sequence[LinearTask]) -> None:
    """Move the session of every Done ticket that finished its workflow to merged.

    A ticket that reaches Done was closed after its pull request landed, so a
    session that completed its workflow moves to ``merged``. A task without a
    session, a session already at ``merged`` and a session left in a failure
    step are skipped, so the poll is idempotent and never rewrites a terminal
    failure into a success. The step and its history row are written together,
    so the merge event cannot go missing for a session no later poll revisits.

    Args:
        tasks: The Done tasks to process.
    """
    steps = await get_session_steps(task_ids=[task.id for task in tasks])
    for task in tasks:
        step = steps.get(task.id)
        if not is_mergeable_step(step):
            continue
        await update_session_step_with_history(task_id=task.id, step=MERGED_STEP)
        logger.info(f"Marked session {task.id} as merged from step {step}")


async def poll_done_issues() -> None:
    """Poll Linear for Done tickets and mark their sessions merged."""
    logger.debug("Polling Linear API for Done issues")
    tasks = await get_done_issues()
    if not tasks:
        logger.info("No Done issues found")
        return
    await mark_sessions_merged(tasks=tasks)
