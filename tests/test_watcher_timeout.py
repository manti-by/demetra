import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from demetra.library.models import Session
from demetra.services.persistence import database as database_module
from demetra.services.persistence.database import (
    get_exhausted_session_task_ids,
    upsert_pending_session,
)


@contextmanager
def _watcher_timeout_budget(value: str | None):
    import importlib
    import os

    original = os.environ.get("SUBPROCESS_TIMEOUT")
    if value is None:
        os.environ.pop("SUBPROCESS_TIMEOUT", None)
    else:
        os.environ["SUBPROCESS_TIMEOUT"] = value
    settings_module = importlib.reload(importlib.import_module("demetra.settings"))
    watcher_module = importlib.reload(importlib.import_module("demetra.services.daemons.watcher"))
    try:
        yield settings_module, watcher_module
    finally:
        if original is None:
            os.environ.pop("SUBPROCESS_TIMEOUT", None)
        else:
            os.environ["SUBPROCESS_TIMEOUT"] = original
        importlib.reload(importlib.import_module("demetra.settings"))
        importlib.reload(importlib.import_module("demetra.services.daemons.watcher"))


def _hanging_process():
    process = MagicMock()
    process.stdout = None
    process.stderr = None
    process.kill = MagicMock()

    async def _wait_forever():
        await asyncio.sleep(60)

    process.wait = AsyncMock(side_effect=_wait_forever)
    return process


def _exiting_process(returncode: int):
    process = MagicMock()
    process.stdout = None
    process.stderr = None
    process.kill = MagicMock()
    process.wait = AsyncMock(return_value=returncode)
    return process


def _session_mock(*, run_attempts: int = 0, user_id: str = "user-1", project_id: str = "project-1"):
    session = MagicMock(spec=Session)
    session.run_attempts = run_attempts
    session.user_id = user_id
    session.project_id = project_id
    return session


@contextmanager
def _patch_tree_termination(watcher_module):
    with (
        patch("demetra.services.runtime.subprocess.terminate_process_tree", new_callable=AsyncMock),
        patch.object(watcher_module, "terminate_process_tree", new_callable=AsyncMock) as mock_terminate,
    ):
        yield mock_terminate


def _assert_terminated(mock_terminate, process) -> None:
    mock_terminate.assert_awaited_once()
    call = mock_terminate.await_args
    assert (call.args and call.args[0] is process) or call.kwargs.get("process") is process


def _call_argument(call, name: str, index: int = 0):
    if name in call.kwargs:
        return call.kwargs[name]
    if len(call.args) > index:
        return call.args[index]
    return None


def _timeout_message(body: str) -> bool:
    lowered = (body or "").lower()
    return "timed out" in lowered or "timeout" in lowered


class TestWatcherTimeoutBudget:
    def test_the_watcher_budget_is_the_configured_subprocess_timeout(self):
        with _watcher_timeout_budget(None) as (settings_module, watcher_module):
            assert settings_module.SUBPROCESS_TIMEOUT == 14400
            assert watcher_module.TIMEOUT == settings_module.SUBPROCESS_TIMEOUT
            assert watcher_module.TIMEOUT != 3600
        with _watcher_timeout_budget("1") as (settings_module, watcher_module):
            assert settings_module.SUBPROCESS_TIMEOUT == 1
            assert watcher_module.TIMEOUT == settings_module.SUBPROCESS_TIMEOUT

    @pytest.mark.asyncio
    async def test_the_configured_budget_bounds_a_live_run(self):
        process = _hanging_process()
        session = _session_mock()
        with _watcher_timeout_budget("1") as (_, watcher_module):
            with (
                patch.object(
                    watcher_module.asyncio,
                    "create_subprocess_exec",
                    new_callable=AsyncMock,
                    return_value=process,
                ),
                patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
                patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
                patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value="comment-1"),
                patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
                patch.object(
                    watcher_module,
                    "resolve_awaiting_input_state",
                    new_callable=AsyncMock,
                    return_value=("awaiting-state", None),
                ),
                patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
                patch.object(watcher_module, "update_session_step", new_callable=AsyncMock) as mock_step,
                patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
                patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
                _patch_tree_termination(watcher_module) as mock_terminate,
            ):
                result = await asyncio.wait_for(
                    watcher_module.run_workflow(project_name="demetra", task_id="TASK-BUDGET"),
                    timeout=10,
                )

        assert result is False
        _assert_terminated(mock_terminate, process)
        mock_step.assert_awaited_once_with(task_id="TASK-BUDGET", step="timed_out")


class TestWorkflowTimeoutParking:
    @pytest.mark.asyncio
    async def test_a_timeout_stops_the_whole_process_tree(self):
        import demetra.services.daemons.watcher as watcher_module

        process = _hanging_process()
        session = _session_mock()
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None),
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id="TASK-TREE"),
                timeout=5,
            )

        assert result is False
        _assert_terminated(mock_terminate, process)
        process.kill.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_timed_out_linear_run_posts_and_mirrors_a_comment(self):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-COMMENT-{uuid4().hex[:8]}"
        process = _hanging_process()
        session = _session_mock()
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value="comment-1") as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock) as mock_record,
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module),
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        mock_post.assert_awaited_once()
        assert _call_argument(mock_post.await_args, "task_id") == task_id
        body = _call_argument(mock_post.await_args, "body", index=1)
        assert body and _timeout_message(body)
        mock_record.assert_awaited_once()
        record_call = mock_record.await_args
        assert _call_argument(record_call, "task_id") == task_id
        assert record_call.kwargs["kind"] == "failure"
        assert record_call.kwargs["external_id"] == "comment-1"

    @pytest.mark.asyncio
    async def test_a_timed_out_linear_run_moves_the_ticket_to_awaiting_input(self):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-MOVE-{uuid4().hex[:8]}"
        process = _hanging_process()
        session = _session_mock(user_id="user-7", project_id="project-9")
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value="comment-1"),
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ) as mock_resolve,
            patch.object(
                watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True
            ) as mock_update,
            patch.object(watcher_module, "resolve_linear_state", new_callable=AsyncMock) as mock_other_state,
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module),
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        mock_resolve.assert_awaited_once()
        assert _call_argument(mock_resolve.await_args, "user_id") == "user-7"
        assert _call_argument(mock_resolve.await_args, "project_id", index=1) == "project-9"
        mock_update.assert_awaited_once()
        update_call = mock_update.await_args
        assert _call_argument(update_call, "task_id") == task_id
        assert "awaiting-state" in (*update_call.args, *update_call.kwargs.values())
        mock_other_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_timed_out_run_writes_the_durable_timed_out_step(self, setup_test_db):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-STEP-{uuid4().hex[:8]}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        await database_module.update_session_step(task_id=task_id, step="build")
        process = _hanging_process()
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None),
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module),
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        session = await database_module.get_session(task_id=task_id)
        assert session is not None
        assert session.step == "timed_out"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("run_attempts", [0, 3])
    async def test_a_timeout_is_not_an_attempt_exhaustion(self, setup_test_db, run_attempts):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-NOT-EXHAUSTED-{run_attempts}-{uuid4().hex[:8]}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        process = _hanging_process()
        session = _session_mock(run_attempts=run_attempts)
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(watcher_module, "MAX_ATTEMPTS", {"run": 3}),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None) as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(
                watcher_module,
                "update_session_step",
                new_callable=AsyncMock,
                side_effect=database_module.update_session_step,
            ) as mock_step,
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock) as mock_increment,
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock) as mock_mark,
            _patch_tree_termination(watcher_module),
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        assert all("max run attempts reached" not in str(call).lower() for call in mock_post.call_args_list)
        mock_mark.assert_not_awaited()
        mock_increment.assert_not_awaited()
        steps = [call.kwargs.get("step") for call in mock_step.await_args_list]
        assert "timed_out" in steps
        assert "awaiting_input" not in steps
        session_row = await database_module.get_session(task_id=task_id)
        assert session_row is not None
        assert session_row.step == "timed_out"
        assert task_id not in await get_exhausted_session_task_ids(task_ids=[task_id])

    @pytest.mark.asyncio
    async def test_rq_has_nothing_to_rerun_after_a_timeout(self, setup_test_db):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-RQ-{uuid4().hex[:8]}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        process = _hanging_process()
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None),
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            patch.object(watcher_module, "delay_run_workflow", new_callable=AsyncMock) as mock_delay,
            patch.object(watcher_module, "enqueue_workflow") as mock_enqueue_binding,
            patch("demetra.services.persistence.queue.enqueue_workflow") as mock_enqueue,
            _patch_tree_termination(watcher_module),
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        mock_delay.assert_not_awaited()
        mock_enqueue_binding.assert_not_called()
        mock_enqueue.assert_not_called()
        session = await database_module.get_session(task_id=task_id)
        assert session is not None
        assert session.step == "timed_out"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", ["ticket_move_failed", "no_state", "comment_failed"])
    async def test_parking_survives_linear_failures(self, setup_test_db, variant):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-PARK-{variant}-{uuid4().hex[:8]}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        process = _hanging_process()
        if variant == "ticket_move_failed":
            comment_result, resolve_result, update_result = "comment-1", ("awaiting-state", None), False
        elif variant == "no_state":
            comment_result, resolve_result, update_result = "comment-1", (None, None), True
        else:
            comment_result, resolve_result, update_result = None, ("awaiting-state", None), True
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=comment_result),
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=resolve_result,
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=update_result),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        _assert_terminated(mock_terminate, process)
        session = await database_module.get_session(task_id=task_id)
        assert session is not None
        assert session.step == "timed_out"

    @pytest.mark.asyncio
    async def test_parking_survives_a_missing_session_row(self):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-MISSING-{uuid4().hex[:8]}"
        process = _hanging_process()
        with (
            patch.object(watcher_module, "TIMEOUT", 0.01),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=None),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None) as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ) as mock_resolve,
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock),
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock),
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        _assert_terminated(mock_terminate, process)
        if mock_resolve.await_args:
            assert _call_argument(mock_resolve.await_args, "user_id") == watcher_module.DEFAULT_USER_ID
        if mock_post.await_args:
            assert _call_argument(mock_post.await_args, "task_id") == task_id

    @pytest.mark.asyncio
    async def test_a_successful_run_is_untouched(self, setup_test_db):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-SUCCESS-{uuid4().hex[:8]}"
        await upsert_pending_session(task_id=task_id, session_id=None, name="Test", kind="linear")
        await database_module.update_session_step(task_id=task_id, step="build")
        process = _exiting_process(0)
        with (
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock) as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock) as mock_record,
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ) as mock_resolve,
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock) as mock_update,
            patch.object(watcher_module, "increment_run_attempts", new_callable=AsyncMock) as mock_increment,
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is True
        mock_post.assert_not_awaited()
        mock_record.assert_not_awaited()
        mock_resolve.assert_not_awaited()
        mock_update.assert_not_awaited()
        mock_increment.assert_not_awaited()
        mock_terminate.assert_not_awaited()
        session = await database_module.get_session(task_id=task_id)
        assert session is not None
        assert session.step == "build"

    @pytest.mark.asyncio
    async def test_a_non_zero_exit_keeps_its_run_attempt_accounting(self):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-EXIT-{uuid4().hex[:8]}"
        process = _exiting_process(1)
        session = _session_mock(run_attempts=3)
        with (
            patch.object(watcher_module, "MAX_ATTEMPTS", {"run": 3}),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock, return_value=None) as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(
                watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True
            ) as mock_update,
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock) as mock_step,
            patch.object(
                watcher_module, "increment_run_attempts", new_callable=AsyncMock, return_value=4
            ) as mock_increment,
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        mock_increment.assert_awaited_once()
        assert _call_argument(mock_increment.await_args, "task_id") == task_id
        mock_post.assert_awaited_once_with(task_id=task_id, body="Max run attempts reached")
        mock_update.assert_awaited_once()
        assert any(call.kwargs.get("step") == "awaiting_input" for call in mock_step.await_args_list)
        assert all(call.kwargs.get("step") != "timed_out" for call in mock_step.await_args_list)
        mock_terminate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_process_creation_failure_keeps_its_accounting(self):
        import demetra.services.daemons.watcher as watcher_module

        task_id = f"TASK-OSERROR-{uuid4().hex[:8]}"
        session = _session_mock(run_attempts=0)
        with (
            patch.object(watcher_module, "MAX_ATTEMPTS", {"run": 3}),
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                side_effect=OSError("cannot spawn"),
            ),
            patch.object(watcher_module, "get_session", new_callable=AsyncMock, return_value=session),
            patch.object(watcher_module, "is_chat_task", new_callable=AsyncMock, return_value=False),
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock) as mock_post,
            patch.object(watcher_module, "record_linear_comment", new_callable=AsyncMock),
            patch.object(
                watcher_module,
                "resolve_awaiting_input_state",
                new_callable=AsyncMock,
                return_value=("awaiting-state", None),
            ),
            patch.object(watcher_module, "update_ticket_status", new_callable=AsyncMock, return_value=True),
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock) as mock_step,
            patch.object(
                watcher_module, "increment_run_attempts", new_callable=AsyncMock, return_value=1
            ) as mock_increment,
            patch.object(watcher_module, "mark_attempts_exhausted", new_callable=AsyncMock),
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await asyncio.wait_for(
                watcher_module.run_workflow(project_name="demetra", task_id=task_id),
                timeout=5,
            )

        assert result is False
        mock_increment.assert_awaited_once()
        assert _call_argument(mock_increment.await_args, "task_id") == task_id
        mock_terminate.assert_not_awaited()
        assert all(call.kwargs.get("step") != "timed_out" for call in mock_step.await_args_list)
        mock_post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_empty_task_id_still_short_circuits(self):
        import demetra.services.daemons.watcher as watcher_module

        with (
            patch.object(
                watcher_module.asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
            ) as mock_exec,
            patch.object(watcher_module, "get_session", new_callable=AsyncMock) as mock_get_session,
            patch.object(watcher_module, "post_comment", new_callable=AsyncMock) as mock_post,
            patch.object(watcher_module, "update_session_step", new_callable=AsyncMock) as mock_step,
            _patch_tree_termination(watcher_module) as mock_terminate,
        ):
            result = await watcher_module.run_workflow(project_name="demetra", task_id="")

        assert result is False
        mock_exec.assert_not_awaited()
        mock_get_session.assert_not_awaited()
        mock_post.assert_not_awaited()
        mock_step.assert_not_awaited()
        mock_terminate.assert_not_awaited()
