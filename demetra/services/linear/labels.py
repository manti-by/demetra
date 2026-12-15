import logging
import time
from dataclasses import dataclass

import demetra.services.linear as service
from demetra.library.exceptions import LinearError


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
