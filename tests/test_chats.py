import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from demetra.app import app
from demetra.library.models import (
    Chat,
    Context,
    LinearTask,
    Project,
    Session,
    SessionState,
)
from demetra.services.chat import (
    build_chat_task,
    get_chat_task,
    is_chat_task,
    record_chat_message,
    record_chat_status,
    resolve_task_by_id,
)
from demetra.services.daemons.watcher import run_workflow
from demetra.services.persistence.database import (
    chat_task_id,
    claim_session_for_rerun,
    claim_session_for_resume,
    claim_session_for_run,
    clear_session_build_plan,
    create_chat,
    create_project,
    delete_project,
    delete_session,
    get_chat,
    get_chat_by_task_id,
    get_connection,
    get_session,
    get_session_history,
    get_session_state,
    get_sessions,
    list_chat_messages,
    list_chats,
    mark_messages_added_to_context,
    mark_session_posted,
    post_chat_answer,
    post_chat_message,
    save_session,
    update_chat,
    update_session_active_steps,
    update_session_labels,
    update_session_step,
)
from demetra.settings import DATABASE
from demetra.workflows.cleanup import cleanup_workflow
from demetra.workflows.notifications import notify_message, notify_status
from demetra.workflows.research import is_research_task, run_research_step


TEST_USER_ID = "test_user_id"


def _sync_engine():
    url = (
        f"postgresql+psycopg://{DATABASE['user']}:{DATABASE['password']}"
        f"@{DATABASE['host']}:{DATABASE['port']}/{DATABASE['name']}"
    )
    return create_engine(url)


def _ensure_test_user(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (id, github_id, email, role, created_at)
                VALUES (:id, :github_id, :email, 'admin', :created_at)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": TEST_USER_ID,
                "github_id": "chat-test-github-id",
                "email": "chat-test@example.com",
                "created_at": datetime.now(),
            },
        )


async def _create_project(name: str, state: str = "active") -> dict:
    return await create_project(
        user_id=TEST_USER_ID,
        name=name,
        repository_url=f"https://github.com/owner/{name}",
        repository_owner="owner",
        repository_name=name,
        local_path=f"/tmp/{name}",
        state=state,
    )


@pytest.fixture(autouse=True)
def clean_chat_rows(setup_test_db):
    engine = _sync_engine()
    _ensure_test_user(engine)
    yield
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM sessions WHERE task_id LIKE 'CH-%'"))
        connection.execute(text("DELETE FROM projects WHERE user_id = :user_id"), {"user_id": TEST_USER_ID})
    engine.dispose()


@pytest_asyncio.fixture
async def project() -> dict:
    return await _create_project(name=f"chat-project-{uuid4().hex[:8]}")


@pytest_asyncio.fixture
async def chat(project: dict) -> Chat:
    return await create_chat(
        user_id=TEST_USER_ID,
        project_id=project["id"],
        title="Add authentication",
        description="Implement password login",
        tags=["Backend"],
    )


def _project_model(project: dict) -> Project:
    return Project(
        id=project["id"],
        user_id=TEST_USER_ID,
        linear_project_id=None,
        name=project["name"],
        state=project["state"],
        repository_url=project["repository_url"],
        repository_name=project["repository_name"],
        repository_owner=project["repository_owner"],
        local_path=Path(project["local_path"]),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
    )


def _chat_context(chat: Chat, project: dict, task: LinearTask | None = None) -> Context:
    return Context(
        project=_project_model(project),
        auto_mode=True,
        task=task or build_chat_task(chat=chat, project_name=project["name"], messages=[]),
        branch_name="feature/chat",
        worktree_path=Path(f"/tmp/{project['name']}"),
        session=None,
        chat=chat,
    )


async def _session_for(task_id: str) -> Session:
    session = await get_session(task_id=task_id)
    assert session is not None
    return session


async def _chat_by_task_id(task_id: str) -> Chat:
    chat = await get_chat_by_task_id(task_id=task_id)
    assert chat is not None
    return chat


async def _wait_forever() -> int:
    await asyncio.sleep(60)
    return -9


def _hanging_process() -> MagicMock:
    process = MagicMock()
    process.stdout = None
    process.stderr = None
    process.kill = MagicMock()
    process.wait = AsyncMock(side_effect=_wait_forever)
    return process


def _exiting_process() -> MagicMock:
    process = MagicMock()
    process.stdout = None
    process.stderr = None
    process.kill = MagicMock()
    process.wait = AsyncMock(return_value=0)
    return process


class TestChatTaskId:
    def test_mints_ch_prefixed_identifier(self):
        assert chat_task_id(chat_id=12) == "CH-12"


class TestCreateChat:
    @pytest.mark.asyncio
    async def test_consecutive_chats_get_distinct_ids(self, project: dict):
        first = await create_chat(
            user_id=TEST_USER_ID,
            project_id=project["id"],
            title="First",
            description="first description",
        )
        second = await create_chat(
            user_id=TEST_USER_ID,
            project_id=project["id"],
            title="Second",
            description="second description",
        )

        assert first.id != second.id
        assert first.id != second.id

    @pytest.mark.asyncio
    async def test_failed_insert_leaves_no_session_row(self):
        with pytest.raises(IntegrityError):
            await create_chat(
                user_id=TEST_USER_ID,
                project_id=str(uuid4()),
                title="Orphan",
                description="project does not exist",
            )

        async with get_connection() as connection:
            result = await connection.execute(text("SELECT count(*) FROM sessions WHERE name LIKE 'CH-%: Orphan'"))
            assert result.scalar_one() == 0


class TestChatQueries:
    @pytest.mark.asyncio
    async def test_get_chat_by_task_id_and_user_scoping(self, chat: Chat, project: dict):
        assert (await _chat_by_task_id(task_id=chat.id)).id == chat.id
        scoped = await get_chat(task_id=chat.id, user_id=TEST_USER_ID)
        assert scoped is not None
        assert scoped.id == chat.id
        assert scoped.project_name == project["name"]
        assert await get_chat(task_id=chat.id, user_id="someone_else") is None
        assert await get_chat_by_task_id(task_id="CH-999999") is None

    @pytest.mark.asyncio
    async def test_list_chats_filters_by_tag(self, project: dict):
        await create_chat(
            user_id=TEST_USER_ID,
            project_id=project["id"],
            title="Research one",
            description="desc",
            tags=["Research"],
        )
        await create_chat(
            user_id=TEST_USER_ID,
            project_id=project["id"],
            title="Backend one",
            description="desc",
            tags=["Backend"],
        )

        all_chats = await list_chats(user_id=TEST_USER_ID)
        research_chats = await list_chats(user_id=TEST_USER_ID, tag="Research")

        assert len(all_chats) == 2
        assert [chat.title for chat in research_chats] == ["Research one"]
        assert {chat.project_name for chat in all_chats} == {project["name"]}

    @pytest.mark.asyncio
    async def test_post_and_list_messages_in_order(self, chat: Chat):
        await post_chat_message(
            task_id=chat.id,
            body="user question",
            author_id=TEST_USER_ID,
        )
        await post_chat_message(
            task_id=chat.id,
            body="system answer",
            is_system=True,
            kind="plan",
        )

        messages = await list_chat_messages(task_id=chat.id)

        assert [message.body for message in messages] == ["user question", "system answer"]
        assert messages[0].is_system is False
        assert messages[1].is_system is True
        assert messages[1].kind == "plan"

    @pytest.mark.asyncio
    async def test_clear_session_build_plan_discards_only_the_plan(self, chat: Chat):
        await save_session(task_id=chat.id, build_plan="plan body", session_id="ses-1")
        await mark_session_posted(task_id=chat.id)

        await clear_session_build_plan(task_id=chat.id)

        session = await _session_for(task_id=chat.id)
        assert session.build_plan == ""
        assert session.posted_to_linear is True
        assert session.step == "plan"
        assert session.session_id == "ses-1"

    @pytest.mark.asyncio
    async def test_claim_session_for_resume_rejects_running_step(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")

        assert await claim_session_for_resume(task_id=chat.id) is False
        assert (await _session_for(task_id=chat.id)).step == "build"

    @pytest.mark.asyncio
    async def test_claim_session_for_resume_is_exclusive(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="completed")

        assert await claim_session_for_resume(task_id=chat.id) is True
        assert await claim_session_for_resume(task_id=chat.id) is False

    @pytest.mark.asyncio
    async def test_claim_session_for_rerun_records_the_restart_in_history(self, chat: Chat):
        await save_session(task_id=chat.id, build_plan="draft plan", session_id="ses-1")
        await update_session_step(task_id=chat.id, step="awaiting_input")

        assert await claim_session_for_rerun(task_id=chat.id) is True

        history = await get_session_history(task_id=chat.id)
        assert [row.step for row in history if row.kind == "step"] == ["initial"]

    @pytest.mark.asyncio
    async def test_claim_session_for_rerun_does_not_record_history_for_a_resumed_build(self, chat: Chat):
        await save_session(task_id=chat.id, build_plan="plan body", session_id="ses-1")
        await mark_session_posted(task_id=chat.id)
        await update_session_step(task_id=chat.id, step="failed")

        assert await claim_session_for_rerun(task_id=chat.id) is True

        history = await get_session_history(task_id=chat.id)
        assert [row for row in history if row.kind == "step"] == []

    @pytest.mark.asyncio
    async def test_claim_session_for_rerun_is_exclusive(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="failed")

        assert await claim_session_for_rerun(task_id=chat.id) is True
        assert await claim_session_for_rerun(task_id=chat.id) is False

    @pytest.mark.asyncio
    async def test_claim_session_for_rerun_rejects_completed_and_running(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="completed")
        assert await claim_session_for_rerun(task_id=chat.id) is False

        await update_session_step(task_id=chat.id, step="build")
        assert await claim_session_for_rerun(task_id=chat.id) is False


class TestChatSessionsListing:
    @pytest.mark.asyncio
    async def test_sessions_tag_filter_excludes_linear_sessions(self, chat: Chat):
        linear_task_id = f"MNT-{uuid4().hex[:6]}"
        async with get_connection() as connection:
            await connection.execute(
                text(
                    """
                    INSERT INTO tasks (id, kind, identifier, title, description, priority, state, url, tags, project_id, user_id, created_at, updated_at)
                    VALUES (:task_id, 'linear', :task_id, 'MNT-1: linear', '', 0, 'initial', NULL, '[]'::jsonb, NULL, :user_id, :now, :now)
                    """
                ),
                {"task_id": linear_task_id, "user_id": TEST_USER_ID, "now": datetime.now()},
            )
            await connection.execute(
                text(
                    """
                    INSERT INTO sessions (task_id, name, build_plan, posted_to_linear, step,
                        project_id, user_id, run_attempts, listener_attempts, created_at, updated_at)
                    VALUES (:task_id, 'MNT-1: linear', '', false, 'initial', NULL, :user_id, 0, 0, :now, :now)
                    """
                ),
                {"task_id": linear_task_id, "user_id": TEST_USER_ID, "now": datetime.now()},
            )
            await connection.commit()

        filtered = await get_sessions(user_id=TEST_USER_ID, tag="Backend")
        linear_rows = await get_sessions(user_id=TEST_USER_ID, tag="Nonexistent")

        assert {row["task_id"] for row in filtered} == {chat.id}
        assert linear_rows == []

    @pytest.mark.asyncio
    async def test_get_session_state_reports_chat_flag(self, chat: Chat):
        state = await get_session_state(task_id=chat.id, user_id=TEST_USER_ID)

        assert state is not None
        assert state.is_chat is True
        assert state.step == "draft"


class TestBuildChatTask:
    @pytest.mark.asyncio
    async def test_get_chat_task_resolves_project_name(self, chat: Chat, project: dict):
        await post_chat_message(task_id=chat.id, body="hello", author_id=TEST_USER_ID)

        resolved = await get_chat_task(task_id=chat.id)

        assert resolved is not None
        task, resolved_chat = resolved
        assert resolved_chat.id == chat.id
        assert task.project_name == project["name"]
        assert task.message_bodies == ["hello"]

    @pytest.mark.asyncio
    async def test_resolve_task_by_id_prefers_chat(self, chat: Chat):
        with patch("demetra.services.chat.tasks.get_linear_task_by_id", new_callable=AsyncMock) as mock_linear:
            task = await resolve_task_by_id(task_id=chat.id)

        assert task is not None
        assert task.id == chat.id
        mock_linear.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resolve_task_by_id_falls_back_to_linear(self):
        linear_task = LinearTask(
            id="linear-id",
            identifier="MNT-123",
            title="Linear task",
            description="desc",
            priority=1,
            created_at=datetime.now().isoformat(),
        )
        with patch(
            "demetra.services.chat.tasks.get_linear_task_by_id",
            new_callable=AsyncMock,
            return_value=linear_task,
        ) as mock_linear:
            task = await resolve_task_by_id(task_id="MNT-123")

        assert task is linear_task
        mock_linear.assert_awaited_once_with(task_id="MNT-123")


class TestChatNotifications:
    @pytest.mark.asyncio
    async def test_is_chat_task(self, chat: Chat):
        assert await is_chat_task(task_id=chat.id) is True
        assert await is_chat_task(task_id="MNT-123") is False

    @pytest.mark.asyncio
    async def test_record_chat_status_writes_step_backed_states_only(self, chat: Chat):
        await record_chat_status(task_id=chat.id, state="awaiting_input")
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"

        await record_chat_status(task_id=chat.id, state="in_progress")
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"

        await record_chat_status(task_id=chat.id, state="timed_out")
        assert (await _session_for(task_id=chat.id)).step == "timed_out"

        await record_chat_status(task_id=chat.id, state="in_progress")
        assert (await _session_for(task_id=chat.id)).step == "timed_out"


class TestTimedOutChatRun:
    @pytest.mark.asyncio
    async def test_a_timed_out_chat_run_parks_on_its_own_thread(self, chat: Chat, project: dict):
        process = _hanging_process()
        with (
            patch("demetra.services.daemons.watcher.TIMEOUT", 0.01),
            patch(
                "demetra.services.daemons.watcher.asyncio.create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.daemons.watcher.post_comment", new_callable=AsyncMock) as mock_post,
            patch("demetra.services.daemons.watcher.record_linear_comment", new_callable=AsyncMock) as mock_record,
            patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock) as mock_update,
            patch("demetra.services.daemons.watcher.terminate_process_tree", new_callable=AsyncMock) as mock_terminate,
            patch("demetra.services.daemons.watcher.increment_run_attempts", new_callable=AsyncMock) as mock_increment,
        ):
            result = await asyncio.wait_for(
                run_workflow(project_name=project["name"], task_id=chat.id),
                timeout=5,
            )

        assert result is False
        mock_terminate.assert_awaited_once()
        session = await _session_for(task_id=chat.id)
        assert session.step == "timed_out"
        messages = await list_chat_messages(task_id=chat.id)
        assert any(
            message.is_system and ("timed out" in message.body.lower() or "timeout" in message.body.lower())
            for message in messages
        )
        mock_post.assert_not_awaited()
        mock_record.assert_not_awaited()
        mock_update.assert_not_awaited()
        mock_increment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_record_chat_message_returns_false_without_chat(self):
        assert await record_chat_message(task_id="CH-999999", body="body") is False


class TestNotificationGate:
    @pytest.mark.asyncio
    async def test_chat_status_never_touches_linear(self, chat: Chat, project: dict):
        context = _chat_context(chat=chat, project=project)

        with (
            patch("demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock) as mock_update,
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_comment,
        ):
            assert await notify_status(context=context, state="awaiting_input") is True
            assert await notify_message(context=context, body="hello", kind="plan") is True

        mock_update.assert_not_awaited()
        mock_comment.assert_not_awaited()
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"
        assert [message.body for message in await list_chat_messages(task_id=chat.id)] == ["hello"]

    @pytest.mark.asyncio
    async def test_linear_status_and_message_still_use_linear(self, project: dict):
        context = Context(
            project=_project_model(project),
            auto_mode=True,
            task=LinearTask(
                id="linear-id",
                identifier="MNT-123",
                title="Linear task",
                description="desc",
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/linear",
            worktree_path=Path("/tmp/linear"),
            session=None,
        )

        with (
            patch("demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock) as mock_update,
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_comment,
            patch("demetra.library.models.SessionEnvironment.linear_state", return_value="state-1"),
        ):
            await notify_status(context=context, state="awaiting_input")
            await notify_message(context=context, body="hello")

        mock_update.assert_awaited_once_with(task_id="linear-id", state_id="state-1")
        mock_comment.assert_awaited_once_with(task_id="linear-id", body="hello")

    @pytest.mark.asyncio
    async def test_a_failed_local_copy_does_not_repost_the_comment(self, project: dict):
        context = Context(
            project=_project_model(project),
            auto_mode=True,
            task=LinearTask(
                id="linear-id",
                identifier="MNT-123",
                title="Linear task",
                description="desc",
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/linear",
            worktree_path=Path("/tmp/linear"),
            session=None,
        )

        with (
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_comment,
            patch(
                "demetra.services.linear.mirror.upsert_message",
                new_callable=AsyncMock,
                side_effect=SQLAlchemyError("boom"),
            ),
            patch("demetra.services.linear.mirror.COMMENT_STORE_BACKOFF_SECONDS", 0),
        ):
            mock_comment.return_value = "comment-1"

            assert await notify_message(context=context, body="hello") is True

        mock_comment.assert_awaited_once_with(task_id="linear-id", body="hello")


class TestChatAPI:
    @pytest.mark.asyncio
    async def test_create_returns_201_in_draft_without_enqueue(self, authenticated_client: TestClient, project: dict):
        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                "/api/v1/chats",
                json={
                    "title": "Add authentication",
                    "description": "Implement password login",
                    "project_id": project["id"],
                    "tags": ["Backend", "backend", " "],
                },
            )

        assert response.status_code == 201
        payload = response.json()
        assert payload["id"] == f"CH-{payload['chat_id']}"
        assert payload["project_name"] == project["name"]
        assert payload["tags"] == ["Backend"]
        mock_enqueue.assert_not_called()
        session = await get_session(task_id=payload["id"])
        assert session is not None
        assert session.step == "draft"

    @pytest.mark.asyncio
    async def test_create_rejects_empty_title(self, authenticated_client: TestClient, project: dict):
        response = authenticated_client.post(
            "/api/v1/chats",
            json={"title": "   ", "description": "desc", "project_id": project["id"], "tags": []},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_create_rejects_unknown_project(self, authenticated_client: TestClient):
        response = authenticated_client.post(
            "/api/v1/chats",
            json={"title": "Title", "description": "desc", "project_id": str(uuid4()), "tags": []},
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_create_rejects_unready_project(self, authenticated_client: TestClient):
        pending = await _create_project(name=f"pending-{uuid4().hex[:8]}", state="provisioning")
        response = authenticated_client.post(
            "/api/v1/chats",
            json={"title": "Title", "description": "desc", "project_id": pending["id"], "tags": []},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_detail_returns_thread_and_session_state(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await post_chat_message(task_id=chat.id, body="hello", author_id=TEST_USER_ID)

        response = authenticated_client.get(f"/api/v1/chats/{chat.id}")

        assert response.status_code == 200
        payload = response.json()
        assert payload["chat"]["id"] == chat.id
        assert payload["chat"]["project_name"] == project["name"]
        assert [message["body"] for message in payload["messages"]] == ["hello"]
        assert payload["session"]["is_chat"] is True
        assert payload["session"]["step"] == "draft"
        assert payload["session"]["feedback_loops"] == {"review": 0, "test": 0}

    @pytest.mark.asyncio
    async def test_detail_carries_the_concurrent_agent_steps(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")
        await update_session_active_steps(task_id=chat.id, active_steps=["build", "tests"])

        response = authenticated_client.get(f"/api/v1/chats/{chat.id}")

        assert response.status_code == 200
        session = response.json()["session"]
        assert session["step"] == "build"
        assert session["active_steps"] == ["build", "tests"]

    @pytest.mark.asyncio
    async def test_detail_carries_the_session_labels(self, authenticated_client: TestClient, chat: Chat):
        await update_session_labels(task_id=chat.id, labels=["FastTrack"])

        response = authenticated_client.get(f"/api/v1/chats/{chat.id}")

        assert response.status_code == 200
        session = response.json()["session"]
        assert session["labels"] == ["FastTrack"]

    @pytest.mark.asyncio
    async def test_detail_is_user_scoped(self, cross_user_client: TestClient, chat: Chat):
        response = cross_user_client.get(f"/api/v1/chats/{chat.id}")

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_detail_rejects_non_chat_task_ids(self, authenticated_client: TestClient):
        response = authenticated_client.get("/api/v1/chats/not-a-chat")

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_rerun_rejects_completed_and_running_chats(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="completed")
        completed = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        await update_session_step(task_id=chat.id, step="build")
        running = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert completed.status_code == 409
        assert running.status_code == 409

    @pytest.mark.asyncio
    async def test_rerun_is_user_scoped(self, cross_user_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="failed")

        response = cross_user_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 404
        assert (await _session_for(task_id=chat.id)).step == "failed"

    @pytest.mark.asyncio
    async def test_rerun_enqueue_failure_marks_session_failed(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="failed")

        with patch("demetra.api.chats.enqueue_workflow", side_effect=RuntimeError("broker down")):
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 503
        assert (await _session_for(task_id=chat.id)).step == "failed"

    @pytest.mark.asyncio
    async def test_rerun_replans_when_the_saved_plan_was_never_posted(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await save_session(task_id=chat.id, build_plan="draft plan", session_id="ses-1")
        await update_session_step(task_id=chat.id, step="awaiting_input")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 200
        session = await _session_for(task_id=chat.id)
        assert session.step == "initial"
        assert session.build_plan == ""
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)

    @pytest.mark.asyncio
    async def test_rerun_rejects_unready_project(self, authenticated_client: TestClient, chat: Chat, project: dict):
        await update_session_step(task_id=chat.id, step="failed")

        with (
            patch(
                "demetra.api.chats.get_project_by_id",
                new_callable=AsyncMock,
                return_value={**project, "state": "provisioning"},
            ),
            patch("demetra.api.chats.enqueue_workflow") as mock_enqueue,
        ):
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 400
        assert (await _session_for(task_id=chat.id)).step == "failed"
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_rerun_rejects_ambiguous_project_name(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await _create_project(name=project["name"])
        await update_session_step(task_id=chat.id, step="failed")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 409
        assert response.json()["detail"] == "Project name is ambiguous"
        assert (await _session_for(task_id=chat.id)).step == "failed"
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_rejects_ambiguous_project_name(self, authenticated_client: TestClient, project: dict):
        await _create_project(name=project["name"])

        response = authenticated_client.post(
            "/api/v1/chats",
            json={"title": "Title", "description": "desc", "project_id": project["id"], "tags": []},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "Project name is ambiguous"
        assert await list_chats(user_id=TEST_USER_ID) == []

    @pytest.mark.asyncio
    async def test_message_resumes_awaiting_input_session(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await update_session_step(task_id=chat.id, step="awaiting_input")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "use postgres"},
            )

        assert response.status_code == 201
        payload = response.json()
        assert payload["resumed"] is True
        assert payload["message"]["body"] == "use postgres"
        assert payload["message"]["is_system"] is False
        assert (await _session_for(task_id=chat.id)).step == "initial"
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)

    @pytest.mark.asyncio
    async def test_message_resume_rejects_ambiguous_project_name(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await _create_project(name=project["name"])
        await update_session_step(task_id=chat.id, step="awaiting_input")

        response = authenticated_client.post(
            f"/api/v1/chats/{chat.id}/messages",
            json={"body": "use postgres"},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "Project name is ambiguous"
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"
        assert await list_chat_messages(task_id=chat.id) == []

    @pytest.mark.asyncio
    async def test_message_does_not_resume_running_session(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "note"},
            )

        assert response.status_code == 201
        assert response.json()["resumed"] is False
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_message_resumes_step_reached_after_save(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        pre_save = SessionState(step="build", name=chat.id, is_chat=True)
        post_save = SessionState(step="awaiting_input", name=chat.id, is_chat=True)
        await update_session_step(task_id=chat.id, step="awaiting_input")

        with (
            patch("demetra.api.chats.get_session_state", side_effect=[pre_save, post_save]),
            patch("demetra.api.chats.enqueue_workflow") as mock_enqueue,
        ):
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "use postgres"},
            )

        assert response.status_code == 201
        assert response.json()["resumed"] is True
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)

    @pytest.mark.asyncio
    async def test_message_keeps_reply_when_step_reached_after_save_is_ambiguous(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await _create_project(name=project["name"])
        pre_save = SessionState(step="build", name=chat.id, is_chat=True)
        post_save = SessionState(step="awaiting_input", name=chat.id, is_chat=True)

        with (
            patch("demetra.api.chats.get_session_state", side_effect=[pre_save, post_save]),
            patch("demetra.api.chats.enqueue_workflow") as mock_enqueue,
        ):
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "use postgres"},
            )

        assert response.status_code == 201
        assert response.json()["resumed"] is False
        assert response.json()["message"]["body"] == "use postgres"
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_message_rejects_empty_body(self, authenticated_client: TestClient, chat: Chat):
        response = authenticated_client.post(
            f"/api/v1/chats/{chat.id}/messages",
            json={"body": "  "},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_sessions_step_filter_accepts_timed_out(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="timed_out")

        response = authenticated_client.get("/api/v1/sessions", params={"step": "timed_out"})

        assert response.status_code == 200
        assert chat.id in {row["task_id"] for row in response.json()}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("approved", [False, True])
    async def test_rerun_accepts_timed_out_chat_and_clears_parked_step(
        self, authenticated_client: TestClient, chat: Chat, project: dict, approved: bool
    ):
        if approved:
            await save_session(task_id=chat.id, build_plan="approved plan", session_id="ses-1")
            await mark_session_posted(task_id=chat.id)
        await update_session_step(task_id=chat.id, step="timed_out")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/rerun")

        assert response.status_code == 200
        assert response.json() == {"resumed": True}
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)
        session = await _session_for(task_id=chat.id)
        assert session.step == ("build" if approved else "initial")
        if approved:
            assert session.build_plan == "approved plan"
        assert await claim_session_for_rerun(task_id=chat.id) is False

    @pytest.mark.asyncio
    async def test_claim_session_for_rerun_accepts_timed_out_by_default(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="timed_out")

        assert await claim_session_for_rerun(task_id=chat.id) is True
        assert (await _session_for(task_id=chat.id)).step != "timed_out"
        assert await claim_session_for_rerun(task_id=chat.id) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("approved", [False, True])
    async def test_a_rerun_timed_out_chat_runs_without_parking_on_entry(
        self, chat: Chat, project: dict, approved: bool
    ):
        if approved:
            await save_session(task_id=chat.id, build_plan="approved plan", session_id="ses-1")
            await mark_session_posted(task_id=chat.id)
        await update_session_step(task_id=chat.id, step="timed_out")
        assert await claim_session_for_rerun(task_id=chat.id) is True
        before = await _session_for(task_id=chat.id)
        process = _exiting_process()

        with (
            patch(
                "demetra.services.daemons.watcher.asyncio.create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
            patch("demetra.services.daemons.watcher.is_chat_task", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.daemons.watcher.post_comment", new_callable=AsyncMock) as mock_post,
            patch("demetra.services.daemons.watcher.update_ticket_status", new_callable=AsyncMock) as mock_update,
            patch("demetra.services.daemons.watcher.terminate_process_tree", new_callable=AsyncMock) as mock_terminate,
        ):
            result = await run_workflow(project_name=project["name"], task_id=chat.id)

        assert result is True
        mock_terminate.assert_not_awaited()
        mock_post.assert_not_awaited()
        mock_update.assert_not_awaited()
        after = await _session_for(task_id=chat.id)
        assert after.step == before.step
        assert after.step != "timed_out"

    @pytest.mark.asyncio
    async def test_message_resumes_timed_out_chat_session(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await update_session_step(task_id=chat.id, step="timed_out")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "continue"},
            )

        assert response.status_code == 201
        payload = response.json()
        assert payload["resumed"] is True
        assert payload["message"]["body"] == "continue"
        assert payload["message"]["is_system"] is False
        assert (await _session_for(task_id=chat.id)).step == "initial"
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)
        assert [message.body for message in await list_chat_messages(task_id=chat.id)] == ["continue"]

    @pytest.mark.asyncio
    async def test_message_resumes_timed_out_session_reached_after_save(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        pre_save = SessionState(step="build", name=chat.id, is_chat=True)
        post_save = SessionState(step="timed_out", name=chat.id, is_chat=True)
        await update_session_step(task_id=chat.id, step="timed_out")

        with (
            patch("demetra.api.chats.get_session_state", side_effect=[pre_save, post_save]),
            patch("demetra.api.chats.enqueue_workflow") as mock_enqueue,
        ):
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "continue"},
            )

        assert response.status_code == 201
        assert response.json()["resumed"] is True
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)
        assert (await _session_for(task_id=chat.id)).step == "initial"
        assert [message.body for message in await list_chat_messages(task_id=chat.id)] == ["continue"]

    @pytest.mark.asyncio
    async def test_message_does_not_resume_completed_chat(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="completed")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/messages",
                json={"body": "note"},
            )

        assert response.status_code == 201
        assert response.json()["resumed"] is False
        mock_enqueue.assert_not_called()
        assert (await _session_for(task_id=chat.id)).step == "completed"


class TestDraftChatState:
    @pytest.mark.asyncio
    async def test_created_chat_starts_in_draft(self, chat: Chat):
        assert (await _session_for(task_id=chat.id)).step == "draft"

    @pytest.mark.asyncio
    async def test_claim_session_for_run_moves_draft_to_initial(self, chat: Chat):
        assert await claim_session_for_run(task_id=chat.id) is True
        assert (await _session_for(task_id=chat.id)).step == "initial"

    @pytest.mark.asyncio
    async def test_claim_session_for_run_is_exclusive(self, chat: Chat):
        assert await claim_session_for_run(task_id=chat.id) is True
        assert await claim_session_for_run(task_id=chat.id) is False

    @pytest.mark.asyncio
    async def test_claim_session_for_run_rejects_non_draft(self, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")

        assert await claim_session_for_run(task_id=chat.id) is False
        assert (await _session_for(task_id=chat.id)).step == "build"

    @pytest.mark.asyncio
    async def test_update_chat_persists_fields_and_session_name(self, chat: Chat):
        updated = await update_chat(
            task_id=chat.id,
            user_id=TEST_USER_ID,
            title="Edited title",
            description="Edited description",
            tags=["Frontend"],
        )

        assert updated is not None
        assert updated.title == "Edited title"
        assert updated.description == "Edited description"
        assert updated.tags == ["Frontend"]
        assert (await _session_for(task_id=chat.id)).name == f"{chat.id}: Edited title"

    @pytest.mark.asyncio
    async def test_update_chat_is_user_scoped(self, chat: Chat):
        assert await update_chat(task_id=chat.id, user_id="someone-else", title="Edited") is None
        assert (await _chat_by_task_id(task_id=chat.id)).title == chat.title

    @pytest.mark.asyncio
    async def test_patch_updates_draft_chat(self, authenticated_client: TestClient, chat: Chat, project: dict):
        response = authenticated_client.patch(
            f"/api/v1/chats/{chat.id}",
            json={"title": "Edited title", "description": "Edited description", "tags": ["Frontend"]},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["title"] == "Edited title"
        assert payload["description"] == "Edited description"
        assert payload["tags"] == ["Frontend"]
        assert payload["project_name"] == project["name"]
        assert (await _chat_by_task_id(task_id=chat.id)).title == "Edited title"

    @pytest.mark.asyncio
    async def test_patch_rejects_non_draft(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")

        response = authenticated_client.patch(f"/api/v1/chats/{chat.id}", json={"title": "Edited title"})

        assert response.status_code == 409
        assert (await _chat_by_task_id(task_id=chat.id)).title == chat.title

    @pytest.mark.asyncio
    async def test_patch_is_user_scoped(self, cross_user_client: TestClient, chat: Chat):
        response = cross_user_client.patch(f"/api/v1/chats/{chat.id}", json={"title": "Edited title"})

        assert response.status_code == 404
        assert (await _chat_by_task_id(task_id=chat.id)).title == chat.title

    @pytest.mark.asyncio
    async def test_patch_rejects_empty_title(self, authenticated_client: TestClient, chat: Chat):
        response = authenticated_client.patch(f"/api/v1/chats/{chat.id}", json={"title": "   "})

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_run_claims_draft_and_enqueues(self, authenticated_client: TestClient, chat: Chat, project: dict):
        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/run")

        assert response.status_code == 200
        assert response.json() == {"started": True}
        mock_enqueue.assert_called_once_with(project_name=project["name"], task_id=chat.id)
        assert (await _session_for(task_id=chat.id)).step == "initial"

    @pytest.mark.asyncio
    async def test_run_rejects_non_draft(self, authenticated_client: TestClient, chat: Chat):
        await update_session_step(task_id=chat.id, step="build")

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/run")

        assert response.status_code == 409
        mock_enqueue.assert_not_called()
        assert (await _session_for(task_id=chat.id)).step == "build"

    @pytest.mark.asyncio
    async def test_run_rejects_unready_project(self, authenticated_client: TestClient, chat: Chat, project: dict):
        with (
            patch(
                "demetra.api.chats.get_project_by_id",
                new_callable=AsyncMock,
                return_value={**project, "state": "provisioning"},
            ),
            patch("demetra.api.chats.enqueue_workflow") as mock_enqueue,
        ):
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/run")

        assert response.status_code == 400
        mock_enqueue.assert_not_called()
        assert (await _session_for(task_id=chat.id)).step == "draft"

    @pytest.mark.asyncio
    async def test_run_rejects_ambiguous_project_name(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await _create_project(name=project["name"])

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/run")

        assert response.status_code == 409
        assert response.json()["detail"] == "Project name is ambiguous"
        mock_enqueue.assert_not_called()
        assert (await _session_for(task_id=chat.id)).step == "draft"

    @pytest.mark.asyncio
    async def test_run_enqueue_failure_marks_session_failed(self, authenticated_client: TestClient, chat: Chat):
        with patch("demetra.api.chats.enqueue_workflow", side_effect=RuntimeError("broker down")):
            response = authenticated_client.post(f"/api/v1/chats/{chat.id}/run")

        assert response.status_code == 503
        assert (await _session_for(task_id=chat.id)).step == "failed"

    @pytest.mark.asyncio
    async def test_sessions_step_filter_accepts_draft(self, authenticated_client: TestClient, chat: Chat):
        response = authenticated_client.get("/api/v1/sessions", params={"step": "draft"})

        assert response.status_code == 200
        assert chat.id in {row["task_id"] for row in response.json()}


class TestChatSessionDeletion:
    @pytest.mark.asyncio
    async def test_delete_removes_chat_messages_and_session(
        self, authenticated_client: TestClient, chat: Chat, project: dict
    ):
        await post_chat_message(task_id=chat.id, body="hello", author_id=TEST_USER_ID)

        response = authenticated_client.delete(f"/api/v1/sessions/{chat.id}")

        assert response.status_code == 200
        assert response.json() == {"success": True}
        assert await get_session(task_id=chat.id) is None
        assert await get_chat(task_id=chat.id, user_id=TEST_USER_ID) is None
        assert await list_chat_messages(task_id=chat.id) == []

    @pytest.mark.asyncio
    async def test_delete_is_user_scoped(self, cross_user_client: TestClient, chat: Chat):
        response = cross_user_client.delete(f"/api/v1/sessions/{chat.id}")

        assert response.status_code == 404
        assert await get_chat(task_id=chat.id, user_id=TEST_USER_ID) is not None

    @pytest.mark.asyncio
    async def test_delete_requires_auth(self, chat: Chat):
        client = TestClient(app, raise_server_exceptions=False)
        response = client.delete(f"/api/v1/sessions/{chat.id}")

        assert response.status_code == 401
        assert await get_chat(task_id=chat.id, user_id=TEST_USER_ID) is not None

    @pytest.mark.asyncio
    async def test_database_delete_removes_chat_rows(self, chat: Chat):
        await post_chat_message(task_id=chat.id, body="hello", author_id=TEST_USER_ID)

        assert await delete_session(task_id=chat.id, user_id=TEST_USER_ID) is True

        assert await get_chat_by_task_id(task_id=chat.id) is None
        assert await list_chat_messages(task_id=chat.id) == []


class TestDeleteProjectWithChats:
    @pytest.mark.asyncio
    async def test_delete_project_raises_when_chats_exist(self, project: dict, chat: Chat):
        with pytest.raises(ValueError, match="chat"):
            await delete_project(project_id=project["id"], user_id=TEST_USER_ID)

    @pytest.mark.asyncio
    async def test_delete_project_endpoint_returns_409(
        self, authenticated_client: TestClient, project: dict, chat: Chat
    ):
        response = authenticated_client.delete(f"/api/v1/projects/{project['id']}")

        assert response.status_code == 409


class TestChatResearch:
    @pytest.mark.asyncio
    async def test_research_tag_triggers_research_flow(self):
        chat = Chat(
            id="CH-7",
            chat_id=7,
            identifier="CH-7",
            title="Investigate caching",
            description="desc",
            user_id=TEST_USER_ID,
            project_id="project-1",
            project_name="demetra",
            tags=["Research"],
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        task = build_chat_task(chat=chat, project_name="demetra", messages=[])

        with patch("demetra.workflows.research.LINEAR", {"research_labels": ["Research"]}):
            assert is_research_task(task=task) is True

    @pytest.mark.asyncio
    async def test_run_research_step_posts_report_to_thread_without_linear(self, chat: Chat, project: dict):
        context = _chat_context(chat=chat, project=project)

        with (
            patch(
                "demetra.workflows.research._run_research_agent",
                new_callable=AsyncMock,
                return_value="## Research Report\nfindings",
            ),
            patch("demetra.workflows.research.create_research_ticket", new_callable=AsyncMock) as mock_ticket,
            patch("demetra.workflows.research.update_ticket_status", new_callable=AsyncMock) as mock_status,
            patch("demetra.workflows.research.create_issue_relation", new_callable=AsyncMock) as mock_relation,
        ):
            report = await run_research_step(context=context)

        assert report == "## Research Report\nfindings"
        mock_ticket.assert_not_awaited()
        mock_status.assert_not_awaited()
        mock_relation.assert_not_awaited()
        messages = await list_chat_messages(task_id=chat.id)
        assert [(message.kind, message.body) for message in messages] == [("research", "## Research Report\nfindings")]
        assert (await _session_for(task_id=chat.id)).step == "researched"

    @pytest.mark.asyncio
    async def test_run_research_step_returns_none_without_report(self, chat: Chat, project: dict):
        context = _chat_context(chat=chat, project=project)

        with patch("demetra.workflows.research._run_research_agent", new_callable=AsyncMock, return_value=None):
            report = await run_research_step(context=context)

        assert report is None
        assert await list_chat_messages(task_id=chat.id) == []


class TestChatCleanup:
    @pytest.mark.asyncio
    async def test_success_publishes_completed_only_after_cleanup(self, chat: Chat, project: dict):
        await update_session_step(task_id=chat.id, step="build")
        context = _chat_context(chat=chat, project=project)
        steps_during_cleanup: list[str] = []

        async def _record_step(context, is_success, remove_worktree):
            assert remove_worktree is False
            steps_during_cleanup.append((await _session_for(task_id=chat.id)).step)
            return True

        with (
            patch("demetra.workflows.cleanup.git_cleanup", side_effect=_record_step) as mock_cleanup,
            patch("demetra.workflows.cleanup.invalidate_agent_sessions", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock) as mock_linear,
        ):
            await cleanup_workflow(context=context, is_success=True, should_update_linear_status=True)

        assert steps_during_cleanup == ["build"]
        mock_cleanup.assert_awaited_once()
        mock_linear.assert_not_awaited()
        assert (await _session_for(task_id=chat.id)).step == "completed"

    @pytest.mark.asyncio
    async def test_failure_publishes_recovery_step_after_cleanup(self, chat: Chat, project: dict):
        context = _chat_context(chat=chat, project=project)

        with (
            patch("demetra.workflows.cleanup.git_cleanup", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.invalidate_agent_sessions", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock) as mock_linear,
        ):
            await cleanup_workflow(
                context=context,
                is_success=False,
                should_update_linear_status=False,
                failure_step="awaiting_input",
            )

        mock_linear.assert_not_awaited()
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"

    @pytest.mark.asyncio
    async def test_cleanup_failure_publishes_failed_step(self, chat: Chat, project: dict):
        await update_session_step(task_id=chat.id, step="build")
        context = _chat_context(chat=chat, project=project)

        with patch(
            "demetra.workflows.cleanup.git_cleanup",
            new_callable=AsyncMock,
            side_effect=RuntimeError("worktree busy"),
        ):
            with pytest.raises(RuntimeError):
                await cleanup_workflow(context=context, is_success=True, should_update_linear_status=False)

        assert (await _session_for(task_id=chat.id)).step == "failed"


class TestChatAnswers:
    @pytest.mark.asyncio
    async def test_answer_rejects_non_question_and_unknown_ids(self, chat: Chat):
        plain = await post_chat_message(task_id=chat.id, body="ordinary reply")

        assert plain is not None
        assert await post_chat_answer(task_id=chat.id, question_id=plain.id, body="no") is None
        assert await post_chat_answer(task_id=chat.id, question_id=str(uuid4()), body="no") is None

    @pytest.mark.asyncio
    async def test_marking_consumed_messages_persists_the_flag(self, chat: Chat):
        question = await post_chat_message(task_id=chat.id, body="## Question:\nPort?", kind="question")
        assert question is not None
        answer = await post_chat_answer(task_id=chat.id, question_id=question.id, body="5432")
        assert answer is not None

        await mark_messages_added_to_context(message_ids=[question.id, answer.id])

        messages = await list_chat_messages(task_id=chat.id)
        assert all(message.is_added_to_context for message in messages)

    @pytest.mark.asyncio
    async def test_answer_endpoint_does_not_enqueue_or_change_the_step(
        self, authenticated_client: TestClient, chat: Chat
    ):
        await update_session_step(task_id=chat.id, step="awaiting_input")
        question = await post_chat_message(task_id=chat.id, body="## Question:\nWhich database?", kind="question")
        assert question is not None

        with patch("demetra.api.chats.enqueue_workflow") as mock_enqueue:
            response = authenticated_client.post(
                f"/api/v1/chats/{chat.id}/questions/{question.id}/answer",
                json={"body": "Postgres"},
            )

        assert response.status_code == 201
        payload = response.json()["message"]
        assert payload["kind"] == "answer"
        assert payload["related_id"] == question.id
        assert payload["body"] == "Postgres"
        assert (await _session_for(task_id=chat.id)).step == "awaiting_input"
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_answer_endpoint_rejects_empty_body(self, authenticated_client: TestClient, chat: Chat):
        response = authenticated_client.post(
            f"/api/v1/chats/{chat.id}/questions/{uuid4()}/answer",
            json={"body": "  "},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_answer_endpoint_rejects_unknown_question(self, authenticated_client: TestClient, chat: Chat):
        response = authenticated_client.post(
            f"/api/v1/chats/{chat.id}/questions/{uuid4()}/answer",
            json={"body": "Postgres"},
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_answer_endpoint_is_user_scoped(self, cross_user_client: TestClient, chat: Chat):
        question = await post_chat_message(task_id=chat.id, body="## Question:\nWhich database?", kind="question")
        assert question is not None

        response = cross_user_client.post(
            f"/api/v1/chats/{chat.id}/questions/{question.id}/answer",
            json={"body": "Postgres"},
        )

        assert response.status_code == 404
