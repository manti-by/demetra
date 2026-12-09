import asyncio
import os
import signal
import sys
import time

import pytest
from redis import Redis
from rq import Queue

from demetra.worker import ProcessGroupWorker


HORSE_SCRIPT = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _wait_until_gone(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid=pid):
            return True
        await asyncio.sleep(0.05)
    return not _pid_alive(pid=pid)


async def _read_first_line(process: asyncio.subprocess.Process) -> str:
    assert process.stdout is not None
    return (await process.stdout.readline()).decode().strip()


class TestProcessGroupWorker:
    """Covers the hard stop, where the killed job cannot run its own cleanup."""

    @pytest.mark.asyncio
    async def test_kill_horse_stops_the_groups_the_job_started(self):
        horse = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            HORSE_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        detached_pid = int(await _read_first_line(process=horse))
        connection = Redis.from_url(url="redis://localhost:6379")
        # ``prepare_for_work=False`` skips the CLIENT SETNAME handshake, so the
        # test needs no Redis server: only the process-group cleanup of the
        # hard stop is under test here.
        worker = ProcessGroupWorker(
            queues=[Queue(name="default", connection=connection)],
            connection=connection,
            prepare_for_work=False,
        )
        worker._horse_pid = horse.pid

        worker.kill_horse(sig=signal.SIGKILL)
        await horse.wait()

        assert await _wait_until_gone(pid=detached_pid)
