"""Linear status listener — mark a session merged once its ticket reaches Done."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from demetra.library.models import DonePollCursor
from demetra.services.linear import get_issue_ids_by_state
from demetra.services.persistence.database import get_session_steps, update_session_step_with_history


logger = logging.getLogger(__name__)

MERGED_STEP = "merged"

MERGED_FROM_STEPS = frozenset({"completed"})

DONE_POLL_OVERLAP = timedelta(minutes=5)

done_cursor = DonePollCursor()


async def get_done_issue_ids(*, updated_since: datetime | None) -> list[str]:
    """Fetch the ids of the Linear issues in the Done state.

    Only the ids are read, and only of issues updated since the last poll once
    one succeeded, so the poll cost follows the rate of new closures instead of
    the size of the Done column.

    Args:
        updated_since: Only return issues updated at or after this time, or
            None to read the whole Done column.

    Returns:
        list[str]: The Linear ids of the Done issues.
    """
    return await get_issue_ids_by_state(state_name="done", updated_since=updated_since)


def is_mergeable_step(step: str | None) -> bool:
    """Return whether a session in this step may be marked merged.

    Only a session that opened its pull request (``completed``) can be merged,
    so a ticket a human closed afterwards records the merge. A session left at
    ``wiki`` or ``push`` stopped before its pull request was created, and one
    parked in ``failed`` or ``awaiting_input`` keeps that marker: Done is not
    proof a pull request landed, and rewriting the step would erase why the
    run stopped.

    Args:
        step: The session's current workflow step, or None when it has none.

    Returns:
        bool: True when the step is the one a successful run finishes with.
    """
    return step in MERGED_FROM_STEPS


async def mark_sessions_merged(task_ids: Sequence[str]) -> None:
    """Move the session of every Done ticket that finished its workflow to merged.

    A ticket that reaches Done was closed after its pull request landed, so a
    session that completed its workflow moves to ``merged``. A task without a
    session, a session already at ``merged`` and a session left in a failure
    step are skipped, so the poll is idempotent and never rewrites a terminal
    failure into a success. The update re-checks the step, so a session that
    moved after it was read is left alone, and the step and its history row
    are written together, so the merge event cannot go missing for a session
    no later poll revisits.

    Args:
        task_ids: The Linear ids of the Done tasks to process.
    """
    steps = await get_session_steps(task_ids=list(task_ids))
    for task_id in task_ids:
        step = steps.get(task_id)
        if not is_mergeable_step(step=step):
            continue
        if await update_session_step_with_history(task_id=task_id, step=MERGED_STEP, from_steps=MERGED_FROM_STEPS):
            logger.info(f"Marked session {task_id} as merged from step {step}")


async def poll_done_issues() -> None:
    """Poll Linear for Done tickets and mark their sessions merged.

    The cursor advances to the start of this poll, minus an overlap that
    absorbs clock skew between the host and Linear, only once the poll
    succeeded, so a failed poll is retried over the same window.
    """
    logger.debug("Polling Linear API for Done issues")
    started_at = datetime.now(UTC)
    task_ids = await get_done_issue_ids(updated_since=done_cursor.updated_since)
    if task_ids:
        await mark_sessions_merged(task_ids=task_ids)
    else:
        logger.debug("No Done issues found")
    done_cursor.updated_since = started_at - DONE_POLL_OVERLAP
