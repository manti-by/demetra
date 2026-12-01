import asyncio
import logging.config

from demetra.services.daemons.registry import build_sources
from demetra.services.persistence.database import init_db
from demetra.settings import LOGGING


logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)

TICK_INTERVAL = 1.0


async def main() -> None:
    """Poll every configured source and dispatch the matching workflow.

    Runs one loop over the source registry. Each source keeps its own interval,
    so the Linear TODO watcher, the GitHub notification listener, the Linear
    Done status listener and the deploy source poll at their own cadence while
    sharing one process, one log and one failure handler. A source that raises
    is logged and rescheduled without stalling the others.
    """
    await init_db()

    sources = build_sources()
    loop = asyncio.get_running_loop()
    next_due = {source.name: loop.time() for source in sources}
    for source in sources:
        logger.info(f"Watching {source.name} every {source.interval} seconds")

    while True:
        for source in sources:
            if loop.time() < next_due[source.name]:
                continue
            next_due[source.name] = loop.time() + source.interval
            try:
                await source.poll()

            except OSError as e:
                logger.error(f"Error polling {source.name}: {e}")

            except asyncio.CancelledError:
                logger.info("Poll loop cancelled, shutting down")
                raise

            except Exception:
                logger.exception(f"Error polling {source.name}")

        await asyncio.sleep(TICK_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
