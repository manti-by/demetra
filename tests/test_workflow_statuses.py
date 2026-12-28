from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from demetra.services.daemons.watcher import revalidate_awaiting_input_sessions
from demetra.services.persistence.database import (
    get_session,
    get_session_history,
    mark_session_posted,
    record_session_step,
    save_session,
    update_session_step,
    upsert_pending_session,
)
from demetra.workflows.lint import LintTestResult, run_ci_loop


class TestStepStorage:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", ["merge", "rebase", "timed_out"])
    async def test_the_new_statuses_persist(self, setup_test_db, step):
        """The step columns are plain varchar, so no enum or CHECK needs extending."""
        task_id = f"task-{step}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")

        await update_session_step(task_id=task_id, step=step)
        await record_session_step(task_id=task_id, step=step)

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.step == step
        assert step in [row.step for row in await get_session_history(task_id=task_id)]


class TestConditionalStepUpdate:
    @pytest.mark.asyncio
    async def test_a_terminal_write_preserves_a_merged_step(self, setup_test_db):
        task_id = "task-conditional-merged"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        await update_session_step(task_id=task_id, step="merged")

        await update_session_step(task_id=task_id, step="failed", from_steps={"merge"})

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.step == "merged"

    @pytest.mark.asyncio
    async def test_a_terminal_write_applies_from_the_workflow_step(self, setup_test_db):
        task_id = "task-conditional-merging"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        await update_session_step(task_id=task_id, step="merge")

        await update_session_step(task_id=task_id, step="failed", from_steps={"merge"})

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.step == "failed"


class TestRunCiLoopStatus:
    @pytest.mark.asyncio
    async def test_a_pinned_status_survives_the_ci_phases(self):
        with (
            patch("demetra.workflows.lint.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.workflows.lint.record_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.lint.run_lint_and_test", new_callable=AsyncMock) as mock_lint,
            patch("demetra.workflows.lint._commit_and_push_ci_fixes", new_callable=AsyncMock),
            patch("demetra.workflows.lint.print_message"),
        ):
            mock_lint.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

            result = await run_ci_loop(
                target_path=Path("/tmp/worktree"),
                task_id="TASK-123",
                project_id="proj-1",
                branch_name="feature/branch",
                task_title="owner/repo #42 - merge",
                step="merge",
            )

        assert result is True
        assert [call.kwargs["step"] for call in mock_update_step.await_args_list] == ["merge", "merge"]
        assert mock_lint.await_args_list[0].kwargs["step"] == "merge"

    @pytest.mark.asyncio
    async def test_the_build_workflow_keeps_the_build_step(self):
        with (
            patch("demetra.workflows.lint.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.workflows.lint.record_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.lint.run_lint_and_test", new_callable=AsyncMock) as mock_lint,
            patch("demetra.workflows.lint._commit_and_push_ci_fixes", new_callable=AsyncMock),
            patch("demetra.workflows.lint.print_message"),
        ):
            mock_lint.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

            await run_ci_loop(
                target_path=Path("/tmp/worktree"),
                task_id="TASK-123",
                project_id="proj-1",
                branch_name="feature/branch",
                task_title="owner/repo #42 - merge",
            )

        assert [call.kwargs["step"] for call in mock_update_step.await_args_list] == ["build", "build"]
        assert mock_lint.await_args_list[0].kwargs["step"] is None


class TestRevalidateAwaitingInputSessions:
    async def _parked_session(
        self, task_id: str, *, build_plan: str = "", posted: bool = False, step: str = "awaiting_input"
    ) -> None:
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        if build_plan:
            await save_session(task_id=task_id, build_plan=build_plan)
        if posted:
            await mark_session_posted(task_id=task_id)
        await update_session_step(task_id=task_id, step=step)

    @pytest.mark.asyncio
    async def test_a_parked_session_with_an_unapproved_plan_replans(self, setup_test_db):
        await self._parked_session("task-unapproved", build_plan="stale plan")

        await revalidate_awaiting_input_sessions(task_ids=["task-unapproved"])

        session = await get_session(task_id="task-unapproved")
        assert session is not None
        assert session.step == "plan"
        assert session.build_plan == ""

    @pytest.mark.asyncio
    async def test_a_parked_session_with_an_approved_plan_resumes_the_build(self, setup_test_db):
        await self._parked_session("task-approved", build_plan="approved plan", posted=True)

        await revalidate_awaiting_input_sessions(task_ids=["task-approved"])

        session = await get_session(task_id="task-approved")
        assert session is not None
        assert session.step == "build"
        assert session.build_plan == "approved plan"

    @pytest.mark.asyncio
    async def test_a_session_in_another_step_is_left_alone(self, setup_test_db):
        await upsert_pending_session(task_id="task-running", session_id=None, name="Test", kind="linear")
        await update_session_step(task_id="task-running", step="build")

        await revalidate_awaiting_input_sessions(task_ids=["task-running"])

        session = await get_session(task_id="task-running")
        assert session is not None
        assert session.step == "build"

    @pytest.mark.asyncio
    async def test_a_task_without_a_session_is_skipped(self, setup_test_db):
        await revalidate_awaiting_input_sessions(task_ids=["task-missing"])

        assert await get_session(task_id="task-missing") is None

    @pytest.mark.asyncio
    async def test_a_timed_out_session_with_an_approved_plan_resumes_the_build(self, setup_test_db):
        await self._parked_session(
            "task-timed-out-approved",
            build_plan="approved plan",
            posted=True,
            step="timed_out",
        )

        await revalidate_awaiting_input_sessions(task_ids=["task-timed-out-approved"])

        session = await get_session(task_id="task-timed-out-approved")
        assert session is not None
        assert session.step == "build"
        assert session.build_plan == "approved plan"

    @pytest.mark.asyncio
    async def test_a_timed_out_session_without_approval_replans(self, setup_test_db):
        await self._parked_session(
            "task-timed-out-replan",
            build_plan="stale plan",
            step="timed_out",
        )

        await revalidate_awaiting_input_sessions(task_ids=["task-timed-out-replan"])

        session = await get_session(task_id="task-timed-out-replan")
        assert session is not None
        assert session.step == "plan"
        assert session.build_plan == ""
