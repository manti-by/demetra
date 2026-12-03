from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.models import ModelPrice, TokenUsage, ToolUsage
from demetra.services.persistence.database import (
    _get_feedback_loops,
    claim_session_for_resume,
    create_chat,
    create_project,
    create_session,
    delete_session,
    get_connection,
    get_exhausted_session_task_ids,
    get_pending_session_task_ids,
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
    update_session_is_research,
    update_session_step,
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

    @pytest.mark.asyncio
    async def test_upsert_preserves_the_marker(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await mark_attempts_exhausted(task_id=task_id)

        await upsert_pending_session(task_id=task_id, session_id=None)

        assert await get_exhausted_session_task_ids(task_ids=[task_id]) == {task_id}


class TestReviewAttempts:
    @pytest.mark.asyncio
    async def test_increment_counts_applied_review_rounds(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())

        assert await increment_review_attempts(task_id=task_id) == 1
        assert await increment_review_attempts(task_id=task_id) == 2

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.review_attempts == 2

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

    @pytest.mark.asyncio
    async def test_reset_run_attempts_also_resets_the_review_budget(self):
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id())
        await increment_review_attempts(task_id=task_id)

        await reset_run_attempts(task_id=task_id)

        session = await get_session(task_id=task_id)
        assert session is not None
        assert session.review_attempts == 0


class TestRecordSessionStep:
    @pytest.mark.asyncio
    async def test_records_a_step_row_without_tokens(self):
        task_id = _unique_task_id()

        entry = await record_session_step(task_id=task_id, step="completed")

        assert entry.kind == "step"
        assert entry.session_id is None
        assert entry.length is None
        history = await get_session_history(task_id=task_id)
        assert [row.kind for row in history] == ["step"]
        assert history[0].step == "completed"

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
    async def test_records_failure_message_on_insert(self):
        task_id = _unique_task_id()

        await record_session_step(task_id=task_id, step="failed", message="Plan agent failed (exit 1): quota exceeded")

        history = await get_session_history(task_id=task_id)
        assert len(history) == 1
        assert history[0].message == "Plan agent failed (exit 1): quota exceeded"

    @pytest.mark.asyncio
    async def test_failure_message_overwrites_existing_row(self):
        task_id = _unique_task_id()

        first = await record_session_step(task_id=task_id, step="failed")
        second = await record_session_step(task_id=task_id, step="failed", message="Build failed: tests did not pass")

        assert first.id == second.id
        history = await get_session_history(task_id=task_id)
        assert len(history) == 1
        assert history[0].message == "Build failed: tests did not pass"

    @pytest.mark.asyncio
    async def test_none_message_keeps_existing_failure_message(self):
        task_id = _unique_task_id()

        await record_session_step(task_id=task_id, step="failed", message="Build failed: tests did not pass")
        await record_session_step(task_id=task_id, step="failed")

        history = await get_session_history(task_id=task_id)
        assert history[0].message == "Build failed: tests did not pass"


class TestRecordLLMCall:
    @pytest.mark.asyncio
    async def test_records_an_llm_call_row_with_usage(self):
        task_id = _unique_task_id()

        entry = await record_llm_call(
            task_id=task_id,
            step="summarize_plan",
            model="openai/gpt-oss-120b",
            usage=TokenUsage(input=300, output=100, reasoning=20, cache_read=50),
        )

        assert entry.kind == "llm_call"
        assert entry.session_id is None
        assert entry.agent_session_id is None
        assert entry.agent == "openrouter"
        assert entry.step == "summarize_plan"
        assert entry.model == "openai/gpt-oss-120b"
        assert entry.length == 470
        history = await get_session_history(task_id=task_id)
        assert [row.kind for row in history] == ["llm_call"]
        assert history[0].input_tokens == 300
        assert history[0].output_tokens == 100
        assert history[0].reasoning_tokens == 20
        assert history[0].cache_read_tokens == 50
        assert history[0].cache_write_tokens == 0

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
    async def test_records_a_call_without_usage_or_message(self):
        task_id = _unique_task_id()

        entry = await record_llm_call(task_id=task_id, step="summarize_review")

        assert entry.length is None
        history = await get_session_history(task_id=task_id)
        assert history[0].input_tokens is None
        assert history[0].message is None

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
    async def test_first_invocation_records_full_cumulative_as_delta(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=1000, output=500, cache_read=200),
            agent="build",
            model="provider/model",
        )

        assert entry.kind == "invocation"
        assert entry.agent_session_id is not None
        assert entry.input_tokens == 1000
        assert entry.output_tokens == 500
        assert entry.cache_read_tokens == 200
        assert entry.length == 1700
        assert entry.agent == "build"
        assert entry.model == "provider/model"

    @pytest.mark.asyncio
    async def test_second_invocation_gets_its_own_delta_row(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1000)
        )

        entry = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1500)
        )

        assert entry.input_tokens == 500
        history = await get_session_history(task_id=task_id)
        assert [(row.step, row.input_tokens) for row in history] == [("build", 1000), ("build", 500)]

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
    async def test_failed_export_keeps_cursor_and_records_empty_row(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1000)
        )

        failed = await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=None)
        assert failed.input_tokens is None

        entry = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1200)
        )
        assert entry.input_tokens == 200
        history = await get_session_history(task_id=task_id)
        assert [row.input_tokens for row in history] == [1000, None, 200]

    @pytest.mark.asyncio
    async def test_fork_restarts_cursor_from_parent_session(self):
        task_id = _unique_task_id()
        parent_session_id = _unique_session_id()
        fork_session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="plan", session_id=parent_session_id, usage=TokenUsage(input=5000)
        )

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=fork_session_id,
            usage=TokenUsage(input=1000),
            fork_of=parent_session_id,
        )

        assert entry.input_tokens == 1000

    @pytest.mark.asyncio
    async def test_same_session_distinct_steps_get_distinct_rows(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        await record_agent_invocation(task_id=task_id, step="plan", session_id=session_id, usage=TokenUsage(input=100))
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=150))

        history = await get_session_history(task_id=task_id)
        assert [(row.step, row.input_tokens) for row in history] == [("plan", 100), ("build", 50)]

    @pytest.mark.asyncio
    async def test_resumed_session_iterations_keep_their_timeline_slots(self):
        task_id = _unique_task_id()
        build_session = _unique_session_id()
        validate_session = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=build_session, usage=TokenUsage(input=1000)
        )
        await record_agent_invocation(
            task_id=task_id, step="validate", session_id=validate_session, usage=TokenUsage(input=100)
        )
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=build_session, usage=TokenUsage(input=1500)
        )

        history = await get_session_history(task_id=task_id)

        assert [(row.step, row.input_tokens) for row in history] == [
            ("build", 1000),
            ("validate", 100),
            ("build", 500),
        ]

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
    async def test_rate_decrease_still_charges_the_added_tokens(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        expensive = ModelPrice(provider="deepseek", source="test", input=2.0, output=2.0)
        cheap = ModelPrice(provider="deepseek", source="test", input=1.0, output=1.0)

        await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=1_000_000),
            cost=2.0,
            rate_card=expensive,
        )
        second = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=2_000_000),
            cost=2.0,
            rate_card=cheap,
        )

        assert second.cost == pytest.approx(1.0)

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
    async def test_cursor_advances_across_invocations(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1000, output=200)
        )

        entry = await record_agent_invocation(
            task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=1500, output=300)
        )

        assert entry.input_tokens == 500
        assert entry.output_tokens == 100
        sessions = await _fetch_agent_sessions(task_id)
        assert sessions[session_id]["cursor_input"] == 1500
        assert sessions[session_id]["cursor_output"] == 300

    @pytest.mark.asyncio
    async def test_resumed_session_keeps_one_row(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=100))
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id, usage=TokenUsage(input=200))

        assert list((await _fetch_agent_sessions(task_id)).keys()) == [session_id]

    @pytest.mark.asyncio
    async def test_fork_records_lineage_without_seeding_cursor(self):
        task_id = _unique_task_id()
        parent_session_id = _unique_session_id()
        fork_session_id = _unique_session_id()
        await record_agent_invocation(
            task_id=task_id, step="plan", session_id=parent_session_id, usage=TokenUsage(input=5000)
        )

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=fork_session_id,
            usage=TokenUsage(input=1000),
            fork_of=parent_session_id,
        )

        assert entry.input_tokens == 1000
        sessions = await _fetch_agent_sessions(task_id)
        assert sessions[fork_session_id]["fork_of"] == parent_session_id
        assert sessions[fork_session_id]["cursor_input"] == 1000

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


class TestAgentAttribution:
    @pytest.mark.asyncio
    async def test_agent_and_serialized_model_persisted(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        entry = await record_agent_invocation(
            task_id=task_id,
            step="review",
            session_id=session_id,
            usage=TokenUsage(input=100),
            agent="review-agent",
            model="anthropic/claude-sonnet-4#thinking",
        )

        assert entry.agent == "review-agent"
        assert entry.model == "anthropic/claude-sonnet-4#thinking"
        session = (await _fetch_agent_sessions(task_id))[session_id]
        assert session["agent"] == "review-agent"
        assert session["model"] == "anthropic/claude-sonnet-4#thinking"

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
    async def test_first_invocation_inserts_per_tool_rows(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            tool_usage={
                "bash": ToolUsage(name="bash", calls=3, succeeded=2, failed=1, duration_ms=70),
                "read": ToolUsage(name="read", calls=1, succeeded=1, duration_ms=5),
            },
        )

        rows = await _fetch_tool_usage(task_id)
        by_name = {row["tool_name"]: row for row in rows}
        assert by_name["bash"]["step"] == "build"
        assert by_name["bash"]["calls"] == 3
        assert by_name["bash"]["succeeded"] == 2
        assert by_name["bash"]["failed"] == 1
        assert by_name["bash"]["duration_ms"] == 70
        assert by_name["read"]["calls"] == 1
        assert {usage.name: usage.calls for usage in entry.tool_usage} == {"bash": 3, "read": 1}

    @pytest.mark.asyncio
    async def test_mcp_tool_names_round_trip(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        entry = await record_agent_invocation(
            task_id=task_id,
            step="plan",
            session_id=session_id,
            usage=TokenUsage(input=100),
            tool_usage={
                "execute": ToolUsage(name="execute", calls=1, succeeded=1, duration_ms=20),
                "WI.wiki_search": ToolUsage(name="WI.wiki_search", calls=2, succeeded=2),
                "WI.wiki_list_pages": ToolUsage(name="WI.wiki_list_pages", calls=1, succeeded=1),
            },
        )

        by_name = {row["tool_name"]: row for row in await _fetch_tool_usage(task_id)}
        assert by_name["WI.wiki_search"]["calls"] == 2
        assert by_name["WI.wiki_list_pages"]["succeeded"] == 1
        assert {usage.name: usage.calls for usage in entry.tool_usage} == {
            "execute": 1,
            "WI.wiki_search": 2,
            "WI.wiki_list_pages": 1,
        }

    @pytest.mark.asyncio
    async def test_second_invocation_gets_its_own_tool_rows(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        first = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=100),
            tool_usage={"bash": ToolUsage(name="bash", calls=2, succeeded=2, duration_ms=20)},
        )

        entry = await record_agent_invocation(
            task_id=task_id,
            step="build",
            session_id=session_id,
            usage=TokenUsage(input=200),
            tool_usage={"bash": ToolUsage(name="bash", calls=3, succeeded=1, failed=2, duration_ms=45)},
        )

        rows = await _fetch_tool_usage(task_id)
        assert {(row["history_id"], row["calls"]) for row in rows} == {(first.id, 2), (entry.id, 3)}
        assert entry.tool_usage == [ToolUsage(name="bash", calls=3, succeeded=1, failed=2, duration_ms=45)]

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
    async def test_collapses_repeated_review_and_build_rows(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="review", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="review", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)

        loops = await _get_feedback_loops(task_ids=[task_id])

        assert loops[task_id] == {"review": 1, "test": 0}

    @pytest.mark.asyncio
    async def test_counts_each_repeated_test_loop(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)
        await record_session_step(task_id=task_id, step="lint", repeat=True)
        await record_session_step(task_id=task_id, step="test", repeat=True)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)
        await record_session_step(task_id=task_id, step="lint", repeat=True)
        await record_session_step(task_id=task_id, step="test", repeat=True)
        await record_agent_invocation(task_id=task_id, step="build", session_id=session_id)

        loops = await _get_feedback_loops(task_ids=[task_id])

        assert loops[task_id] == {"review": 0, "test": 2}

    @pytest.mark.asyncio
    async def test_counts_the_transition_recorded_when_the_build_starts(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()
        await upsert_pending_session(task_id=task_id, session_id=session_id)
        await record_agent_invocation(task_id=task_id, step="review", session_id=session_id)
        # The build-step row is recorded at build start, before the agent can fail.
        await record_session_step(task_id=task_id, step="build", repeat=True)

        loops = await _get_feedback_loops(task_ids=[task_id])

        assert loops[task_id] == {"review": 1, "test": 0}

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
    def test_accepts_an_active_project_with_a_checkout(self):
        assert is_project_ready(project={"state": "active", "local_path": "/tmp/demo"}) is True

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
    async def test_removes_existing_worktree_with_force(self, tmp_path: Path):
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
            kind="chat",
        )
        worktree_path = tmp_path / "worktrees" / "acme" / "demo" / "mnt-326-drop-worktree"

        with (
            patch("demetra.services.vcs.git.git_worktree_exists", return_value=True) as mock_exists,
            patch("demetra.services.vcs.git.get_worktree_path", return_value=worktree_path) as mock_path,
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
        ):
            assert await delete_session(task_id=task_id, user_id=user_id) is True

        assert await get_session(task_id) is None
        mock_exists.assert_called_once()
        mock_path.assert_called_once()
        assert mock_path.call_args.kwargs["branch_name"] == "mnt-326-drop-worktree"
        mock_remove.assert_awaited_once_with(
            target_path=tmp_path / "checkout",
            worktree_path=worktree_path,
            force=True,
            project_id=project["id"],
        )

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
    async def test_skips_removal_without_a_project(self):
        user_id = str(uuid4())
        task_id = _unique_task_id()
        await upsert_pending_session(task_id=task_id, session_id=_unique_session_id(), user_id=user_id)

        with patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove:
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
    async def test_returns_step_name_and_research_flag(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)

        result = await get_session_state(db_task_id)
        assert result is not None
        assert result.step == "initial"
        assert result.name == ""
        assert result.is_research is False

        await update_session_step(task_id=db_task_id, step="build")
        result = await get_session_state(db_task_id)
        assert result is not None
        assert result.step == "build"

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

    @pytest.mark.asyncio
    async def test_upsert_pending_session_returns_stored_research_flag(self, db_task_id: str, db_session_id: str):
        await create_session(db_task_id, db_session_id)
        await update_session_is_research(task_id=db_task_id, is_research=True)

        session = await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)

        assert session.is_research is True
        assert session.step == "initial"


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
    async def test_creating_a_chat_broadcasts_the_initial_status(self, tmp_path: Path):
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
        assert published.kwargs["state"].step == "initial"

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

    @pytest.mark.asyncio
    async def test_real_session_id_still_round_trips(self):
        task_id = _unique_task_id()
        session_id = _unique_session_id()

        session = await save_session(task_id=task_id, build_plan="plan", session_id=session_id)

        assert session.session_id == session_id
        assert await self._fetch_raw_session_id(task_id) == session_id
