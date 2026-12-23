import logging
import time
from dataclasses import dataclass

import demetra.services.linear as service
from demetra.library.constants import FASTTRACK_LABEL, FULLFLOW_LABEL
from demetra.library.exceptions import EnvironmentConfigError, LinearError
from demetra.library.models import Context
from demetra.settings import LINEAR


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LinearLabel:
    """An issue label of a Linear team.

    Attributes:
        id: The Linear label id.
        name: The label name, e.g. ``"FastTrack"``.
    """

    id: str
    name: str


_TEAM_LABELS_TTL = 300.0

_TEAM_LABELS: dict[str, tuple[float, list[LinearLabel]]] = {}


async def fetch_team_labels(team_id: str) -> list[LinearLabel]:
    """Return the issue labels of a Linear team.

    The labels are cached per team id for a bounded period, so a workflow run
    fetches them once no matter how many tickets it labels, while a re-created
    label is still picked up without a process restart. Every page of the
    team's labels is requested, so a label past the first page is still found,
    and only a complete lookup is cached. A failed request is reported and
    yields an empty list so the caller falls back to the configured label id
    instead of failing the workflow.

    Args:
        team_id: The Linear team id.

    Returns:
        list[LinearLabel]: The team's issue labels, empty when unavailable.
    """
    cached = _TEAM_LABELS.get(team_id)
    if cached is not None and time.monotonic() - cached[0] < _TEAM_LABELS_TTL:
        return cached[1]

    try:
        query = await service.get_query(name="get_team_labels")
    except (LinearError, OSError) as e:
        logger.warning(f"Failed to load the Linear labels of team {team_id}: {e}")
        return []

    labels: list[LinearLabel] = []
    after: str | None = None
    while True:
        try:
            result = await service.graphql_request(query=query, variables={"teamId": team_id, "after": after})
        except (LinearError, OSError) as e:
            logger.warning(f"Failed to load the Linear labels of team {team_id}: {e}")
            return []

        errors = result.get("errors")
        if errors:
            logger.warning(f"Failed to load the Linear labels of team {team_id}: {errors}")
            return []

        team = (result.get("data") or {}).get("team") or {}
        connection = team.get("labels") or {}
        labels.extend(
            LinearLabel(id=label["id"], name=label.get("name") or "")
            for label in connection.get("nodes") or []
            if label.get("id")
        )
        page_info = connection.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        after = page_info.get("endCursor")
        if not after:
            break

    if labels:
        _TEAM_LABELS[team_id] = (time.monotonic(), labels)
    return labels


async def resolve_label_id(*, name: str, configured_id: str, team_id: str | None) -> str | None:
    """Resolve the Linear label id for a label name.

    The team label named after ``name`` wins over the configured
    ``LINEAR_<NAME>_LABEL_ID``, so a label that was re-created after a workspace
    reset is still found. The configured id is kept whenever the team id is
    unknown, the team has no label with that name, or the labels cannot be
    loaded, so an intentional configuration is never overridden.

    Args:
        name: The label name, e.g. ``"FastTrack"``.
        configured_id: The label id resolved from the environment layers.
        team_id: The Linear team id, or None when it is not configured.

    Returns:
        str | None: The label id to use, or None when no layer provides one.
    """
    if team_id:
        labels = await fetch_team_labels(team_id=team_id)
        matched = next((label for label in labels if label.name.casefold() == name.casefold()), None)
        if matched is not None:
            return matched.id
    return configured_id or None


def flow_label_in(labels: list[str]) -> str | None:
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


def flow_label(context: Context) -> str | None:
    """Return the flow label a session already carries, if any.

    Args:
        context: The workflow context with the session.

    Returns:
        str | None: ``FastTrack`` or ``FullFlow`` when one of them is stored,
            otherwise None.
    """
    if context.session is None:
        return None
    return flow_label_in(labels=context.session.labels)


def configured_label_id(context: Context, label: str) -> str:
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
    configured = context.environment.lookup(key=key)
    if configured:
        return configured
    return LINEAR["fasttrack_label_id"] if is_fasttrack else LINEAR["fullflow_label_id"]


async def sync_linear_label(context: Context, label: str) -> None:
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
            name=label, configured_id=configured_label_id(context=context, label=label), team_id=team_id
        )
        if label_id is None:
            service.print_message(
                f"Linear label '{label}' is not configured, skipping the ticket label.", style="warning"
            )
            return
        opposite_id = await resolve_label_id(
            name=opposite, configured_id=configured_label_id(context=context, label=opposite), team_id=team_id
        )
        remove_label_id = opposite_id if opposite_id != label_id else None
        if not await service.add_issue_label(
            task_id=context.task.id, label_id=label_id, remove_label_id=remove_label_id
        ):
            service.print_message(f"Failed to label the ticket '{label}', continuing.", style="warning")
    except (LinearError, OSError) as e:
        service.print_message(f"Failed to label the ticket '{label}': {e}, continuing.", style="warning")
