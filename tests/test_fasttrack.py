import importlib
import os
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from demetra.library.constants import FASTTRACK_LABEL, FULLFLOW_LABEL
from demetra.library.exceptions import FastTrackError, LinearError
from demetra.library.models import Chat, Context, LinearTask, Project, Session, SessionEnvironment, StepType
from demetra.services.linear.labels import _TEAM_LABELS
from demetra.services.llm.openrouter import decide_fasttrack
from demetra.services.persistence.database import get_session, get_session_history, upsert_pending_session
from demetra.settings import LINEAR as LINEAR_SETTINGS
from demetra.workflows.fasttrack import resolve_fasttrack


DEFAULT_DECIDER_MODEL = "openai/gpt-oss-20b"

FASTTRACK_LABEL_ID = "label-fasttrack"

FULLFLOW_LABEL_ID = "label-fullflow"

GENERAL_MODEL = "vendor/general-model"


def _project() -> Project:
    return Project(
        id=str(uuid4()),
        user_id=str(uuid4()),
        linear_project_id=str(uuid4()),
        name="demetra",
        state="active",
        repository_url="https://github.com/test/demetra",
        repository_name="demetra",
        repository_owner="test",
        local_path=Path("/tmp/demetra"),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
    )


def _session(*, task_id: str, labels: list[str] | None = None, step: StepType = "initial", **kwargs) -> Session:
    return Session(
        task_id=task_id,
        build_plan=kwargs.pop("build_plan", ""),
        posted_to_linear=False,
        step=step,
        labels=list(labels or []),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
        **kwargs,
    )


def _linear_context(
    *,
    labels: list[str] | None = None,
    step: StepType = "initial",
    session: Session | None = None,
    task_id: str | None = None,
    **session_kwargs,
) -> Context:
    task = LinearTask(
        id=task_id or str(uuid4()),
        identifier="MNT-343",
        title="Jev and FastTrack",
        description="Decide the session flow before the workflow runs",
        priority=1,
        created_at=datetime.now().isoformat(),
    )
    return Context(
        project=_project(),
        auto_mode=True,
        task=task,
        branch_name="feature/mnt-343-jev-and-fasttrack",
        worktree_path=Path("/tmp/worktree"),
        session=session or _session(task_id=task.id, labels=labels, step=step, **session_kwargs),
    )


def _chat_context(*, labels: list[str] | None = None, step: StepType = "initial") -> Context:
    chat = Chat(id="CH-1", identifier="CH-1", title="Add auth", description="Implement password login")
    return Context(
        project=_project(),
        auto_mode=True,
        task=chat,
        branch_name="feature/chat",
        worktree_path=Path("/tmp/worktree"),
        session=_session(task_id=chat.id, labels=labels, step=step),
        chat=chat,
    )


def _answer(content: str):
    return RunnableLambda(lambda _prompt: AIMessage(content=content))


@pytest.fixture(autouse=True)
def mock_publish():
    with patch("demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock):
        yield


@pytest.fixture(autouse=True)
def configured_linear_labels():
    _TEAM_LABELS.clear()
    with patch.dict(
        LINEAR_SETTINGS,
        {"fasttrack_label_id": FASTTRACK_LABEL_ID, "fullflow_label_id": FULLFLOW_LABEL_ID},
    ):
        yield


@pytest.fixture
def mock_decider():
    with patch("demetra.workflows.fasttrack.decide_fasttrack", new_callable=AsyncMock) as m:
        yield m


@pytest.fixture
def mock_linear_graphql_request():
    with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as m:
        m.return_value = {"data": {"issueUpdate": {"success": True}}}
        yield m


def _label_calls(mock_linear_graphql_request) -> list[dict]:
    calls = []
    for call in mock_linear_graphql_request.await_args_list:
        variables = call.kwargs.get("variables") or {}
        payload = variables.get("input") or {}
        if any(key in payload for key in ("labelIds", "addedLabelIds", "removedLabelIds")):
            calls.append(variables)
    return calls


class TestFastTrackDeciderSkips:
    """Covers the sessions that must never pay for the decider again."""

    @pytest.mark.asyncio
    async def test_a_session_already_labelled_fasttrack_keeps_its_flow(self, mock_decider, mock_linear_graphql_request):
        context = _linear_context(labels=[FASTTRACK_LABEL])

        result = await resolve_fasttrack(context)

        assert result is True
        mock_decider.assert_not_awaited()
        mock_linear_graphql_request.assert_not_awaited()
        assert context.session is not None
        assert context.session.labels == [FASTTRACK_LABEL]

    @pytest.mark.asyncio
    async def test_a_session_already_labelled_fullflow_keeps_its_flow(self, mock_decider, mock_linear_graphql_request):
        context = _linear_context(labels=[FULLFLOW_LABEL])

        result = await resolve_fasttrack(context)

        assert result is False
        mock_decider.assert_not_awaited()
        mock_linear_graphql_request.assert_not_awaited()
        assert context.session is not None
        assert context.session.labels == [FULLFLOW_LABEL]

    @pytest.mark.asyncio
    async def test_a_session_with_a_test_plan_is_never_flipped_to_fasttrack(
        self, mock_decider, mock_linear_graphql_request
    ):
        context = _linear_context(step="build", labels=[], test_plan="## Test Plan\n- case")

        result = await resolve_fasttrack(context)

        assert result is False
        mock_decider.assert_not_awaited()
        mock_linear_graphql_request.assert_not_awaited()
        assert context.session is not None
        assert context.session.labels == []

    @pytest.mark.parametrize(
        "step",
        [
            "build",
            "validate",
            "review",
            "lint",
            "test",
            "test_plan",
            "tests",
            "fix",
            "wiki",
            "push",
            "completed",
            "merged",
            "failed",
        ],
    )
    @pytest.mark.asyncio
    async def test_a_session_past_the_plan_step_keeps_its_flow(self, step, mock_decider, mock_linear_graphql_request):
        context = _linear_context(step=step, labels=[])

        result = await resolve_fasttrack(context)

        assert result is False
        mock_decider.assert_not_awaited()
        mock_linear_graphql_request.assert_not_awaited()
        assert context.session is not None
        assert context.session.labels == []

    @pytest.mark.asyncio
    async def test_a_session_with_a_build_plan_is_never_flipped(self, mock_decider, mock_linear_graphql_request):
        context = _linear_context(step="plan", labels=[], build_plan="build plan")

        result = await resolve_fasttrack(context)

        assert result is False
        mock_decider.assert_not_awaited()
        mock_linear_graphql_request.assert_not_awaited()
        assert context.session is not None
        assert context.session.labels == []


class TestFastTrackDeciderRuns:
    """Covers deciding and persisting the flow of an undecided session."""

    @pytest.fixture
    def session_task(self, db_task_id: str, db_session_id: str):
        async def _seed(labels: list[str] | None = None) -> Session:
            await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
            session = await get_session(task_id=db_task_id)
            assert session is not None
            session.labels = list(labels or [])
            return session

        return _seed

    @pytest.mark.asyncio
    async def test_a_small_change_is_recorded_on_the_session_and_the_ticket(
        self, db_task_id, session_task, mock_decider, mock_linear_graphql_request
    ):
        session = await session_task()
        context = _linear_context(session=session, task_id=db_task_id)
        mock_decider.return_value = True

        result = await resolve_fasttrack(context)

        assert result is True
        mock_decider.assert_awaited_once()
        decider_kwargs = mock_decider.await_args.kwargs
        assert decider_kwargs["task_text"] == context.task.text
        assert context.task.title in decider_kwargs["task_text"]
        assert context.task.description in decider_kwargs["task_text"]

        persisted = await get_session(task_id=db_task_id)
        assert persisted is not None
        assert FASTTRACK_LABEL in persisted.labels
        assert FULLFLOW_LABEL not in persisted.labels

        label_calls = _label_calls(mock_linear_graphql_request)
        assert len(label_calls) == 1
        issued = label_calls[0]
        assert issued["id"] == db_task_id
        assert issued["input"]["addedLabelIds"] == [FASTTRACK_LABEL_ID]

    @pytest.mark.asyncio
    async def test_a_full_flow_verdict_is_recorded_without_the_fasttrack_label(
        self, db_task_id, session_task, mock_decider, mock_linear_graphql_request
    ):
        session = await session_task()
        context = _linear_context(session=session, task_id=db_task_id)
        mock_decider.return_value = False

        result = await resolve_fasttrack(context)

        assert result is False
        persisted = await get_session(task_id=db_task_id)
        assert persisted is not None
        assert FULLFLOW_LABEL in persisted.labels
        assert FASTTRACK_LABEL not in persisted.labels

        issued = mock_linear_graphql_request.await_args.kwargs["variables"]
        assert issued["id"] == db_task_id
        assert issued["input"]["addedLabelIds"] == [FULLFLOW_LABEL_ID]


class TestFastTrackDeciderModel:
    """Covers the dedicated decider model, its default and its override."""

    @pytest.fixture(autouse=True)
    def default_decider_model(self):
        """Rebuild settings with ``OPENROUTER_DECIDER_MODEL`` unset.

        The tests assert the settings default, so an ambient decider model in
        the process environment must not leak into them.
        """
        import demetra.settings as settings_module

        saved = os.environ.pop("OPENROUTER_DECIDER_MODEL", None)
        importlib.reload(settings_module)
        try:
            yield
        finally:
            if saved is not None:
                os.environ["OPENROUTER_DECIDER_MODEL"] = saved
            importlib.reload(settings_module)

    @staticmethod
    async def _decide_with(environment: SessionEnvironment) -> dict:
        seen: list[dict] = []

        async def fake_build_llm(**kwargs):
            seen.append(kwargs)
            return _answer("FastTrack")

        with patch("demetra.services.llm.openrouter.build_llm", side_effect=fake_build_llm):
            await decide_fasttrack(task_text="A tiny change", task_id=None, environment=environment)

        assert len(seen) == 1
        return seen[0]

    @pytest.mark.asyncio
    async def test_the_default_call_uses_the_decider_model(self):
        built = await self._decide_with(SessionEnvironment(project_environment={}, user_environment={}))

        assert built["model"] == DEFAULT_DECIDER_MODEL
        assert built["model"] != GENERAL_MODEL

    @pytest.mark.asyncio
    async def test_a_configured_decider_model_overrides_the_default(self):
        environment = SessionEnvironment(
            project_environment={},
            user_environment={
                "OPENROUTER_DECIDER_MODEL": "vendor/other-decider",
                "OPENROUTER_MODEL": GENERAL_MODEL,
            },
        )

        built = await self._decide_with(environment)

        assert built["model"] == "vendor/other-decider"
        assert built["model"] != GENERAL_MODEL

    @pytest.mark.asyncio
    async def test_the_decision_is_recorded_with_the_decider_model(self, db_task_id: str):
        async def fake_build_llm(**kwargs):
            return _answer("FastTrack")

        with patch("demetra.services.llm.openrouter.build_llm", side_effect=fake_build_llm):
            await decide_fasttrack(
                task_text="A tiny change",
                task_id=db_task_id,
                environment=SessionEnvironment(project_environment={}, user_environment={}),
            )

        rows = await get_session_history(task_id=db_task_id)
        recorded = [row for row in rows if row.step == "decide_fasttrack"]

        assert len(recorded) == 1
        assert recorded[0].model == DEFAULT_DECIDER_MODEL


class TestFastTrackDeciderFailure:
    """Covers a decider outage never aborting the workflow or skipping tests."""

    @pytest.mark.asyncio
    async def test_a_failing_decider_runs_the_full_flow_without_a_verdict(
        self, mock_decider, mock_linear_graphql_request
    ):
        context = _linear_context()
        mock_decider.side_effect = FastTrackError("provider down")

        result = await resolve_fasttrack(context)

        assert result is False
        assert context.session is not None
        assert FASTTRACK_LABEL not in context.session.labels
        mock_linear_graphql_request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_provider_error_inside_the_decider_runs_the_full_flow(self, mock_linear_graphql_request):
        async def failing_build_llm(**kwargs):
            raise RuntimeError("provider down")

        context = _linear_context()

        with patch("demetra.services.llm.openrouter.build_llm", side_effect=failing_build_llm):
            result = await resolve_fasttrack(context)

        assert result is False
        assert context.session is not None
        assert FASTTRACK_LABEL not in context.session.labels

    @pytest.mark.asyncio
    async def test_an_unparsable_answer_runs_the_full_flow(self, mock_linear_graphql_request):
        async def empty_build_llm(**kwargs):
            return _answer("")

        context = _linear_context()

        with patch("demetra.services.llm.openrouter.build_llm", side_effect=empty_build_llm):
            result = await resolve_fasttrack(context)

        assert result is False
        assert context.session is not None
        assert FASTTRACK_LABEL not in context.session.labels

    @pytest.mark.asyncio
    async def test_a_failing_ticket_label_sync_keeps_the_verdict(
        self, db_task_id, db_session_id, mock_decider, mock_linear_graphql_request
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        session = await get_session(task_id=db_task_id)
        context = _linear_context(session=session, task_id=db_task_id)
        mock_decider.return_value = True
        mock_linear_graphql_request.side_effect = LinearError("Linear is down")

        result = await resolve_fasttrack(context)

        assert result is True
        persisted = await get_session(task_id=db_task_id)
        assert persisted is not None
        assert FASTTRACK_LABEL in persisted.labels

    @pytest.mark.asyncio
    async def test_a_rejected_ticket_label_update_keeps_the_verdict(
        self, db_task_id, db_session_id, mock_decider, mock_linear_graphql_request
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        session = await get_session(task_id=db_task_id)
        context = _linear_context(session=session, task_id=db_task_id)
        mock_decider.return_value = True
        mock_linear_graphql_request.return_value = {"errors": [{"message": "label not found"}]}

        result = await resolve_fasttrack(context)

        assert result is True
        persisted = await get_session(task_id=db_task_id)
        assert persisted is not None
        assert FASTTRACK_LABEL in persisted.labels


class TestFastTrackChatTask:
    """Covers a chat session keeping the verdict on the session only."""

    @pytest.mark.asyncio
    async def test_a_chat_skips_the_ticket_label_sync(self, mock_decider, mock_linear_graphql_request):
        context = _chat_context()
        mock_decider.return_value = True

        result = await resolve_fasttrack(context)

        assert result is True
        assert context.session is not None
        assert FASTTRACK_LABEL in context.session.labels
        mock_linear_graphql_request.assert_not_awaited()


class TestFastTrackTicketLabels:
    """Covers the ticket sync keeping the issue's other labels."""

    @pytest.mark.asyncio
    async def test_syncing_the_verdict_never_drops_an_existing_label(self, mock_decider, mock_linear_graphql_request):
        context = _linear_context()
        mock_decider.return_value = True
        existing_label_ids = {"label-feature", "label-backend"}

        await resolve_fasttrack(context)

        label_calls = _label_calls(mock_linear_graphql_request)
        assert label_calls
        resulting = set(existing_label_ids)
        for variables in label_calls:
            payload = variables["input"]
            if "labelIds" in payload:
                resulting = set(payload["labelIds"])
            resulting |= set(payload.get("addedLabelIds") or [])
            resulting -= set(payload.get("removedLabelIds") or [])
        assert resulting == {*existing_label_ids, FASTTRACK_LABEL_ID}
        removed = [label_id for v in label_calls for label_id in (v["input"].get("removedLabelIds") or [])]
        assert set(removed) & existing_label_ids == set()
