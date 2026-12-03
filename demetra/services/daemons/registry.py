"""Source registry — wires every polled source into one daemon loop."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from demetra.services.daemons.deployer import enqueue_deploy_cycle
from demetra.services.daemons.listener import poll_notifications
from demetra.services.daemons.status import poll_done_issues, poll_merged_pull_requests
from demetra.services.daemons.watcher import poll_todo_issues
from demetra.settings import DEPLOY, LISTENER_POLL_INTERVAL, WATCHER_POLL_INTERVAL


@dataclass(frozen=True)
class DaemonSource:
    """One source the universal watcher polls.

    Attributes:
        name: The source name used in the daemon log.
        interval: Seconds between two polls of this source.
        poll: The coroutine that reads the source and dispatches what it finds.
    """

    name: str
    interval: int
    poll: Callable[[], Awaitable[None]]


def build_sources() -> list[DaemonSource]:
    """Return every configured source with its own interval and poll coroutine.

    Each poll only reads its source and enqueues work: the Linear TODO source
    enqueues workflow runs, the notification source enqueues merge, rebase,
    review-fix and comments workflows, the Linear Done and merged-pull-request
    sources record the merged step, and the deploy source enqueues a deploy
    cycle onto the deploy queue. Nothing long-running runs inside the daemon
    loop.

    Returns:
        list[DaemonSource]: The sources the daemon schedules.
    """
    return [
        DaemonSource(name="linear_todo", interval=WATCHER_POLL_INTERVAL, poll=poll_todo_issues),
        DaemonSource(name="linear_done", interval=WATCHER_POLL_INTERVAL, poll=poll_done_issues),
        DaemonSource(name="github_notifications", interval=LISTENER_POLL_INTERVAL, poll=poll_notifications),
        DaemonSource(name="github_merged_prs", interval=LISTENER_POLL_INTERVAL, poll=poll_merged_pull_requests),
        DaemonSource(name="deploy", interval=DEPLOY["poll_interval"], poll=enqueue_deploy_cycle),
    ]
