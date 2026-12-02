import argparse
import logging.config

from redis import Redis
from rq import Worker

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


connection = Redis.from_url(url=REDIS_URL)

if __name__ == "__main__":
    connection = Redis.from_url(url=REDIS_URL)
    try:
        worker = Worker(queues=parse_queues(), connection=connection)
        worker.work()
    except (KeyboardInterrupt, SystemExit):
        connection.close()
