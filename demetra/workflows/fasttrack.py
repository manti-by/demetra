from sqlalchemy.exc import SQLAlchemyError

from demetra.library.constants import FASTTRACK_LABEL, FULLFLOW_LABEL
from demetra.library.exceptions import FastTrackError
from demetra.library.models import Context
from demetra.services.linear import flow_label, flow_label_in, sync_linear_label
from demetra.services.llm.openrouter import decide_fasttrack
from demetra.services.persistence.database import get_session, update_session_labels
from demetra.services.runtime.tui import print_message


UNDECIDED_STEPS = ("initial", "draft", "plan")


async def resolve_fasttrack(context: Context) -> bool:
    """Decide and record whether a session runs the FastTrack flow.

    The decider runs once per session, before the flow starts, and its verdict
    is stored on the session so a re-picked session never pays for it again. A
    session that already carries a flow label, already has a plan, or already
    moved past the plan step keeps its flow: a resumed build is never flipped to
    FastTrack mid-session. A failed decider call runs the full flow without
    recording a verdict, so a transient provider outage cannot pin the session
    to one flow. The first stored verdict wins, so a ticket picked twice while
    the first job decides never has its flow overwritten, and this job routes by
    the stored label. A failed label write runs the full flow instead of routing
    by a verdict that was never persisted. The verdict is mirrored onto the
    Linear ticket when the task is Linear-backed; chat tasks keep it on the
    session only.

    Args:
        context: The workflow context.

    Returns:
        bool: True when the session runs the FastTrack flow.
    """
    if context.is_research or context.session is None:
        return False

    session = context.session
    decided = flow_label(context=context)
    if decided is not None:
        print_message(f"Session flow already decided: {decided}.", style="info")
        return session.is_fasttrack

    if session.build_plan or session.test_plan or session.step not in UNDECIDED_STEPS:
        print_message("Session already has a plan, running the full flow.", style="info")
        return False

    print_message("Deciding the session flow", style="heading")
    try:
        is_fasttrack = await decide_fasttrack(
            task_text=context.task.text, task_id=context.task.id, environment=context.environment
        )
    except FastTrackError as e:
        print_message(f"FastTrack decision failed: {e}; running the full flow.", style="warning")
        return False

    label = FASTTRACK_LABEL if is_fasttrack else FULLFLOW_LABEL
    try:
        updated = await update_session_labels(task_id=context.task.id, labels=[label], keep_existing=True)
        persisted = None if updated else await get_session(task_id=context.task.id)
    except SQLAlchemyError as e:
        print_message(f"Failed to record the session flow: {e}; running the full flow.", style="warning")
        return False
    if persisted is not None:
        label = flow_label_in(labels=persisted.labels) or label
    session.labels = [label]
    print_message(f"Session flow: {label}.", style="result")

    if not context.is_chat:
        await sync_linear_label(context=context, label=label)
    return label.casefold() == FASTTRACK_LABEL.casefold()
