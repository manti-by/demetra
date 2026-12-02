from unittest.mock import AsyncMock, patch

import pytest

from demetra.library.models import LinearTask
from demetra.services.daemons.status import (
    get_done_issues,
    is_mergeable_step,
    mark_sessions_merged,
    poll_done_issues,
)
from demetra.services.linear.graphql import get_query
from demetra.services.persistence.database import (
    get_session,
    get_session_history,
    update_session_step,
    update_session_step_with_history,
    upsert_pending_session,
)


def _done_task(task_id: str) -> LinearTask:
    return LinearTask(
        id=task_id,
        identifier="MNT-1",
        title="A done ticket",
        description="desc",
        priority=1,
        created_at="2026-01-01T00:00:00Z",
        state="Done",
    )


async def _session_at(task_id: str, step: str) -> None:
    await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
    await update_session_step(task_id=task_id, step=step)


class TestIsMergeableStep:
    def test_accepts_the_steps_a_finished_workflow_ends_with(self):
        assert is_mergeable_step("wiki")
        assert is_mergeable_step("push")
        assert is_mergeable_step("completed")

    def test_rejects_a_failed_or_parked_session(self):
        assert is_mergeable_step("failed") is False
        assert is_mergeable_step("awaiting_input") is False

    def test_rejects_a_session_that_is_still_running(self):
        for step in ("initial", "plan", "build", "validate", "review", "lint", "test", "research", "researched"):
            assert is_mergeable_step(step) is False

    def test_rejects_a_missing_step(self):
        assert is_mergeable_step(None) is False


class TestGetDoneIssues:
    @pytest.mark.asyncio
    async def test_polls_the_done_state(self):
        with patch("demetra.services.daemons.status.get_issues_by_state", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = [_done_task("task-1")]

            tasks = await get_done_issues()

        mock_get.assert_awaited_once_with(state_name="done", paginate=True)
        assert [task.id for task in tasks] == ["task-1"]

    @pytest.mark.asyncio
    async def test_the_state_query_orders_by_most_recently_updated(self):
        """Done accumulates, so the first page must hold the freshest tickets."""
        query = await get_query(name="get_all_issues")

        assert "orderBy: updatedAt" in query

    @pytest.mark.asyncio
    async def test_the_state_query_carries_a_cursor_for_the_next_page(self):
        """A closure beyond the first page is only reachable through pageInfo."""
        query = await get_query(name="get_all_issues")

        assert "$after: String" in query
        assert "pageInfo" in query
        assert "hasNextPage" in query
        assert "endCursor" in query


class TestMarkSessionsMerged:
    @pytest.mark.asyncio
    async def test_marks_a_completed_session_merged(self, setup_test_db):
        await _session_at("task-completed", "completed")

        await mark_sessions_merged(tasks=[_done_task("task-completed")])

        session = await get_session(task_id="task-completed")
        assert session is not None
        assert session.step == "merged"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", ["wiki", "push"])
    async def test_marks_a_session_in_a_final_publish_step(self, setup_test_db, step):
        await _session_at(f"task-{step}", step)

        await mark_sessions_merged(tasks=[_done_task(f"task-{step}")])

        session = await get_session(task_id=f"task-{step}")
        assert session is not None
        assert session.step == "merged"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", ["failed", "awaiting_input"])
    async def test_keeps_a_terminal_failure_step(self, setup_test_db, step):
        await _session_at(f"task-{step}", step)

        await mark_sessions_merged(tasks=[_done_task(f"task-{step}")])

        session = await get_session(task_id=f"task-{step}")
        assert session is not None
        assert session.step == step

    @pytest.mark.asyncio
    async def test_keeps_a_running_session_untouched(self, setup_test_db):
        await _session_at("task-running", "build")

        await mark_sessions_merged(tasks=[_done_task("task-running")])

        session = await get_session(task_id="task-running")
        assert session is not None
        assert session.step == "build"

    @pytest.mark.asyncio
    async def test_is_idempotent(self, setup_test_db):
        await _session_at("task-idempotent", "completed")

        with patch(
            "demetra.services.daemons.status.update_session_step_with_history",
            side_effect=update_session_step_with_history,
        ) as mock_update:
            await mark_sessions_merged(tasks=[_done_task("task-idempotent")])
            await mark_sessions_merged(tasks=[_done_task("task-idempotent")])

        mock_update.assert_awaited_once_with(task_id="task-idempotent", step="merged")

    @pytest.mark.asyncio
    async def test_skips_a_task_without_a_session(self, setup_test_db):
        with patch(
            "demetra.services.daemons.status.update_session_step_with_history", new_callable=AsyncMock
        ) as mock_update:
            await mark_sessions_merged(tasks=[_done_task("task-without-session")])

        mock_update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_records_the_merged_step_in_the_timeline(self, setup_test_db):
        await _session_at("task-timeline", "push")

        await mark_sessions_merged(tasks=[_done_task("task-timeline")])

        steps = [row.step for row in await get_session_history(task_id="task-timeline")]
        assert steps.count("merged") == 1

    @pytest.mark.asyncio
    async def test_writes_the_step_and_its_history_row_together(self, setup_test_db):
        """A failed transition must not leave the step at merged without its row."""
        await _session_at("task-atomic", "completed")

        with patch(
            "demetra.services.daemons.status.update_session_step_with_history",
            side_effect=RuntimeError("database is down"),
        ):
            with pytest.raises(RuntimeError):
                await mark_sessions_merged(tasks=[_done_task("task-atomic")])

        session = await get_session(task_id="task-atomic")
        assert session is not None
        assert session.step == "completed"
        assert "merged" not in [row.step for row in await get_session_history(task_id="task-atomic")]


class TestPollDoneIssues:
    @pytest.mark.asyncio
    async def test_marks_the_sessions_of_every_done_ticket(self):
        with (
            patch(
                "demetra.services.daemons.status.get_done_issues",
                new_callable=AsyncMock,
                return_value=[_done_task("task-1")],
            ),
            patch("demetra.services.daemons.status.mark_sessions_merged", new_callable=AsyncMock) as mock_mark,
        ):
            await poll_done_issues()

        mock_mark.assert_awaited_once_with(tasks=[_done_task("task-1")])

    @pytest.mark.asyncio
    async def test_does_nothing_without_done_tickets(self):
        with (
            patch("demetra.services.daemons.status.get_done_issues", new_callable=AsyncMock, return_value=[]),
            patch("demetra.services.daemons.status.mark_sessions_merged", new_callable=AsyncMock) as mock_mark,
        ):
            await poll_done_issues()

        mock_mark.assert_not_awaited()
