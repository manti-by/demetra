from sqlalchemy.exc import SQLAlchemyError

from demetra.library.constants import FASTTRACK_LABEL, FULLFLOW_LABEL
from demetra.library.exceptions import EnvironmentConfigError, FastTrackError, LinearError
from demetra.library.models import Context
from demetra.services.linear import add_issue_label, resolve_label_id
from demetra.services.llm.openrouter import decide_fasttrack
from demetra.services.persistence.database import get_session, update_session_labels
from demetra.services.runtime.tui import print_message
from demetra.settings import LINEAR


UNDECIDED_STEPS = ("initial", "draft", "plan")


def _flow_label_in(labels: list[str]) -> str | None:
    """Return the flow label a label set carries, if any.

    Args:
        labels: The labels stored on a session.

    Returns:
        str | None: ``FastTrack`` or ``FullFlow`` when one of them is present,
            otherwise None.
    """
    flow_labels = {FASTTRACK_LABEL.casefold(), FULLFLOW_LABEL.casefold()}
    for label in labels:
        if label.casefold() in flow_labels:
            return label
    return None


def _flow_label(context: Context) -> str | None:
    """Return the flow label a session already carries, if any.

    Args:
        context: The workflow context with the session.

    Returns:
        str | None: ``FastTrack`` or ``FullFlow`` when one of them is stored,
            otherwise None.
    """
    if context.session is None:
        return None
    return _flow_label_in(context.session.labels)


def _configured_label_id(context: Context, label: str) -> str:
    """Return the Linear label id configured for a flow label.

    The project and user-shared env layers come first, so a project can point
    at the labels of its own workspace, and the platform settings are the
    fallback.

    Args:
        context: The workflow context carrying the env layers.
        label: The flow label name, ``FastTrack`` or ``FullFlow``.

    Returns:
        str: The configured label id, or an empty string when unconfigured.
    """
    is_fasttrack = label.casefold() == FASTTRACK_LABEL.casefold()
    key = "LINEAR_FASTTRACK_LABEL_ID" if is_fasttrack else "LINEAR_FULLFLOW_LABEL_ID"
    configured = context.environment.lookup(key)
    if configured:
        return configured
    return LINEAR["fasttrack_label_id"] if is_fasttrack else LINEAR["fullflow_label_id"]


async def _sync_linear_label(context: Context, label: str) -> None:
    """Mirror a session flow label onto its Linear ticket, best effort.

    The session label already drives the workflow, so a Linear failure only
    leaves the ticket without the label. The opposite flow label is removed in
    the same update, so the ticket never carries both.

    Args:
        context: The workflow context with the Linear task.
        label: The flow label to apply, ``FastTrack`` or ``FullFlow``.
    """
    opposite = FULLFLOW_LABEL if label.casefold() == FASTTRACK_LABEL.casefold() else FASTTRACK_LABEL
    try:
        team_id = context.environment.linear_value("team_id")
    except EnvironmentConfigError:
        team_id = None
    try:
        label_id = await resolve_label_id(
            name=label, configured_id=_configured_label_id(context, label), team_id=team_id
        )
        if label_id is None:
            print_message(f"Linear label '{label}' is not configured, skipping the ticket label.", style="warning")
            return
        opposite_id = await resolve_label_id(
            name=opposite, configured_id=_configured_label_id(context, opposite), team_id=team_id
        )
        remove_label_id = opposite_id if opposite_id != label_id else None
        if not await add_issue_label(task_id=context.task.id, label_id=label_id, remove_label_id=remove_label_id):
            print_message(f"Failed to label the ticket '{label}', continuing.", style="warning")
    except (LinearError, OSError) as e:
        print_message(f"Failed to label the ticket '{label}': {e}, continuing.", style="warning")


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
    decided = _flow_label(context)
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
        label = _flow_label_in(persisted.labels) or label
    session.labels = [label]
    print_message(f"Session flow: {label}.", style="result")

    if not context.is_chat:
        await _sync_linear_label(context=context, label=label)
    return label.casefold() == FASTTRACK_LABEL.casefold()
