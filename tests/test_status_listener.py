from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from demetra.library.models import DonePollCursor
from demetra.services.daemons.status import (
    MERGED_FROM_STEPS,
    MERGED_PR_FROM_STEPS,
    get_done_issue_ids,
    is_mergeable_step,
    mark_open_pr_sessions_merged,
    mark_sessions_merged,
    poll_done_issues,
    poll_merged_pull_requests,
)
from demetra.services.linear.graphql import get_query
from demetra.services.persistence.database import (
    create_project,
    get_session,
    get_session_history,
    update_session_pr_link,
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
        assert is_mergeable_step(step="timed_out") is False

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
    async def test_keeps_a_timed_out_session_parked(self, setup_test_db):
        await _session_at("task-timed-out-parked", "timed_out")

        await mark_sessions_merged(task_ids=["task-timed-out-parked"])

        session = await get_session(task_id="task-timed-out-parked")
        assert session is not None
        assert session.step == "timed_out"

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


async def _open_pr_session(task_id: str, *, step: str = "completed", repository: str = "owner/repo") -> None:
    owner, name = repository.split("/")
    project = await create_project(
        user_id="user-1",
        name=f"project-{name}",
        repository_url=f"https://github.com/{owner}/{name}.git",
        repository_owner=owner,
        repository_name=name,
    )
    await upsert_pending_session(
        task_id=task_id,
        session_id=None,
        name="Test",
        project_id=project["id"],
        user_id="user-1",
        kind="linear",
    )
    await update_session_pr_link(task_id=task_id, pr_link=f"https://github.com/{owner}/{name}/pull/42")
    await update_session_step(task_id=task_id, step=step)


class TestMarkOpenPrSessionsMerged:
    @pytest.mark.asyncio
    async def test_promotes_a_session_whose_pull_request_is_merged(self, setup_test_db):
        await _open_pr_session("task-merged")

        promoted = await mark_open_pr_sessions_merged(
            sessions=[{"task_id": "task-merged", "pr_link": "https://github.com/owner/repo/pull/42"}],
            merged_urls={"https://github.com/owner/repo/pull/42"},
        )

        assert promoted == 1
        session = await get_session(task_id="task-merged")
        assert session is not None
        assert session.step == "merged"
        assert "merged" in [row.step for row in await get_session_history(task_id="task-merged")]

    @pytest.mark.asyncio
    async def test_leaves_a_session_whose_pull_request_is_open(self, setup_test_db):
        await _open_pr_session("task-open")

        promoted = await mark_open_pr_sessions_merged(
            sessions=[{"task_id": "task-open", "pr_link": "https://github.com/owner/repo/pull/42"}],
            merged_urls={"https://github.com/owner/repo/pull/7"},
        )

        assert promoted == 0
        session = await get_session(task_id="task-open")
        assert session is not None
        assert session.step == "completed"

    @pytest.mark.asyncio
    async def test_promotes_a_session_that_is_resolving_a_conflict(self, setup_test_db):
        await _open_pr_session("task-rebase", step="rebase")

        promoted = await mark_open_pr_sessions_merged(
            sessions=[{"task_id": "task-rebase", "pr_link": "https://github.com/owner/repo/pull/42"}],
            merged_urls={"https://github.com/owner/repo/pull/42"},
        )

        assert promoted == 1
        session = await get_session(task_id="task-rebase")
        assert session is not None
        assert session.step == "merged"

    @pytest.mark.asyncio
    async def test_keeps_a_failed_session(self, setup_test_db):
        await _open_pr_session("task-failed", step="failed")

        promoted = await mark_open_pr_sessions_merged(
            sessions=[{"task_id": "task-failed", "pr_link": "https://github.com/owner/repo/pull/42"}],
            merged_urls={"https://github.com/owner/repo/pull/42"},
        )

        assert promoted == 0
        session = await get_session(task_id="task-failed")
        assert session is not None
        assert session.step == "failed"

    def test_the_source_steps_cover_the_runs_that_hold_a_pull_request(self):
        assert MERGED_PR_FROM_STEPS == {"completed", "merge", "rebase"}


class TestPollMergedPullRequests:
    @pytest.mark.asyncio
    async def test_reads_each_repository_once(self, setup_test_db):
        await _open_pr_session("task-a", repository="owner/repo")
        await _open_pr_session("task-b", repository="owner/repo")

        with (
            patch(
                "demetra.services.daemons.status.get_open_pr_sessions",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "task_id": "task-a",
                        "pr_link": "https://github.com/owner/repo/pull/1",
                        "repository_owner": "owner",
                        "repository_name": "repo",
                    },
                    {
                        "task_id": "task-b",
                        "pr_link": "https://github.com/owner/repo/pull/2",
                        "repository_owner": "owner",
                        "repository_name": "repo",
                    },
                ],
            ),
            patch(
                "demetra.services.daemons.status.get_merged_pr_urls",
                new_callable=AsyncMock,
                return_value=["https://github.com/owner/repo/pull/1"],
            ) as mock_merged,
        ):
            await poll_merged_pull_requests()

        mock_merged.assert_awaited_once()
        assert mock_merged.await_args_list[0].kwargs["full_name"] == "owner/repo"
        assert mock_merged.await_args_list[0].kwargs["pr_links"] == [
            "https://github.com/owner/repo/pull/1",
            "https://github.com/owner/repo/pull/2",
        ]
        merged = await get_session(task_id="task-a")
        assert merged is not None
        assert merged.step == "merged"
        opened = await get_session(task_id="task-b")
        assert opened is not None
        assert opened.step == "completed"

    @pytest.mark.asyncio
    async def test_skips_a_repository_whose_read_fails(self, setup_test_db):
        await _open_pr_session("task-failing")

        with (
            patch(
                "demetra.services.daemons.status.get_open_pr_sessions",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "task_id": "task-failing",
                        "pr_link": "https://github.com/owner/repo/pull/1",
                        "repository_owner": "owner",
                        "repository_name": "repo",
                    },
                ],
            ),
            patch(
                "demetra.services.daemons.status.get_merged_pr_urls",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch("demetra.services.daemons.status.mark_open_pr_sessions_merged", new_callable=AsyncMock) as mock_mark,
        ):
            await poll_merged_pull_requests()

        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_nothing_without_candidates(self):
        with (
            patch(
                "demetra.services.daemons.status.get_open_pr_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch("demetra.services.daemons.status.get_merged_pr_urls", new_callable=AsyncMock) as mock_merged,
        ):
            await poll_merged_pull_requests()

        mock_merged.assert_not_awaited()
