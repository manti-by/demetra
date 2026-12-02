from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from demetra.library.models import DonePollCursor
from demetra.services.daemons.status import (
    MERGED_FROM_STEPS,
    get_done_issue_ids,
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


async def _session_at(task_id: str, step: str) -> None:
    await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
    await update_session_step(task_id=task_id, step=step)


class TestIsMergeableStep:
    def test_rejects_a_session_that_stopped_before_its_pull_request(self):
        assert is_mergeable_step(step="wiki") is False
        assert is_mergeable_step(step="push") is False

    def test_rejects_a_failed_or_parked_session(self):
        assert is_mergeable_step(step="failed") is False
        assert is_mergeable_step(step="awaiting_input") is False

    def test_rejects_a_session_that_is_still_running(self):
        for step in ("initial", "plan", "build", "validate", "review", "lint", "test", "research", "researched"):
            assert is_mergeable_step(step=step) is False

    def test_rejects_a_missing_step(self):
        assert is_mergeable_step(step=None) is False


class TestGetDoneIssueIds:
    @pytest.mark.asyncio
    async def test_polls_the_done_state_since_the_cursor(self):
        since = datetime(2026, 12, 1, tzinfo=UTC)
        with patch("demetra.services.daemons.status.get_issue_ids_by_state", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = ["task-1"]

            task_ids = await get_done_issue_ids(updated_since=since)

        mock_get.assert_awaited_once_with(state_name="done", updated_since=since)
        assert task_ids == ["task-1"]

    @pytest.mark.asyncio
    async def test_the_id_query_reads_no_issue_payload(self):
        """The Done column grows without bound, so the poll must stay light."""
        query = await get_query(name="get_issue_ids")

        assert "comments" not in query
        assert "description" not in query
        assert "$filter: IssueFilter!" in query


class TestMarkSessionsMerged:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", ["wiki", "push"])
    async def test_keeps_a_session_that_never_opened_its_pull_request(self, setup_test_db, step):
        await _session_at(f"task-{step}", step)

        await mark_sessions_merged(task_ids=[f"task-{step}"])

        session = await get_session(task_id=f"task-{step}")
        assert session is not None
        assert session.step == step

    @pytest.mark.asyncio
    async def test_is_idempotent(self, setup_test_db):
        await _session_at("task-idempotent", "completed")

        with patch(
            "demetra.services.daemons.status.update_session_step_with_history",
            side_effect=update_session_step_with_history,
        ) as mock_update:
            await mark_sessions_merged(task_ids=["task-idempotent"])
            await mark_sessions_merged(task_ids=["task-idempotent"])

        mock_update.assert_awaited_once_with(task_id="task-idempotent", step="merged", from_steps=MERGED_FROM_STEPS)

    @pytest.mark.asyncio
    async def test_leaves_a_session_that_moved_after_it_was_read(self, setup_test_db):
        """The step read before the update must not be trusted at write time."""
        await _session_at("task-moved", "build")

        with patch(
            "demetra.services.daemons.status.get_session_steps",
            new_callable=AsyncMock,
            return_value={"task-moved": "completed"},
        ):
            await mark_sessions_merged(task_ids=["task-moved"])

        session = await get_session(task_id="task-moved")
        assert session is not None
        assert session.step == "build"

    @pytest.mark.asyncio
    async def test_skips_a_task_without_a_session(self, setup_test_db):
        with patch(
            "demetra.services.daemons.status.update_session_step_with_history", new_callable=AsyncMock
        ) as mock_update:
            await mark_sessions_merged(task_ids=["task-without-session"])

        mock_update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_records_the_merged_step_in_the_timeline(self, setup_test_db):
        await _session_at("task-timeline", "completed")

        await mark_sessions_merged(task_ids=["task-timeline"])

        steps = [row.step for row in await get_session_history(task_id="task-timeline")]
        assert steps.count("merged") == 1

    @pytest.mark.asyncio
    async def test_writes_the_step_and_its_history_row_together(self, setup_test_db):
        """A failed transition must not leave the step at merged without its row."""
        await _session_at("task-atomic", "completed")

        with patch(
            "demetra.services.persistence.database.insert",
            side_effect=RuntimeError("database is down"),
        ):
            with pytest.raises(RuntimeError):
                await mark_sessions_merged(task_ids=["task-atomic"])

        session = await get_session(task_id="task-atomic")
        assert session is not None
        assert session.step == "completed"
        assert "merged" not in [row.step for row in await get_session_history(task_id="task-atomic")]


class TestPollDoneIssues:
    @pytest.fixture
    def cursor(self):
        cursor = DonePollCursor()
        with patch("demetra.services.daemons.status.done_cursor", cursor):
            yield cursor

    @pytest.mark.asyncio
    async def test_marks_the_sessions_of_every_done_ticket(self, cursor):
        with (
            patch(
                "demetra.services.daemons.status.get_done_issue_ids",
                new_callable=AsyncMock,
                return_value=["task-1"],
            ),
            patch("demetra.services.daemons.status.mark_sessions_merged", new_callable=AsyncMock) as mock_mark,
        ):
            await poll_done_issues()

        mock_mark.assert_awaited_once_with(task_ids=["task-1"])

    @pytest.mark.asyncio
    async def test_does_nothing_without_done_tickets(self, cursor):
        with (
            patch("demetra.services.daemons.status.get_done_issue_ids", new_callable=AsyncMock, return_value=[]),
            patch("demetra.services.daemons.status.mark_sessions_merged", new_callable=AsyncMock) as mock_mark,
        ):
            await poll_done_issues()

        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_keeps_the_cursor_when_a_poll_fails(self, cursor):
        with (
            patch(
                "demetra.services.daemons.status.get_done_issue_ids",
                new_callable=AsyncMock,
                side_effect=OSError("network down"),
            ),
            pytest.raises(OSError),
        ):
            await poll_done_issues()

        assert cursor.updated_since is None
