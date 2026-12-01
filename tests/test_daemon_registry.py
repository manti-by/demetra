import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from demetra.services.daemons.registry import DaemonSource, build_sources
from demetra.settings import DEPLOY, LISTENER_POLL_INTERVAL, WATCHER_POLL_INTERVAL


class TestBuildSources:
    def test_returns_every_source_with_its_own_interval(self):
        sources = {source.name: source.interval for source in build_sources()}

        assert sources == {
            "linear_todo": WATCHER_POLL_INTERVAL,
            "linear_done": WATCHER_POLL_INTERVAL,
            "github_notifications": LISTENER_POLL_INTERVAL,
            "deploy": DEPLOY["poll_interval"],
        }

    def test_every_source_carries_a_callable_poll(self):
        for source in build_sources():
            assert isinstance(source, DaemonSource)
            assert callable(source.poll)

    def test_the_registry_covers_the_three_merged_sources_and_the_status_listener(self):
        names = {source.name for source in build_sources()}

        assert names == {"linear_todo", "linear_done", "github_notifications", "deploy"}


class TestDaemonLoop:
    @pytest.mark.asyncio
    async def test_polls_every_due_source_then_sleeps(self):
        from demetra.watcher import main

        polls = {name: AsyncMock() for name in ("a", "b")}
        sources = [
            DaemonSource(name="a", interval=10, poll=polls["a"]),
            DaemonSource(name="b", interval=30, poll=polls["b"]),
        ]

        with (
            patch("demetra.watcher.init_db", new_callable=AsyncMock),
            patch("demetra.watcher.build_sources", return_value=sources),
            patch("demetra.watcher.asyncio.sleep", new_callable=AsyncMock, side_effect=StopIteration),
        ):
            with pytest.raises(RuntimeError, match="coroutine raised StopIteration"):
                await main()

        polls["a"].assert_awaited_once()
        polls["b"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_failing_source_does_not_stall_the_others(self):
        from demetra.watcher import main

        failing = AsyncMock(side_effect=RuntimeError("boom"))
        healthy = AsyncMock()
        sources = [
            DaemonSource(name="failing", interval=10, poll=failing),
            DaemonSource(name="healthy", interval=10, poll=healthy),
        ]

        with (
            patch("demetra.watcher.init_db", new_callable=AsyncMock),
            patch("demetra.watcher.build_sources", return_value=sources),
            patch("demetra.watcher.asyncio.sleep", new_callable=AsyncMock, side_effect=StopIteration),
        ):
            with pytest.raises(RuntimeError, match="coroutine raised StopIteration"):
                await main()

        failing.assert_awaited_once()
        healthy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_each_source_keeps_its_own_interval(self):
        from demetra.watcher import main

        polls = {"every_tick": 0, "once": 0}

        def make_poll(name: str) -> AsyncMock:
            async def _poll() -> None:
                polls[name] += 1

            return AsyncMock(side_effect=_poll)

        sources = [
            DaemonSource(name="every_tick", interval=0, poll=make_poll("every_tick")),
            DaemonSource(name="once", interval=10**9, poll=make_poll("once")),
        ]
        ticks = {"count": 0}

        def next_tick(_interval: float) -> None:
            ticks["count"] += 1
            if ticks["count"] > 4:
                raise StopIteration

        with (
            patch("demetra.watcher.init_db", new_callable=AsyncMock),
            patch("demetra.watcher.build_sources", return_value=sources),
            patch("demetra.watcher.asyncio.sleep", new_callable=AsyncMock, side_effect=next_tick),
        ):
            with pytest.raises(RuntimeError, match="coroutine raised StopIteration"):
                await main()

        assert polls["every_tick"] > polls["once"]
        assert polls["once"] == 1

    @pytest.mark.asyncio
    async def test_cancellation_propagates(self):
        from demetra.watcher import main

        cancelled = AsyncMock(side_effect=asyncio.CancelledError)
        sources = [DaemonSource(name="cancelled", interval=10, poll=cancelled)]

        with (
            patch("demetra.watcher.init_db", new_callable=AsyncMock),
            patch("demetra.watcher.build_sources", return_value=sources),
        ):
            with pytest.raises(asyncio.CancelledError):
                await main()
