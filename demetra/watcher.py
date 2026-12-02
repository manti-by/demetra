import asyncio
import logging.config

from demetra.services.daemons.registry import DaemonSource, build_sources
from demetra.services.persistence.database import init_db
from demetra.settings import LOGGING


logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)

TICK_INTERVAL = 1.0


async def run_source(source: DaemonSource) -> None:
    """Run one source poll, logging a failure without stalling the others.

    Args:
        source: The source to poll.
    """
    try:
        await source.poll()

    except OSError as e:
        logger.error(f"Error polling {source.name}: {e}")

    except asyncio.CancelledError:
        logger.info(f"Poll of {source.name} cancelled, shutting down")
        raise

    except Exception:
        logger.exception(f"Error polling {source.name}")


async def main() -> None:
    """Poll every configured source and dispatch the matching workflow.

    Runs one loop over the source registry, with each poll in its own task.
    Every source keeps its own interval, so the Linear TODO watcher, the GitHub
    notification listener, the Linear Done status listener and the deploy
    source poll at their own cadence while sharing one process, one log and one
    failure handler. A source that raises is logged and rescheduled without
    stalling the others, and a poll that hangs — a notification read waiting on
    a stalled ``gh`` command, for instance — no longer holds back the other
    sources for the command timeout, which is how the three separate processes
    used to behave for free. A source whose poll is still running when it comes
    due again is skipped, so one source never overlaps itself; the work it
    would have handed over is delayed, not lost.
    """
    await init_db()

    sources = build_sources()
    loop = asyncio.get_running_loop()
    next_due = {source.name: loop.time() for source in sources}
    running: dict[str, asyncio.Task[None]] = {}
    for source in sources:
        logger.info(f"Watching {source.name} every {source.interval} seconds")

    try:
        while True:
            for source in sources:
                if loop.time() < next_due[source.name]:
                    continue
                next_due[source.name] = loop.time() + source.interval
                task = running.get(source.name)
                if task is not None and not task.done():
                    logger.warning(f"Poll of {source.name} is still running, skipping this interval")
                    continue
                running[source.name] = asyncio.create_task(run_source(source))

            await asyncio.sleep(TICK_INTERVAL)

    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
