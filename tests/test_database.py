from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.models import ModelPrice, SessionState, TokenUsage, ToolUsage
from demetra.services.persistence.database import (
    _get_feedback_loops,
    claim_session_for_resume,
    create_chat,
    create_project,
    create_session,
    delete_session,
    ensure_task,
    get_connection,
    get_exhausted_session_task_ids,
    get_pending_session_task_ids,
    get_primary_agent_session_origin_step,
    get_session,
    get_session_history,
    get_session_id_by_task_id,
    get_session_state,
    get_sessions,
    increment_review_attempts,
    increment_run_attempts,
    invalidate_agent_sessions,
    is_project_ready,
    mark_attempts_exhausted,
    record_agent_invocation,
    record_llm_call,
    record_session_step,
    reset_review_attempts,
    reset_run_attempts,
    save_session,
    set_session_step,
    update_session_active_steps,
    update_session_is_research,
    update_session_labels,
    update_session_step,
    update_session_step_with_history,
    upsert_pending_session,
)


def _unique_task_id() -> str:
    return f"task-{uuid4().hex[:8]}"


def _unique_session_id() -> str:
    return f"session-{uuid4().hex[:8]}"


async def _fetch_agent_sessions(task_id: str) -> dict[str, dict]:
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                SELECT session_id, step, agent, model, fork_of, is_primary,
                       cursor_input, cursor_output, cursor_cost
                  FROM agent_sessions
                 WHERE task_id = :task_id
                """
            ),
            {"task_id": task_id},
        )
        return {row.session_id: dict(row._mapping) for row in result.fetchall()}


async def _fetch_tool_usage(task_id: str) -> list[dict]:
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                SELECT history_id, step, tool_name, calls, succeeded, failed, duration_ms
                  FROM session_tool_usage
                 WHERE task_id = :task_id
                 ORDER BY tool_name
                """
            ),
            {"task_id": task_id},
        )
        return [dict(row._mapping) for row in result.fetchall()]


class TestUpdateSessionStep:
    @pytest.mark.asyncio
    async def test_advances_step_without_writing_history(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)

        await update_session_step(task_id=task_id, step="build")

        state = await get_session_state(task_id)
        assert state is not None
        assert state.step == "build"
        assert await get_session_history(task_id=task_id) == []


class TestSetSessionStep:
    @pytest.mark.asyncio
    async def test_records_the_failure_history_without_a_session(self):
        task_id = _unique_task_id()
        await ensure_task(task_id=task_id, kind="linear")

        await set_session_step(task_id=task_id, step="failed", message="verification failed")

        history = await get_session_history(task_id=task_id)
        assert [(row.step, row.message) for row in history] == [("failed", "verification failed")]

    @pytest.mark.asyncio
    async def test_a_rejected_transition_writes_no_history(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await update_session_step(task_id=task_id, step="build")

        await set_session_step(task_id=task_id, step="merged", from_steps={"completed"})

        assert await get_session_history(task_id=task_id) == []


class TestUpdateSessionStepWithHistory:
    @pytest.mark.asyncio
    async def test_leaves_a_session_outside_the_source_steps(self):
        """A step another writer moved after it was read must not be overwritten."""
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await update_session_step(task_id=task_id, step="build")

        moved = await update_session_step_with_history(task_id=task_id, step="merged", from_steps={"completed"})

        assert moved is False
        state = await get_session_state(task_id)
        assert state is not None
        assert state.step == "build"
        assert await get_session_history(task_id=task_id) == []

    @pytest.mark.asyncio
    async def test_records_a_second_merge_after_a_rerun(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await update_session_step(task_id=task_id, step="completed")
        await update_session_step_with_history(task_id=task_id, step="merged", from_steps={"completed"})
        await update_session_step(task_id=task_id, step="completed")

        moved = await update_session_step_with_history(task_id=task_id, step="merged", from_steps={"completed"})

        assert moved is True
        history = await get_session_history(task_id=task_id)
        assert [row.step for row in history] == ["merged", "merged"]


class TestAttemptsExhaustedMarker:
    @pytest.mark.asyncio
    async def test_awaiting_input_step_alone_is_not_an_exhaustion_marker(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await update_session_step(task_id=task_id, step="awaiting_input")

        assert await get_exhausted_session_task_ids(task_ids=[task_id]) == set()

    @pytest.mark.asyncio
    async def test_marked_session_is_reported_only_for_requested_ids(self):
        marked, other = _unique_task_id(), _unique_task_id()
        await upsert_pending_session(task_id=marked, session_id=_unique_session_id())
        await upsert_pending_session(task_id=other, session_id=_unique_session_id())

        await mark_attempts_exhausted(task_id=marked)

        assert await get_exhausted_session_task_ids(task_ids=[marked, other]) == {marked}
        assert await get_exhausted_session_task_ids(task_ids=[other]) == set()
        assert await get_exhausted_session_task_ids(task_ids=[]) == set()

    @pytest.mark.asyncio
    async def test_reset_clears_counter_and_marker(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await increment_run_attempts(task_id=task_id)
        await mark_attempts_exhausted(task_id=task_id)

        assert await reset_run_attempts(task_id=task_id) == 0

        assert await get_exhausted_session_task_ids(task_ids=[task_id]) == set()
        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.run_attempts == 0


class TestReviewAttempts:
    @pytest.mark.asyncio
    async def test_increment_returns_zero_for_missing_session(self):
        assert await increment_review_attempts(task_id="MISSING-1") == 0

    @pytest.mark.asyncio
    async def test_reset_renews_the_review_budget(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await increment_review_attempts(task_id=task_id)
        await increment_review_attempts(task_id=task_id)

        assert await reset_review_attempts(task_id=task_id) == 0

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.review_attempts == 0


class TestRecordSessionStep:
    @pytest.mark.asyncio
    async def test_upserts_the_same_step_once(self):
        task_id = _unique_task_id()

        first = await record_session_step(task_id=task_id, step="awaiting_input")
        second = await record_session_step(task_id=task_id, step="awaiting_input")

        assert first.id == second.id
        assert len(await get_session_history(task_id=task_id)) == 1

    @pytest.mark.asyncio
    async def test_keeps_distinct_steps(self):
        task_id = _unique_task_id()

        await record_session_step(task_id=task_id, step="plan")
        await record_session_step(task_id=task_id, step="completed")

        steps = [row.step for row in await get_session_history(task_id=task_id)]
        assert steps == ["plan", "completed"]

    @pytest.mark.asyncio
    async def test_repeat_records_each_attempt(self):
        task_id = _unique_task_id()

        first = await record_session_step(task_id=task_id, step="lint", repeat=True)
        second = await record_session_step(task_id=task_id, step="lint", repeat=True)

        assert first.id != second.id
        steps = [row.step for row in await get_session_history(task_id=task_id)]
        assert steps == ["lint", "lint"]

    @pytest.mark.asyncio
    async def test_failure_message_overwrites_existing_row(self):
        task_id = _unique_task_id()

        first = await record_session_step(task_id=task_id, step="failed")
        second = await record_session_step(task_id=task_id, step="failed", message="Build failed: tests did not pass")

        assert first.id == second.id
        history = await get_session_history(task_id=task_id)
        assert len(history) == 1
        assert history[0].message == "Build failed: tests did not pass"


class TestRecordLLMCall:
    @pytest.mark.asyncio
    async def test_records_the_computed_cost_and_rate_snapshot(self):
        task_id = _unique_task_id()
        price = {"input": 0.3, "output": 1.2, "cache_read": 0.06, "cache_write": 0.0}

        entry = await record_llm_call(
            task_id=task_id,
            step="summarize_plan",
            model="deepseek/deepseek-flash",
            usage=TokenUsage(input=1000, output=100),
            cost=0.00042,
            price=price,
        )

        assert entry.cost == pytest.approx(0.00042)
        assert entry.price == price
        history = await get_session_history(task_id=task_id)
        assert history[0].cost == pytest.approx(0.00042)
        assert history[0].price == price

    @pytest.mark.asyncio
    async def test_records_the_failure_reason(self):
        task_id = _unique_task_id()

        await record_llm_call(task_id=task_id, step="generate_pr_description", message="timed out")

        history = await get_session_history(task_id=task_id)
        assert history[0].message == "timed out"

    @pytest.mark.asyncio
    async def test_every_call_gets_its_own_row(self):
        task_id = _unique_task_id()

        await record_llm_call(task_id=task_id, step="compose_wiki_page", usage=TokenUsage(input=10))
        await record_llm_call(task_id=task_id, step="compose_wiki_page", usage=TokenUsage(input=20))

        history = await get_session_history(task_id=task_id)
        assert len(history) == 2
        assert [row.input_tokens for row in history] == [10, 20]


class TestRecordAgentInvocation:
    @pytest.mark.asyncio
    async def test_delta_is_never_negative_when_cumulative_shrinks(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=2000)
        )

        entry = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=500)
        )

        assert entry.input_tokens == 0

    @pytest.mark.asyncio
    async def test_cursor_stays_monotonic_across_a_compaction_bump(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        first = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=25_343)
        )
        second = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=61_610)
        )
        third = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=79_942)
        )

        assert first.input_tokens == 25_343
        assert second.input_tokens == 36_267
        assert third.input_tokens == 18_332
        assert (await _fetch_agent_sessions(task_id))[session_id]["cursor_input"] == 79_942

    @pytest.mark.asyncio
    async def test_cost_delta_and_rate_snapshot_are_recorded(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        price = {"input": 0.3, "output": 1.2, "cache_read": 0.06, "cache_write": 0.0}
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            cost=0.25,
            price=price,
        )

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=200),
            cost=0.40,
            price=price,
        )

        assert entry.cost == pytest.approx(0.15)
        history = await get_session_history(task_id=task_id)
        assert [row.cost for row in history] == [pytest.approx(0.25), pytest.approx(0.15)]
        assert [row.price for row in history] == [price, price]

    @pytest.mark.asyncio
    async def test_priced_delta_is_calculated_at_the_current_rate(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        cheap = ModelPrice(provider="deepseek", source="test", input=1.0, output=1.0)
        expensive = ModelPrice(provider="deepseek", source="test", input=2.0, output=2.0)

        first = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=1_000_000),
            cost=1.0,
            rate_card=cheap,
        )
        second = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=2_000_000),
            cost=4.0,
            rate_card=expensive,
        )

        assert first.cost == pytest.approx(1.0)
        assert second.cost == pytest.approx(2.0)
        history = await get_session_history(task_id=task_id)
        assert [row.cost for row in history] == [pytest.approx(1.0), pytest.approx(2.0)]

    @pytest.mark.asyncio
    async def test_vendor_cursor_is_not_subtracted_from_a_later_priced_total(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        price = ModelPrice(provider="deepseek", source="test", input=2.0, output=2.0)

        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=1_000_000),
            cost=1.0,
        )
        priced = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=2_000_000),
            cost=2.5,
            rate_card=price,
        )

        assert priced.cost == pytest.approx(2.0)
        assert (await _fetch_agent_sessions(task_id))[session_id]["cursor_cost"] == 2.5

    @pytest.mark.asyncio
    async def test_vendor_cursor_keeps_one_basis_when_a_price_lookup_fails(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        priced = ModelPrice(provider="deepseek", source="test", input=1.0, output=1.0)

        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=1_000_000),
            cost=1.0,
            rate_card=priced,
        )
        unpriced = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=2_000_000),
            cost=2.5,
        )

        assert unpriced.cost == pytest.approx(1.5)

    @pytest.mark.asyncio
    async def test_primary_records_session_pointer_and_clears_previous(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id="session-first")

        await record_agent_invocation(
            task_id=task_id,
            step="plan",
            session_id="session-first",
            usage=TokenUsage(input=100),
            is_primary=True,
        )
        assert await get_session_id_by_task_id(task_id) == "session-first"

        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id="session-second",
            usage=TokenUsage(input=100),
            is_primary=True,
        )
        assert await get_session_id_by_task_id(task_id) == "session-second"

    @pytest.mark.asyncio
    async def test_invalidate_clears_primary_marker_but_keeps_history(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id="session-first")
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id="session-first",
            usage=TokenUsage(input=100),
            is_primary=True,
        )

        await invalidate_agent_sessions(task_id=task_id)

        history = await get_session_history(task_id=task_id)
        assert len(history) == 1
        assert history[0].input_tokens == 100


class TestAgentSessions:
    @pytest.mark.asyncio
    async def test_resumed_session_keeps_one_row(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=100))
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=200))

        assert list((await _fetch_agent_sessions(task_id)).keys()) == [session_id]

    @pytest.mark.asyncio
    async def test_only_one_primary_row_per_task(self):
        task_id = _unique_task_id()
        await record_agent_invocation(
            task_id=task_id, step="plan", session_id=_unique_session_id(), usage=TokenUsage(input=100), is_primary=True
        )
        second = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=second, usage=TokenUsage(input=100), is_primary=True
        )

        sessions = await _fetch_agent_sessions(task_id)
        primaries = [session_id for session_id, row in sessions.items() if row["is_primary"]]
        assert primaries == [second]

    @pytest.mark.asyncio
    async def test_failed_export_does_not_advance_the_cursor(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1000)
        )

        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=None)

        assert (await _fetch_agent_sessions(task_id))[session_id]["cursor_input"] == 1000

    @pytest.mark.asyncio
    async def test_origin_step_survives_a_later_fix_invocation(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=100), is_primary=True
        )

        await record_agent_invocation(task_id=task_id, step="fix", session_id=session_id, usage=TokenUsage(input=10))

        assert (await _fetch_agent_sessions(task_id))[session_id]["step"] == "fix"
        assert await get_primary_agent_session_origin_step(task_id=task_id) == "build"

    @pytest.mark.asyncio
    async def test_origin_step_is_the_step_that_created_the_primary_session(self):
        task_id = _unique_task_id()
        await record_agent_invocation(
            task_id=task_id, step="plan", session_id=_unique_session_id(), usage=TokenUsage(input=100), is_primary=True
        )

        assert await get_primary_agent_session_origin_step(task_id=task_id) == "plan"

    @pytest.mark.asyncio
    async def test_origin_step_is_none_without_a_primary_session(self):
        task_id = _unique_task_id()

        assert await get_primary_agent_session_origin_step(task_id=task_id) is None


class TestAgentAttribution:
    @pytest.mark.asyncio
    async def test_missing_attribution_does_not_clear_previous_values(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            agent="build-agent",
            model="provider/model",
        )

        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=200))

        session = (await _fetch_agent_sessions(task_id))[session_id]
        assert session["agent"] == "build-agent"
        assert session["model"] == "provider/model"

    @pytest.mark.asyncio
    async def test_review_rounds_and_models_get_distinct_rows(self):
        task_id = _unique_task_id()
        await record_agent_invocation(
            task_id=task_id,
            step="review",
            session_id=_unique_session_id(),
            usage=TokenUsage(input=100),
            agent="review-agent",
            model="provider/a",
        )
        await record_agent_invocation(
            task_id=task_id,
            step="review",
            session_id=_unique_session_id(),
            usage=TokenUsage(input=100),
            agent="review-agent",
            model="provider/b",
        )

        history = await get_session_history(task_id=task_id)
        assert sorted(row.model or "" for row in history) == ["provider/a", "provider/b"]


class TestAgentSessionPending:
    @pytest.mark.asyncio
    async def test_task_is_pending_until_an_invocation_is_recorded(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())

        assert task_id in await get_pending_session_task_ids()

        await record_agent_invocation(
            task_id=task_id, step="build", session_id=_unique_session_id(), usage=TokenUsage(input=100)
        )

        assert task_id not in await get_pending_session_task_ids()


class TestSessionHistoryKind:
    @pytest.mark.asyncio
    async def test_step_and_invocation_rows_coexist_in_order(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)

        await update_session_step(task_id=task_id, step="build")
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=100))
        await record_session_step(task_id=task_id, step="completed")

        history = await get_session_history(task_id=task_id)
        assert [row.kind for row in history] == ["invocation", "step"]
        assert history[0].task_id == task_id
        assert history[1].agent_session_id is None


class TestRecordToolUsage:
    @pytest.mark.asyncio
    async def test_failed_export_leaves_tool_rows_untouched(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            tool_usage={"bash": ToolUsage(name="bash", calls=2)},
        )

        entry = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=None, tool_usage=None
        )

        assert sum(row["calls"] for row in await _fetch_tool_usage(task_id)) == 2
        assert entry.tool_usage == []

    @pytest.mark.asyncio
    async def test_history_attaches_tool_usage_per_step(self):
        task_id = _unique_task_id()
        build_session = _unique_session_id()
        validate_session = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=build_session,
            usage=TokenUsage(input=100),
            tool_usage={"bash": ToolUsage(name="bash", calls=2)},
        )
        await record_agent_invocation(
            task_id=task_id,
            step="validate",
            session_id=validate_session,
            usage=TokenUsage(input=100),
            tool_usage={"read": ToolUsage(name="read", calls=1)},
        )
        await record_session_step(task_id=task_id, step="completed")

        history = await get_session_history(task_id=task_id)

        by_step = {row.step: row for row in history}
        assert [usage.name for usage in by_step["build"].tool_usage] == ["bash"]
        assert [usage.name for usage in by_step["validate"].tool_usage] == ["read"]
        assert by_step["completed"].tool_usage == []

    @pytest.mark.asyncio
    async def test_delete_session_removes_tool_usage(self):
        user_id = str(uuid4())
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id, user_id=user_id)
        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            tool_usage={"bash": ToolUsage(name="bash", calls=2)},
        )

        assert await delete_session(task_id=task_id, user_id=user_id) is True

        assert await _fetch_tool_usage(task_id) == []


class TestGetFeedbackLoops:
    @pytest.mark.asyncio
    async def test_counts_review_and_test_loops_in_order(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="review", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)
        await record_session_step(task_id=task_id, step="lint")
        await record_session_step(task_id=task_id, step="test")
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)

        loops = await _get_feedback_loops(task_ids=[task_id])

        assert loops[task_id] == {"review": 1, "test": 1}

    @pytest.mark.asyncio
    async def test_returns_no_entry_for_tasks_without_history(self):
        assert await _get_feedback_loops(task_ids=[]) == {}
        assert await _get_feedback_loops(task_ids=[_unique_task_id()]) == {}

    @pytest.mark.asyncio
    async def test_session_state_and_listing_carry_the_counts(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        user_id = str(uuid4())
        await upsert_pending_session(task_id=task_id, session_id=session_id, user_id=user_id)
        await record_agent_invocation(task_id=task_id, step="review", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)

        state = await get_session_state(task_id)
        rows = {row["task_id"]: row for row in await get_sessions(user_id=user_id)}

        assert state is not None
        assert state.feedback_loops == {"review": 1, "test": 0}
        assert rows[task_id]["feedback_loops"] == {"review": 1, "test": 0}


class TestIsProjectReady:
    def test_rejects_a_project_without_a_checkout(self):
        assert is_project_ready(project={"state": "active", "local_path": ""}) is False
        assert is_project_ready(project={"state": "active", "local_path": None}) is False

    def test_rejects_an_inactive_project(self):
        assert is_project_ready(project={"state": "error", "local_path": "/tmp/demo"}) is False


class TestGetSessionsHasHistory:
    @pytest.mark.asyncio
    async def test_has_history_reflects_any_history_row(self):
        user_id = str(uuid4())
        task_with_history = _unique_task_id()
        task_without_history = _unique_task_id()
        await upsert_pending_session(task_id=task_with_history, session_id=_unique_session_id(), user_id=user_id)
        await upsert_pending_session(task_id=task_without_history, session_id=_unique_session_id(), user_id=user_id)
        await record_agent_invocation(
            task_id=task_with_history,
            step="build",
            session_id=_unique_session_id(),
            usage=TokenUsage(input=100),
        )

        rows = {row["task_id"]: row for row in await get_sessions(user_id=user_id)}

        assert rows[task_with_history]["has_history"] is True
        assert rows[task_without_history]["has_history"] is False


class TestDeleteSessionCascade:
    @pytest.mark.asyncio
    async def test_delete_removes_history_and_agent_sessions(self):
        user_id = str(uuid4())
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id, user_id=user_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=100))
        await record_session_step(task_id=task_id, step="completed")

        deleted = await delete_session(task_id=task_id, user_id=user_id)

        assert deleted is True
        assert await get_session_history(task_id=task_id) == []
        assert await get_session(task_id) is None


class TestDeleteSessionWorktree:
    @pytest.mark.asyncio
    async def test_skips_removal_when_worktree_is_absent(self, tmp_path: Path):
        user_id = str(uuid4())
        task_id = _unique_task_id()
        project = await create_project(
            user_id=user_id,
            name="demo",
            repository_url="https://github.com/acme/demo.git",
            repository_owner="acme",
            repository_name="demo",
            local_path=str(tmp_path / "checkout"),
        )
        await upsert_pending_session(
            task_id=task_id,
            session_id=_unique_session_id(),
            project_id=project["id"],
            user_id=user_id,
            name="MNT-326: Drop worktree",
        )

        with (
            patch("demetra.services.vcs.git.git_worktree_exists", return_value=False),
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
        ):
            assert await delete_session(task_id=task_id, user_id=user_id) is True

        mock_remove.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_removal_failure_does_not_fail_deletion(self, tmp_path: Path):
        user_id = str(uuid4())
        task_id = _unique_task_id()
        project = await create_project(
            user_id=user_id,
            name="demo",
            repository_url="https://github.com/acme/demo.git",
            repository_owner="acme",
            repository_name="demo",
            local_path=str(tmp_path / "checkout"),
        )
        await upsert_pending_session(
            task_id=task_id,
            session_id=_unique_session_id(),
            project_id=project["id"],
            user_id=user_id,
            name="MNT-326: Drop worktree",
        )

        with (
            patch("demetra.services.vcs.git.git_worktree_exists", return_value=True),
            patch("demetra.services.vcs.git.get_worktree_path", return_value=tmp_path / "worktree"),
            patch(
                "demetra.services.vcs.git.git_worktree_remove",
                new_callable=AsyncMock,
                side_effect=RuntimeError("worktree busy"),
            ),
        ):
            assert await delete_session(task_id=task_id, user_id=user_id) is True

        assert await get_session(task_id) is None


class TestGetSessionState:
    @pytest.mark.asyncio
    async def test_returns_none_for_missing_task(self):
        result = await get_session_state("nonexistent-task")

        assert result is None

    @pytest.mark.asyncio
    async def test_scopes_by_user_id(self, db_task_id: str, db_session_id: str):
        await upsert_pending_session(
            task_id=db_task_id,
            session_id=db_session_id,
            user_id="owner-user",
            name="Owner Session",
        )

        result = await get_session_state(task_id=db_task_id, user_id="owner-user")
        assert result is not None
        assert result.step == "initial"
        assert result.name == "Owner Session"

        result = await get_session_state(task_id=db_task_id, user_id="other-user")
        assert result is None


class TestSessionStateActiveSteps:
    """Covers the concurrent agent steps carried by the session status."""

    @pytest.mark.asyncio
    async def test_the_read_snapshot_agrees_with_the_published_active_agents(self, db_task_id: str, db_session_id: str):
        await upsert_pending_session(
            task_id=db_task_id,
            session_id=db_session_id,
            user_id="owner-user",
            name="Owner Session",
        )
        await update_session_step(task_id=db_task_id, step="build")
        await update_session_active_steps(task_id=db_task_id, active_steps=["build", "tests"])

        state = await get_session_state(task_id=db_task_id)

        assert state is not None
        assert state.step == "build"
        assert state.active_steps == ["build", "tests"]

    @pytest.mark.asyncio
    async def test_the_read_snapshot_stays_user_scoped(self, db_task_id: str, db_session_id: str):
        await upsert_pending_session(
            task_id=db_task_id,
            session_id=db_session_id,
            user_id="owner-user",
            name="Owner Session",
        )
        await update_session_step(task_id=db_task_id, step="build")
        await update_session_active_steps(task_id=db_task_id, active_steps=["build", "tests"])

        assert await get_session_state(task_id=db_task_id, user_id="other-user") is None

    @pytest.mark.asyncio
    async def test_a_later_step_write_clears_the_concurrent_agents(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)
        await update_session_step(task_id=db_task_id, step="build")

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await update_session_active_steps(task_id=db_task_id, active_steps=["build", "tests"])
            await update_session_step(task_id=db_task_id, step="validate")

        published = [call.kwargs["state"] for call in mock_publish.await_args_list]
        assert len(published) == 2
        assert published[0].active_steps == ["build", "tests"]
        assert published[1].step == "validate"
        assert list(published[1].active_steps) == []

        state = await get_session_state(task_id=db_task_id)
        assert state is not None
        assert state.step == "validate"
        assert list(state.active_steps) == []


class TestUpdateSessionIsResearch:
    @pytest.mark.asyncio
    async def test_toggles_research_flag(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        found = await get_session(db_task_id)
        assert found is not None
        assert found.is_research is False

        await update_session_is_research(task_id=db_task_id, is_research=True)
        found = await get_session(db_task_id)
        assert found is not None
        assert found.is_research is True

        state = await get_session_state(db_task_id)
        assert state is not None
        assert state.is_research is True

        await update_session_is_research(task_id=db_task_id, is_research=False)
        state = await get_session_state(db_task_id)
        assert state is not None
        assert state.is_research is False


class TestSessionStatusBroadcast:
    @pytest.mark.asyncio
    async def test_step_write_broadcasts_the_committed_state(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await update_session_step(task_id=db_task_id, step="build")

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["task_id"] == db_task_id
        assert published.kwargs["state"].step == "build"

    @pytest.mark.asyncio
    async def test_step_write_survives_a_broadcast_read_failure(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        with patch(
            "demetra.services.persistence.database.get_session_state",
            new_callable=AsyncMock,
            side_effect=SQLAlchemyError("pool timeout"),
        ):
            await update_session_step(task_id=db_task_id, step="build")

        state = await get_session_state(db_task_id)
        assert state is not None
        assert state.step == "build"

    @pytest.mark.asyncio
    async def test_recording_a_step_broadcasts_the_fresh_feedback_loops(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)
        await record_session_step(task_id=db_task_id, step="review", repeat=True)

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await record_session_step(task_id=db_task_id, step="build", repeat=True)

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["state"].feedback_loops == {"review": 1, "test": 0}

    @pytest.mark.asyncio
    async def test_agent_invocation_broadcasts_the_session_state(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await record_agent_invocation(
                task_id=db_task_id,
                step="build",
                session_id=db_session_id,
                usage=TokenUsage(input=1000),
            )

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["task_id"] == db_task_id

    @pytest.mark.asyncio
    async def test_creating_a_pending_session_broadcasts_the_initial_status(self, db_task_id: str, db_session_id: str):
        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await upsert_pending_session(task_id=db_task_id, session_id=db_session_id, user_id="owner-user")

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["task_id"] == db_task_id
        assert published.kwargs["user_id"] == "owner-user"
        assert published.kwargs["state"].step == "initial"

    @pytest.mark.asyncio
    async def test_creating_a_chat_broadcasts_the_draft_status(self, tmp_path: Path):
        project = await create_project(
            user_id=str(uuid4()),
            name=f"broadcast-{uuid4().hex[:8]}",
            repository_url="https://github.com/acme/demo.git",
            repository_owner="acme",
            repository_name="demo",
            local_path=str(tmp_path / "checkout"),
        )

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            chat = await create_chat(
                user_id="owner-user",
                project_id=project["id"],
                title="Broadcast chat",
                description="Body",
            )

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["task_id"] == chat.id
        assert published.kwargs["state"].step == "draft"

    @pytest.mark.asyncio
    async def test_claiming_a_resumed_session_broadcasts_the_reset_step(self, db_task_id: str, db_session_id: str):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id, user_id="owner-user")
        await update_session_step(task_id=db_task_id, step="awaiting_input")

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            assert await claim_session_for_resume(task_id=db_task_id) is True

        mock_publish.assert_awaited_once()
        published = mock_publish.await_args
        assert published is not None
        assert published.kwargs["state"].step == "initial"


class TestSessionStateRevision:
    @pytest.mark.asyncio
    async def test_a_fresh_session_carries_a_revision(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())

        state = await get_session_state(task_id)

        assert state is not None
        assert state.revision > 0

    @pytest.mark.asyncio
    async def test_a_step_write_advances_the_revision(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)
        before = await get_session_state(db_task_id)

        await update_session_step(task_id=db_task_id, step="build")
        after = await get_session_state(db_task_id)

        assert before is not None and after is not None
        assert after.revision > before.revision

    @pytest.mark.asyncio
    async def test_a_history_row_advances_the_revision_without_a_session_write(
        self, db_task_id: str, db_session_id: str
    ):
        await create_session(db_task_id, db_session_id)
        before = await get_session_state(db_task_id)

        await record_session_step(task_id=db_task_id, step="review", repeat=True)
        after = await get_session_state(db_task_id)

        assert before is not None and after is not None
        assert after.revision > before.revision


class TestSessionLabelsColumn:
    """Covers the session-scoped flow verdict stored in ``sessions.labels``."""

    @pytest.mark.asyncio
    async def test_a_new_session_starts_unlabelled(self, db_task_id: str, db_session_id: str):
        created = await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)

        session = await get_session(task_id=db_task_id)

        assert created.labels == []
        assert session is not None
        assert session.labels == []

    @pytest.mark.asyncio
    async def test_the_labels_column_is_jsonb(self):
        async with get_connection() as connection:
            result = await connection.execute(
                text(
                    """
                    SELECT data_type
                      FROM information_schema.columns
                     WHERE table_name = 'sessions' AND column_name = 'labels'
                    """
                )
            )
            row = result.fetchone()

        assert row is not None
        assert row.data_type == "jsonb"


class TestUpdateSessionLabels:
    """Covers persisting and publishing the FastTrack/FullFlow verdict."""

    @pytest.mark.asyncio
    async def test_writes_the_labels_and_publishes_the_new_status(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_publish:
            await update_session_labels(task_id=db_task_id, labels=["FastTrack"])

        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]

        state = await get_session_state(db_task_id)
        assert state is not None
        assert state.labels == ["FastTrack"]

        mock_publish.assert_awaited_once()
        assert mock_publish.await_args is not None
        published = mock_publish.await_args.kwargs["state"]
        assert isinstance(published, SessionState)
        assert published.labels == ["FastTrack"]

    @pytest.mark.asyncio
    async def test_a_repeated_write_does_not_duplicate_the_labels(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        with patch("demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock):
            await update_session_labels(task_id=db_task_id, labels=["FastTrack"])
            await update_session_labels(task_id=db_task_id, labels=["FastTrack"])

        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]

    @pytest.mark.asyncio
    async def test_an_unknown_task_never_raises(self):
        with patch("demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock):
            result = await update_session_labels(task_id=_unique_task_id(), labels=["FastTrack"])

        assert not result


class TestSessionLabelsLifecycle:
    """Covers the verdict surviving every lifecycle write of a re-picked session."""

    @pytest.mark.asyncio
    async def test_the_verdict_survives_every_lifecycle_write(self, db_task_id: str, db_session_id: str):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        await update_session_labels(task_id=db_task_id, labels=["FastTrack"])

        repicked = await upsert_pending_session(task_id=db_task_id, session_id=db_session_id, name="MNT-1: Re-pick")
        assert repicked.labels == ["FastTrack"]
        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]

        planned = await save_session(task_id=db_task_id, build_plan="build plan")
        assert planned.labels == ["FastTrack"]
        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]

        await update_session_step(task_id=db_task_id, step="build")
        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]

        await update_session_active_steps(task_id=db_task_id, active_steps=["build"])
        session = await get_session(task_id=db_task_id)
        assert session is not None
        assert session.labels == ["FastTrack"]


class TestSessionIdNormalization:
    async def _fetch_raw_session_id(self, task_id: str) -> str | None:
        async with get_connection() as connection:
            result = await connection.execute(
                text("SELECT session_id FROM sessions WHERE task_id = :task_id"), {"task_id": task_id}
            )
            return result.scalar_one()

    @pytest.mark.asyncio
    async def test_upsert_pending_session_stores_null_for_empty_id(self):
        task_id = _unique_task_id()

        session = await upsert_pending_session(task_id=task_id, session_id="")

        assert session.session_id is None
        assert await self._fetch_raw_session_id(task_id) is None

    @pytest.mark.asyncio
    async def test_save_session_stores_null_for_empty_id(self):
        task_id = _unique_task_id()

        session = await save_session(task_id=task_id, build_plan="plan", session_id="")

        assert session.session_id is None
        assert await self._fetch_raw_session_id(task_id) is None
