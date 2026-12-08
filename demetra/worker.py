import argparse
import logging.config
import signal

from redis import Redis
from rq import Worker
from rq.worker.base import SHUTDOWN_SIGNAL

from demetra.services.runtime.subprocess import (
    collect_descendant_processes,
    reap_descendant_processes,
    signal_process_groups,
)
from demetra.settings import LOGGING, REDIS_URL


logging.config.dictConfig(LOGGING)


DEFAULT_QUEUES = "default"


def parse_queues(arguments: list[str] | None = None) -> list[str]:
    """Parse the comma-separated queue names this worker consumes.

    A plain ``default`` queue serves the workflow jobs; the privileged deploy
    worker is started with ``--queues deploy`` so a deploy job never lands on
    an unprivileged worker.

    Args:
        arguments: The command-line arguments, or None to read ``sys.argv``.

    Returns:
        list[str]: The queue names, in consumption priority order.
    """
    parser = argparse.ArgumentParser(description="Run an RQ worker over the given queues.")
    parser.add_argument("--queues", default=DEFAULT_QUEUES, help="Comma-separated queue names to consume.")
    parsed = parser.parse_args(arguments)
    return [name.strip() for name in parsed.queues.split(",") if name.strip()]


class ProcessGroupWorker(Worker):
    """RQ worker that stops the process groups a job leaves behind on a hard stop.

    RQ takes a work horse down by killing its process group. ``run_command``
    starts every child in its own session and OpenCode starts its shell commands
    detached, so those groups sit outside the horse's group and would outlive
    the kill. The worker parent is still alive at that point, so it captures the
    horse's descendants before the kill and stops their groups afterwards,
    without depending on the killed job's own cancellation handler.
    """

    def kill_horse(self, sig: signal.Signals = SHUTDOWN_SIGNAL) -> None:
        """Kill the work horse and every process group its job started.

        Args:
            sig: The signal RQ delivers to the horse's process group.
        """
        descendant_pids, descendant_pgids = collect_descendant_processes(root_pid=self.horse_pid)
        try:
            super().kill_horse(sig)
        finally:
            signal_process_groups(pids=descendant_pids, pgids=descendant_pgids, sig=signal.SIGKILL)
            reap_descendant_processes(pids=descendant_pids, pgids=descendant_pgids)


connection = Redis.from_url(url=REDIS_URL)

if __name__ == "__main__":
    connection = Redis.from_url(url=REDIS_URL)
    try:
        worker = ProcessGroupWorker(queues=parse_queues(), connection=connection)
        worker.work()
    except (KeyboardInterrupt, SystemExit):
        connection.close()
