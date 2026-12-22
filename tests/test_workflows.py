import asyncio
import logging
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from demetra.library.exceptions import (
    AgentProviderError,
    AgentQuotaError,
    AgentRateLimitError,
    AutoCancelledError,
    AwaitingInputError,
    BuildError,
    EnvironmentConfigError,
    InfiniteLoopError,
    LinearConfigError,
    LinearError,
    LintError,
    PlanError,
    ReviewError,
)
from demetra.library.models import (
    Chat,
    ChatMessage,
    Context,
    LinearTask,
    Project,
    Session,
    SessionEnvironment,
    SessionHistory,
    SessionState,
    StepType,
    TokenUsage,
)
from demetra.services.agents.opencode import PLAN_HAS_QUESTIONS, RESEARCH_HEADER_STRING
from demetra.services.linear.states import LinearState
from demetra.services.llm.openrouter import ERRORS_OUTPUT_MAX_CHARS
from demetra.services.persistence.database import (
    get_session_state,
    update_session_step,
    upsert_pending_session,
)
from demetra.services.runtime.plan_file import plan_file_path
from demetra.services.vcs.git import (
    files_with_conflict_markers,
    git_add_all,
    git_branch_delete,
    git_checkout,
    git_cleanup,
    git_pull,
    git_restage_files,
    git_unmerged_files,
    git_worktree_create,
    git_worktree_drop,
    git_worktree_has_operation,
)
from demetra.settings import GIT
from demetra.workflows.build import (
    check_and_compact_context,
    run_build_fix_pass,
    run_build_step,
    run_feature_and_tests_agents,
)
from demetra.workflows.cleanup import (
    PullRequestError,
    cleanup_workflow,
    commit_and_push,
)
from demetra.workflows.lint import LintTestResult, run_ci_loop, run_lint_and_test
from demetra.workflows.plan import run_plan_step
from demetra.workflows.research import is_research_ticket, run_research_step
from demetra.workflows.resolve import run_resolve_step
from demetra.workflows.review import run_review_agents
from demetra.workflows.setup import setup_workflow
from demetra.workflows.validate import run_validate_agent


def write_plan_file_sync(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class TestWorkflowSetup:
    @pytest.fixture
    def mock_search_projects(self):
        with patch("demetra.workflows.setup.search_projects_by_name", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_environments(self):
        with patch("demetra.workflows.setup.get_project_environments", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_user_environments(self):
        with patch(
            "demetra.workflows.setup.get_user_environments_decrypted",
            new_callable=AsyncMock,
        ) as m:
            yield m

    @pytest.fixture
    def mock_setup_project_venv(self):
        with patch("demetra.workflows.setup.setup_project_venv", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_linear_task(self):
        with patch("demetra.workflows.setup.get_linear_task", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_session(self):
        with patch("demetra.workflows.setup.get_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_pull(self):
        with patch("demetra.workflows.setup.git_pull", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_worktree_create(self):
        with patch("demetra.workflows.setup.git_worktree_create", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def setup_data(self, faker):
        return (
            {
                "id": str(uuid4()),
                "user_id": str(uuid4()),
                "linear_project_id": str(uuid4()),
                "name": "demetra",
                "state": "active",
                "repository_url": "https://github.com/test/demetra",
                "repository_name": "demetra",
                "repository_owner": "test",
                "local_path": f"/tmp/{faker.slug()}",
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
            },
            {
                "id": str(uuid4()),
                "identifier": "MNT-123",
                "title": faker.sentence(),
                "description": faker.text(),
                "priority": "1",
                "created_at": datetime.now().isoformat(),
            },
        )

    def mock_setup_task(self, mock_search, mock_env, mock_user_env, mock_task, mock_sess, project_data, task_data):
        mock_search.return_value = [project_data]
        mock_env.return_value = {}
        mock_user_env.return_value = {}
        mock_task.return_value = LinearTask(**task_data)
        mock_sess.return_value = None

    @pytest.fixture
    def mock_setup_deps(
        self,
        mock_search_projects,
        mock_get_environments,
        mock_get_user_environments,
        mock_setup_project_venv,
        mock_get_linear_task,
        mock_get_session,
        mock_git_pull,
        mock_git_worktree_create,
    ):
        return (
            mock_search_projects,
            mock_get_environments,
            mock_get_user_environments,
            mock_setup_project_venv,
            mock_get_linear_task,
            mock_get_session,
            mock_git_pull,
            mock_git_worktree_create,
        )

    @pytest.mark.asyncio
    async def test_setup_workflow_reuses_existing_worktree_without_pull(self, mock_setup_deps, setup_data, tmp_path):
        (
            mock_search,
            mock_env,
            mock_user_env,
            _mock_venv,
            mock_task,
            mock_sess,
            mock_pull,
            mock_wt,
        ) = mock_setup_deps
        project_data, task_data = setup_data
        self.mock_setup_task(mock_search, mock_env, mock_user_env, mock_task, mock_sess, project_data, task_data)
        worktree_path = tmp_path / "existing"

        with (
            patch("demetra.workflows.setup.get_worktree_path", return_value=worktree_path),
            patch("demetra.workflows.setup.git_worktree_exists", return_value=True),
            patch("demetra.workflows.setup.git_worktree_has_operation", new_callable=AsyncMock, return_value=False),
        ):
            result = await setup_workflow("demetra", auto_mode=False)

        assert result is not None
        assert result.worktree_path == worktree_path
        mock_pull.assert_not_awaited()
        mock_wt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_setup_workflow_recreates_worktree_with_unfinished_operation(
        self, mock_setup_deps, setup_data, tmp_path
    ):
        (
            mock_search,
            mock_env,
            mock_user_env,
            _mock_venv,
            mock_task,
            mock_sess,
            mock_pull,
            mock_wt,
        ) = mock_setup_deps
        project_data, task_data = setup_data
        self.mock_setup_task(mock_search, mock_env, mock_user_env, mock_task, mock_sess, project_data, task_data)
        created = tmp_path / "created"
        mock_wt.return_value = created

        with (
            patch("demetra.workflows.setup.get_worktree_path", return_value=tmp_path / "existing"),
            patch("demetra.workflows.setup.git_worktree_exists", return_value=True),
            patch("demetra.workflows.setup.git_worktree_has_operation", new_callable=AsyncMock, return_value=True),
        ):
            result = await setup_workflow("demetra", auto_mode=False)

        assert result is not None
        assert result.worktree_path == created
        mock_pull.assert_awaited_once()
        mock_wt.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_workflow_drops_and_recreates_when_cleanup_enabled(self, mock_setup_deps, setup_data, tmp_path):
        (
            mock_search,
            mock_env,
            mock_user_env,
            _mock_venv,
            mock_task,
            mock_sess,
            mock_pull,
            mock_wt,
        ) = mock_setup_deps
        project_data, task_data = setup_data
        self.mock_setup_task(mock_search, mock_env, mock_user_env, mock_task, mock_sess, project_data, task_data)
        created = tmp_path / "created"
        mock_wt.return_value = created

        with (
            patch.dict("demetra.workflows.setup.FEATURES", {"is_worktree_cleanup_enabled": True}),
            patch("demetra.workflows.setup.get_worktree_path", return_value=tmp_path / "existing"),
            patch("demetra.workflows.setup.git_worktree_exists", return_value=True),
            patch("demetra.workflows.setup.git_worktree_drop", new_callable=AsyncMock) as mock_drop,
        ):
            result = await setup_workflow("demetra", auto_mode=False)

        assert result is not None
        assert result.worktree_path == created
        mock_drop.assert_awaited_once()
        mock_pull.assert_awaited_once()
        mock_wt.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_research_task_always_pulls(self, mock_setup_deps, setup_data, tmp_path):
        (
            mock_search,
            mock_env,
            mock_user_env,
            _mock_venv,
            mock_task,
            mock_sess,
            mock_pull,
            mock_wt,
        ) = mock_setup_deps
        project_data, task_data = setup_data
        self.mock_setup_task(mock_search, mock_env, mock_user_env, mock_task, mock_sess, project_data, task_data)

        with (
            patch("demetra.workflows.setup.is_research_task", return_value=True),
            patch("demetra.workflows.setup.get_worktree_path", return_value=tmp_path / "existing"),
            patch("demetra.workflows.setup.git_worktree_exists", return_value=True),
            patch("demetra.workflows.setup.git_worktree_drop", new_callable=AsyncMock) as mock_drop,
        ):
            result = await setup_workflow("demetra", auto_mode=False)

        assert result is not None
        assert result.is_research is True
        assert result.worktree_path == project_data["local_path"]
        mock_pull.assert_awaited_once()
        mock_drop.assert_not_awaited()
        mock_wt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_setup_workflow_project_not_found(self, mock_search_projects):
        mock_search_projects.return_value = []
        result = await setup_workflow("nonexistent", auto_mode=False)
        assert result is None

    @pytest.mark.asyncio
    async def test_setup_workflow_multiple_projects_found(self, faker, mock_search_projects):
        project_data = {
            "id": str(uuid4()),
            "user_id": str(uuid4()),
            "linear_project_id": str(uuid4()),
            "name": "demetra",
            "state": "active",
            "repository_url": "https://github.com/test/demetra",
            "repository_name": "demetra",
            "repository_owner": "test",
            "local_path": f"/tmp/{faker.slug()}",
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
        }
        mock_search_projects.return_value = [project_data, project_data]
        result = await setup_workflow("demetra", auto_mode=False)
        assert result is None


class TestWorkflowPlan:
    @pytest.fixture
    def mock_plan_agent(self):
        with patch("demetra.workflows.plan.opencode_plan_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_read_plan_file(self):
        with patch("demetra.workflows.plan.read_plan_file", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_extract_questions(self):
        with patch("demetra.workflows.plan.extract_questions", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_save_session(self):
        with patch("demetra.workflows.plan.save_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.mark.asyncio
    async def test_run_plan_step_compiles_answers_and_resumes_the_plan_session(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        question = ChatMessage(
            id="q1",
            task_id="CH-1",
            body="## Question:\nWhich database?",
            created_at=datetime.now().isoformat(),
            is_system=True,
            kind="question",
        )
        answer = ChatMessage(
            id="a1",
            task_id="CH-1",
            body="Postgres",
            created_at=datetime.now().isoformat(),
            related_id="q1",
            kind="answer",
        )
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=Chat(id="CH-1", identifier="CH-1", title="Test chat", description="Build it"),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="CH-1",
                session_id="ses-1",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = []

        with (
            patch(
                "demetra.workflows.plan.list_chat_messages",
                new_callable=AsyncMock,
                return_value=[question, answer],
            ),
            patch("demetra.workflows.plan.mark_messages_added_to_context", new_callable=AsyncMock) as mock_mark,
        ):
            result = await run_plan_step(context)

        assert result == "build plan"
        prompt = mock_plan_agent.call_args.kwargs["task"]
        assert "Answers to your questions:" in prompt
        assert "1. Question: Which database?\n   Answer: Postgres" in prompt
        assert mock_plan_agent.call_args.kwargs["session_id"] == "ses-1"
        mock_mark.assert_awaited_once_with(message_ids=["q1", "a1"])

    @pytest.mark.asyncio
    async def test_run_plan_step_keeps_answers_when_the_plan_output_is_invalid(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        question = ChatMessage(
            id="q1",
            task_id="CH-1",
            body="## Question:\nWhich database?",
            created_at=datetime.now().isoformat(),
            is_system=True,
            kind="question",
        )
        answer = ChatMessage(
            id="a1",
            task_id="CH-1",
            body="Postgres",
            created_at=datetime.now().isoformat(),
            related_id="q1",
            kind="answer",
        )
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=Chat(id="CH-1", identifier="CH-1", title="Test chat", description="Build it"),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="CH-1",
                session_id="ses-1",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_plan_agent.return_value = (0, "no plan header", "")
        mock_read_plan_file.side_effect = PlanError("Plan file is missing the '## Implementation Plan' section")

        with (
            patch(
                "demetra.workflows.plan.list_chat_messages",
                new_callable=AsyncMock,
                return_value=[question, answer],
            ),
            patch("demetra.workflows.plan.mark_messages_added_to_context", new_callable=AsyncMock) as mock_mark,
            patch("demetra.workflows.plan.notify_message", new_callable=AsyncMock),
            pytest.raises(AutoCancelledError),
        ):
            await run_plan_step(context)

        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_plan_step_keeps_answers_when_question_extraction_fails(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        question = ChatMessage(
            id="q1",
            task_id="CH-1",
            body="## Question:\nWhich database?",
            created_at=datetime.now().isoformat(),
            is_system=True,
            kind="question",
        )
        answer = ChatMessage(
            id="a1",
            task_id="CH-1",
            body="Postgres",
            created_at=datetime.now().isoformat(),
            related_id="q1",
            kind="answer",
        )
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=Chat(id="CH-1", identifier="CH-1", title="Test chat", description="Build it"),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="CH-1",
                session_id="ses-1",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.side_effect = PlanError("The question extraction was truncated")

        with (
            patch(
                "demetra.workflows.plan.list_chat_messages",
                new_callable=AsyncMock,
                return_value=[question, answer],
            ),
            patch("demetra.workflows.plan.mark_messages_added_to_context", new_callable=AsyncMock) as mock_mark,
            pytest.raises(PlanError),
        ):
            await run_plan_step(context)

        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_plan_step_returns_build_plan(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_plan_agent.return_value = (
            0,
            f"## Implementation Plan\n{faker.text()}",
            "",
        )
        mock_read_plan_file.return_value = "build plan content"
        mock_extract_questions.return_value = []

        result = await run_plan_step(context)

        assert result == "build plan content"

    @pytest.mark.asyncio
    async def test_run_plan_step_passes_agent_questions_to_extraction(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        question = "Should the retry use run_command?"
        mock_plan_agent.return_value = (
            0,
            f"## Implementation Plan\nShort summary.\n1. {question}\n{PLAN_HAS_QUESTIONS}",
            "",
        )
        mock_read_plan_file.return_value = "build plan content"
        mock_extract_questions.return_value = [question]

        with patch("demetra.workflows.plan.user_input", new_callable=AsyncMock) as mock_user_input:
            mock_user_input.return_value = ("1", None)
            result = await run_plan_step(context)

        assert result == "build plan content"
        extracted_input = mock_extract_questions.call_args.kwargs["plan_output"]
        assert "build plan content" in extracted_input
        assert question in extracted_input

    @pytest.mark.asyncio
    async def test_run_plan_step_empty_plan_returns_none(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_plan_agent.return_value = (
            0,
            f"## Implementation Plan\n{faker.text()}",
            "",
        )
        mock_read_plan_file.return_value = None

        result = await run_plan_step(context)

        assert result is None

    @pytest.mark.asyncio
    async def test_run_plan_step_moves_to_awaiting_input_on_summarization_failure(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
    ):
        with (
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_post_comment,
            patch(
                "demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock
            ) as mock_update_ticket_status,
            patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock) as mock_update_session_step,
            patch.object(
                SessionEnvironment,
                "linear_state",
                return_value="awaiting-input-state-id",
            ),
        ):
            context = Context(
                project=Project(
                    id=str(uuid4()),
                    user_id=str(uuid4()),
                    linear_project_id=str(uuid4()),
                    name="demetra",
                    state="active",
                    repository_url="https://github.com/test/demetra",
                    repository_name="demetra",
                    repository_owner="test",
                    local_path=Path(f"/tmp/{faker.slug()}"),
                    created_at=datetime.now().isoformat(),
                    updated_at=datetime.now().isoformat(),
                ),
                auto_mode=False,
                task=LinearTask(
                    id=str(uuid4()),
                    identifier="MNT-123",
                    title=faker.sentence(),
                    description=faker.text(),
                    priority=1,
                    created_at=datetime.now().isoformat(),
                ),
                branch_name="feature/test",
                worktree_path=Path(f"/tmp/{faker.slug()}"),
                session=None,
            )

            mock_plan_agent.return_value = (0, faker.text(), "")
            mock_read_plan_file.side_effect = PlanError("Failed to summarize the build plan")

            with pytest.raises(AutoCancelledError):
                await run_plan_step(context)

            mock_post_comment.assert_awaited_once()
            mock_update_ticket_status.assert_awaited_once_with(
                task_id=context.task.id, state_id="awaiting-input-state-id"
            )
            # The session step stays unpublished: chat-mode cleanup releases it after the worktree.
            mock_update_session_step.assert_awaited_once_with(task_id=context.task.id, step="plan")

    @pytest.mark.asyncio
    async def test_run_plan_step_returns_build_plan_when_agent_stdout_is_empty(
        self,
        faker,
        tmp_path,
        monkeypatch,
        mock_plan_agent,
        mock_extract_questions,
        mock_save_session,
    ):
        monkeypatch.setattr("demetra.services.runtime.plan_file.PLAN_FILE_PATH", tmp_path)
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        async def _write_plan_and_stay_silent(**kwargs):
            write_plan_file_sync(path=kwargs["plan_file"], content="## Implementation Plan\n1. Do the work.\n")
            return 0, "  \n\t\n  ", ""

        mock_plan_agent.side_effect = _write_plan_and_stay_silent
        mock_extract_questions.return_value = []

        with patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock):
            result = await run_plan_step(context=context)

        assert result == "## Implementation Plan\n1. Do the work."
        assert mock_extract_questions.call_args.kwargs["plan_output"] == "## Implementation Plan\n1. Do the work."

    @pytest.mark.asyncio
    async def test_run_plan_step_empty_agent_output_without_plan_file_moves_to_awaiting_input(
        self,
        faker,
        tmp_path,
        monkeypatch,
        mock_plan_agent,
    ):
        monkeypatch.setattr("demetra.services.runtime.plan_file.PLAN_FILE_PATH", tmp_path)
        with (
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_post_comment,
            patch(
                "demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock
            ) as mock_update_ticket_status,
            patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock) as mock_update_session_step,
            patch.object(
                SessionEnvironment,
                "linear_state",
                return_value="awaiting-input-state-id",
            ),
        ):
            context = Context(
                project=Project(
                    id=str(uuid4()),
                    user_id=str(uuid4()),
                    linear_project_id=str(uuid4()),
                    name="demetra",
                    state="active",
                    repository_url="https://github.com/test/demetra",
                    repository_name="demetra",
                    repository_owner="test",
                    local_path=Path(f"/tmp/{faker.slug()}"),
                    created_at=datetime.now().isoformat(),
                    updated_at=datetime.now().isoformat(),
                ),
                auto_mode=False,
                task=LinearTask(
                    id=str(uuid4()),
                    identifier="MNT-123",
                    title=faker.sentence(),
                    description=faker.text(),
                    priority=1,
                    created_at=datetime.now().isoformat(),
                ),
                branch_name="feature/test",
                worktree_path=Path(f"/tmp/{faker.slug()}"),
                session=None,
            )

            mock_plan_agent.return_value = (0, "  \n\t\n  ", "")

            with pytest.raises(AutoCancelledError):
                await run_plan_step(context=context)

            mock_post_comment.assert_awaited_once()
            assert "Plan file was not written" in mock_post_comment.call_args.kwargs["body"]
            mock_update_ticket_status.assert_awaited_once_with(
                task_id=context.task.id, state_id="awaiting-input-state-id"
            )
            mock_update_session_step.assert_awaited_once_with(task_id=context.task.id, step="plan")

    @pytest.mark.asyncio
    async def test_run_plan_step_output_missing_plan_header_moves_to_awaiting_input(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
    ):
        with (
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as mock_post_comment,
            patch(
                "demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock
            ) as mock_update_ticket_status,
            patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock) as mock_update_session_step,
            patch.object(
                SessionEnvironment,
                "linear_state",
                return_value="awaiting-input-state-id",
            ),
        ):
            context = Context(
                project=Project(
                    id=str(uuid4()),
                    user_id=str(uuid4()),
                    linear_project_id=str(uuid4()),
                    name="demetra",
                    state="active",
                    repository_url="https://github.com/test/demetra",
                    repository_name="demetra",
                    repository_owner="test",
                    local_path=Path(f"/tmp/{faker.slug()}"),
                    created_at=datetime.now().isoformat(),
                    updated_at=datetime.now().isoformat(),
                ),
                auto_mode=False,
                task=LinearTask(
                    id=str(uuid4()),
                    identifier="MNT-123",
                    title=faker.sentence(),
                    description=faker.text(),
                    priority=1,
                    created_at=datetime.now().isoformat(),
                ),
                branch_name="feature/test",
                worktree_path=Path(f"/tmp/{faker.slug()}"),
                session=None,
            )

            mock_plan_agent.return_value = (0, faker.text(), "")
            mock_read_plan_file.side_effect = PlanError("Plan file is missing the '## Implementation Plan' section")

            with pytest.raises(AutoCancelledError):
                await run_plan_step(context)

            mock_read_plan_file.assert_awaited_once()
            mock_post_comment.assert_awaited_once()
            mock_update_ticket_status.assert_awaited_once_with(
                task_id=context.task.id, state_id="awaiting-input-state-id"
            )
            # The session step stays unpublished: chat-mode cleanup releases it after the worktree.
            mock_update_session_step.assert_awaited_once_with(task_id=context.task.id, step="plan")


class TestWorkflowResolve:
    @pytest.fixture
    def mock_resolve_agent(self):
        with patch("demetra.workflows.resolve.opencode_resolve_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_prompt(self):
        with patch("demetra.workflows.resolve.get_prompt", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_resolve_deps(self, mock_resolve_agent, mock_get_prompt):
        return mock_resolve_agent, mock_get_prompt

    @pytest.mark.asyncio
    async def test_run_resolve_step_uses_new_session(self, faker, mock_resolve_deps):

        mock_agent, mock_prompt = mock_resolve_deps
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_agent.return_value = (0, "answers", None)
        mock_prompt.return_value = "prompt text"

        await run_resolve_step(context=context, original_task="task", questions=["q?"])

        call_kwargs = mock_agent.call_args.kwargs
        assert "session_id" not in call_kwargs or call_kwargs.get("session_id") is None

    @pytest.mark.asyncio
    async def test_run_resolve_step_raises_on_nonzero_exit(self, faker, mock_resolve_deps):
        mock_agent, mock_prompt = mock_resolve_deps
        context = _plan_questions_context(faker)
        mock_agent.return_value = (1, "partial answer", "unexpected failure")
        mock_prompt.return_value = "prompt text"

        with (
            patch("demetra.workflows.resolve.capture_agent_session", new_callable=AsyncMock) as mock_capture,
            pytest.raises(PlanError),
        ):
            await run_resolve_step(context=context, original_task="task", questions=["q?"])

        mock_capture.assert_not_awaited()


def _plan_questions_context(faker) -> Context:
    """Build the Linear context the plan-questions tests drive."""
    return Context(
        project=Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=str(uuid4()),
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        ),
        auto_mode=True,
        task=LinearTask(
            id=str(uuid4()),
            identifier="MNT-123",
            title=faker.sentence(),
            description=faker.text(),
            priority=1,
            created_at=datetime.now().isoformat(),
        ),
        branch_name="feature/test",
        worktree_path=Path(f"/tmp/{faker.slug()}"),
        session=None,
    )


class TestWorkflowPlanLoop:
    @pytest.fixture
    def mock_plan_agent(self):
        with patch("demetra.workflows.plan.opencode_plan_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_read_plan_file(self):
        with patch("demetra.workflows.plan.read_plan_file", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_extract_questions(self):
        with patch("demetra.workflows.plan.extract_questions", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_resolve_step(self):
        with patch("demetra.workflows.plan.run_resolve_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_save_session(self):
        with patch("demetra.workflows.plan.save_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_post_comment(self):
        with patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_update_ticket_status(self):
        with patch("demetra.workflows.notifications.update_ticket_status", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_update_session_research_report(self):
        with patch(
            "demetra.workflows.research.update_session_research_report",
            new_callable=AsyncMock,
        ) as m:
            yield m

    @pytest.fixture
    def mock_update_session_step(self):
        with patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_max_plan_attempts_3(self):
        with patch("demetra.workflows.plan.MAX_ATTEMPTS", {"plan": 3}):
            yield

    @pytest.fixture
    def mock_max_plan_attempts_2(self):
        with patch("demetra.workflows.plan.MAX_ATTEMPTS", {"plan": 2}):
            yield

    @pytest.fixture
    def mock_clear_session_build_plan(self):
        with patch("demetra.workflows.plan.clear_session_build_plan", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture(autouse=True)
    def _auto_mock_update_session_step(self, mock_update_session_step):
        pass

    @pytest.fixture(autouse=True)
    def _mock_empty_user_environment(self):
        with patch(
            "demetra.services.linear.get_user_environments_decrypted",
            new_callable=AsyncMock,
            return_value={},
        ):
            yield

    @pytest.fixture
    def mock_plan_loop_base(
        self,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        return (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            mock_save_session,
        )

    @pytest.mark.asyncio
    async def test_plan_loop_calls_resolve_and_revalidates(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_max_plan_attempts_3,
    ):
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        plan_outputs = [
            (
                0,
                "Plan v1\n## Implementation Plan\ncontent\nPlease check my questions above.",
                None,
            ),
            (0, "Plan v2\n## Implementation Plan\nReady to proceed to build.", None),
        ]
        plan_calls = []

        async def mock_plan_side_effect(*args, **kwargs):
            plan_calls.append(kwargs.get("task", ""))
            if plan_calls and "Resolved Answers" in plan_calls[-1]:
                return plan_outputs[1]
            return plan_outputs[0]

        read_plan_results = ["build plan v1", "build plan v2"]
        extract_question_results = [["How does X work?"], []]

        mock_plan_agent.side_effect = mock_plan_side_effect
        mock_read_plan_file.side_effect = read_plan_results
        mock_extract_questions.side_effect = extract_question_results
        mock_run_resolve_step.return_value = "resolved answers"

        result = await run_plan_step(context)

        assert result == "build plan v2"
        assert mock_run_resolve_step.call_count == 1
        assert len(plan_calls) == 2
        assert "Resolved Answers" in plan_calls[1]

    @pytest.mark.asyncio
    async def test_plan_loop_resumes_the_session_of_the_current_iteration(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_max_plan_attempts_3,
    ):
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses-stale",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

        mock_plan_agent.return_value = (0, "Plan\n## Implementation Plan\ncontent", None)
        mock_read_plan_file.side_effect = ["build plan v1", "build plan v2"]
        mock_extract_questions.side_effect = [["How does X work?"], []]
        mock_run_resolve_step.return_value = "resolved answers"
        mock_save_session.return_value = context.session

        with patch(
            "demetra.workflows.plan.capture_agent_session",
            new_callable=AsyncMock,
            return_value=SessionHistory(
                id=str(uuid4()),
                session_id="ses-new",
                step="plan",
                created_at=datetime.now().isoformat(),
                task_id="TASK-1",
            ),
        ):
            result = await run_plan_step(context)

        assert result == "build plan v2"
        assert mock_plan_agent.await_count == 2
        assert mock_plan_agent.await_args_list[0].kwargs["session_id"] is None
        assert mock_plan_agent.await_args_list[1].kwargs["session_id"] == "ses-new"

    @pytest.mark.asyncio
    async def test_plan_loop_starts_fresh_when_the_capture_fails(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_max_plan_attempts_3,
    ):
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses-stale",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

        mock_plan_agent.return_value = (0, "Plan\n## Implementation Plan\ncontent", None)
        mock_read_plan_file.side_effect = ["build plan v1", "build plan v2"]
        mock_extract_questions.side_effect = [["How does X work?"], []]
        mock_run_resolve_step.return_value = "resolved answers"
        mock_save_session.return_value = context.session

        result = await run_plan_step(context)

        assert result == "build plan v2"
        assert mock_plan_agent.await_count == 2
        assert mock_plan_agent.await_args_list[1].kwargs["session_id"] is None

    @pytest.mark.asyncio
    async def test_every_fresh_plan_run_gets_its_own_title(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_max_plan_attempts_3,
    ):
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses-stale",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

        mock_plan_agent.return_value = (0, "Plan\n## Implementation Plan\ncontent", None)
        mock_read_plan_file.side_effect = ["build plan v1", "build plan v2"]
        mock_extract_questions.side_effect = [["How does X work?"], []]
        mock_run_resolve_step.return_value = "resolved answers"
        mock_save_session.return_value = context.session

        with patch("demetra.workflows.plan.capture_agent_session", new_callable=AsyncMock, return_value=None):
            await run_plan_step(context)

        titles = [call.kwargs["task_title"] for call in mock_plan_agent.await_args_list]
        assert len(titles) == 2
        assert titles[0] != titles[1]
        assert all(title.startswith(context.task.full_title) for title in titles)

    @pytest.mark.asyncio
    async def test_a_resumed_plan_run_captures_the_session_it_resumed(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
    ):
        question = ChatMessage(
            id="q1",
            task_id="CH-1",
            body="## Question:\nWhich database?",
            created_at=datetime.now().isoformat(),
            is_system=True,
            kind="question",
        )
        answer = ChatMessage(
            id="a1",
            task_id="CH-1",
            body="Postgres",
            created_at=datetime.now().isoformat(),
            related_id="q1",
            kind="answer",
        )
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=Chat(id="CH-1", identifier="CH-1", title="Test chat", description="Build it"),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="CH-1",
                session_id="ses-1",
                build_plan="",
                posted_to_linear=False,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = []
        mock_save_session.return_value = context.session

        with (
            patch(
                "demetra.workflows.plan.list_chat_messages",
                new_callable=AsyncMock,
                return_value=[question, answer],
            ),
            patch("demetra.workflows.plan.mark_messages_added_to_context", new_callable=AsyncMock),
            patch(
                "demetra.workflows.plan.capture_agent_session",
                new_callable=AsyncMock,
                return_value=None,
            ) as mock_capture,
        ):
            await run_plan_step(context)

        assert mock_capture.await_args is not None
        assert mock_capture.await_args.kwargs["session_id"] == "ses-1"

    @pytest.mark.asyncio
    async def test_plan_loop_max_attempts_raises(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_max_plan_attempts_2,
    ):

        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]
        mock_run_resolve_step.return_value = "answers"

        with pytest.raises(InfiniteLoopError):
            await run_plan_step(context)

        assert mock_run_resolve_step.call_count == 1

    @pytest.mark.asyncio
    async def test_plan_loop_disabled_uses_linear_auto_mode(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_post_comment,
        mock_update_ticket_status,
    ):

        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]

        with pytest.raises(AutoCancelledError):
            await run_plan_step(context)

        mock_run_resolve_step.assert_not_called()

    @pytest.mark.asyncio
    async def test_plan_loop_disabled_sets_session_awaiting_input(
        self,
        faker,
        mock_plan_loop_base,
        mock_run_resolve_step,
        mock_post_comment,
        mock_update_ticket_status,
        mock_update_session_step,
    ):

        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            plan_loop=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]

        with pytest.raises(AutoCancelledError):
            await run_plan_step(context)

        # The session step stays unpublished: chat-mode cleanup releases it after the worktree.
        mock_update_session_step.assert_awaited_once_with(task_id=context.task.id, step="plan")

    @pytest.mark.asyncio
    async def test_plan_questions_move_the_ticket_to_the_named_awaiting_input_column(
        self,
        faker,
        mock_plan_loop_base,
        mock_post_comment,
        mock_update_ticket_status,
    ):
        """A mis-pointed LINEAR_STATE_AWAITING_INPUT_ID must not park the ticket
        in another column: the questions path resolves the Awaiting Input column."""
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = _plan_questions_context(faker)
        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]

        with (
            patch.object(SessionEnvironment, "linear_state", return_value="state-failed"),
            patch.object(SessionEnvironment, "linear_value", return_value="team-123"),
            patch(
                "demetra.services.linear.states.fetch_team_states",
                new_callable=AsyncMock,
                return_value=[
                    LinearState(id="state-failed", name="Failed", type="started"),
                    LinearState(id="state-awaiting", name="Awaiting Input", type="started"),
                ],
            ),
            patch("demetra.workflows.notifications.print_message") as mock_print_message,
        ):
            with pytest.raises(AutoCancelledError):
                await run_plan_step(context)

        mock_update_ticket_status.assert_awaited_once_with(task_id=context.task.id, state_id="state-awaiting")
        messages = [call.args[0] for call in mock_print_message.call_args_list]
        assert any("'Failed'" in message and "'Awaiting Input'" in message for message in messages)

    @pytest.mark.asyncio
    async def test_plan_questions_refuse_a_mis_pointed_id_when_the_column_is_missing(
        self,
        faker,
        mock_plan_loop_base,
        mock_post_comment,
        mock_update_ticket_status,
        mock_clear_session_build_plan,
    ):
        """When the team has no Awaiting Input column, a configured id known to
        point at another column must leave the ticket alone for manual recovery."""
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = _plan_questions_context(faker)
        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]

        with (
            patch.object(SessionEnvironment, "linear_state", return_value="state-failed"),
            patch.object(SessionEnvironment, "linear_value", return_value="team-123"),
            patch(
                "demetra.services.linear.states.fetch_team_states",
                new_callable=AsyncMock,
                return_value=[LinearState(id="state-failed", name="Failed", type="started")],
            ),
            patch("demetra.workflows.notifications.print_message"),
        ):
            with pytest.raises(AwaitingInputError):
                await run_plan_step(context)

        mock_update_ticket_status.assert_not_awaited()
        bodies = [call.kwargs["body"] for call in mock_post_comment.call_args_list]
        assert any("Move it manually" in body for body in bodies)
        mock_clear_session_build_plan.assert_awaited_once_with(task_id=context.task.id)

    @pytest.mark.asyncio
    async def test_plan_questions_fail_the_run_when_the_move_is_rejected(
        self,
        faker,
        mock_plan_loop_base,
        mock_post_comment,
        mock_update_ticket_status,
        mock_clear_session_build_plan,
    ):
        """A rejected move must stop the run, leave the ticket for manual
        recovery, and discard the plan so a later run replans."""
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = _plan_questions_context(faker)
        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]
        mock_update_ticket_status.return_value = False

        with pytest.raises(AwaitingInputError):
            await run_plan_step(context)

        bodies = [call.kwargs["body"] for call in mock_post_comment.call_args_list]
        assert any("Move it manually" in body for body in bodies)
        mock_clear_session_build_plan.assert_awaited_once_with(task_id=context.task.id)

    @pytest.mark.asyncio
    async def test_plan_questions_fail_the_run_on_a_linear_transport_error(
        self,
        faker,
        mock_plan_loop_base,
        mock_post_comment,
        mock_update_ticket_status,
        mock_clear_session_build_plan,
    ):
        """A LinearError raised by the status update must reach the caller, so the
        ticket is left for manual recovery and the plan is discarded."""
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = _plan_questions_context(faker)
        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]
        mock_update_ticket_status.side_effect = LinearError("Linear API error: timeout")

        with pytest.raises(AwaitingInputError):
            await run_plan_step(context)

        mock_clear_session_build_plan.assert_awaited_once_with(task_id=context.task.id)

    @pytest.mark.asyncio
    async def test_plan_questions_fail_the_run_when_the_recovery_comment_fails(
        self,
        faker,
        mock_plan_loop_base,
        mock_post_comment,
        mock_update_ticket_status,
        mock_clear_session_build_plan,
    ):
        """A failed recovery comment must not mask the rejected move: the run
        still stops for manual recovery."""
        (
            mock_plan_agent,
            mock_read_plan_file,
            mock_extract_questions,
            _mock_save_session,
        ) = mock_plan_loop_base
        context = _plan_questions_context(faker)
        mock_plan_agent.return_value = (
            0,
            "Plan\n## Implementation Plan\ncontent\nPlease check my questions above.",
            None,
        )
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["What is X?"]
        mock_update_ticket_status.return_value = False
        mock_post_comment.side_effect = [f"comment-{uuid4().hex[:8]}", LinearError("Linear API error: timeout")]

        with pytest.raises(AwaitingInputError):
            await run_plan_step(context)

        assert mock_post_comment.await_count == 2
        mock_clear_session_build_plan.assert_awaited_once_with(task_id=context.task.id)


class TestWorkflowBuild:
    @pytest.fixture(autouse=True)
    def mock_git_add_all(self):
        with patch("demetra.workflows.build.git_add_all", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_build_agent(self):
        with patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_review_agents(self):
        with patch("demetra.workflows.build.run_review_agents", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_validate_agent(self):
        with patch("demetra.workflows.build.run_validate_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_lint_and_test(self):
        with patch("demetra.workflows.build.run_lint_and_test", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_user_input(self):
        with patch("demetra.workflows.build.user_input", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_bump_version(self):
        with patch("demetra.workflows.build.bump_project_version", return_value="1.15.0") as m:
            yield m

    @pytest.fixture
    def mock_update_session_step(self):
        with patch("demetra.workflows.build.update_session_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.mark.asyncio
    async def test_run_build_step_starts_fresh_when_stored_session_id_is_empty(
        self,
        faker,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_user_input.return_value = ("1", None)

        await run_build_step("test build plan", context)

        assert mock_build_agent.await_count == 1
        call_kwargs = mock_build_agent.await_args.kwargs
        assert call_kwargs["session_id"] is None
        assert call_kwargs["fork"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("origin_step", "expected_fork"), [("plan", True), ("build", False), (None, True)])
    async def test_run_build_step_forks_only_a_plan_session(
        self,
        faker,
        origin_step,
        expected_fork,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses_primary",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )
        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_user_input.return_value = ("1", None)

        with patch(
            "demetra.workflows.build.get_primary_agent_session_origin_step",
            new_callable=AsyncMock,
            return_value=origin_step,
        ):
            await run_build_step("test build plan", context)

        call_kwargs = mock_build_agent.await_args.kwargs
        assert call_kwargs["session_id"] == "ses_primary"
        assert call_kwargs["fork"] is expected_fork

    @pytest.mark.asyncio
    async def test_run_build_step_validate_failures_do_not_exhaust_review_budget(
        self,
        faker,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        missing_items = "Plan step 1: Add endpoint — not implemented (no corresponding change in diff)"
        mock_build_agent.return_value = (0, "", "")
        # More validate failures than the review budget: the review step must
        # still run once instead of being starved by validate retries.
        mock_run_validate_agent.side_effect = [missing_items] * 11 + [None]
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_user_input.return_value = ("1", None)

        with patch("demetra.workflows.build.MAX_ATTEMPTS", {"build": 50, "review": 10}):
            result = await run_build_step("test build plan", context)

        assert result is None
        assert mock_run_validate_agent.call_count == 12
        assert mock_run_review_agents.call_count == 1
        assert mock_build_agent.call_count == 12

    @pytest.mark.asyncio
    async def test_run_build_step_skips_review_when_durable_budget_is_exhausted(
        self,
        faker,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                review_attempts=5,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_user_input.return_value = ("1", None)

        with patch("demetra.workflows.build.MAX_ATTEMPTS", {"build": 3, "review": 5}):
            result = await run_build_step("test build plan", context)

        assert result is None
        mock_run_review_agents.assert_not_awaited()
        assert mock_build_agent.call_count == 1

    @pytest.mark.asyncio
    async def test_run_build_step_counts_applied_review_rounds_durably(
        self,
        faker,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.side_effect = ["Fix the review comments", None]
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_user_input.return_value = ("1", None)

        with patch("demetra.workflows.build.increment_review_attempts", new_callable=AsyncMock) as mock_increment:
            result = await run_build_step("test build plan", context)

        assert result is None
        assert mock_build_agent.call_count == 2
        mock_increment.assert_awaited_once_with(task_id=context.task.id)

    @pytest.mark.asyncio
    async def test_run_build_step_retries_when_lint_fails_without_output(
        self,
        faker,
        mock_build_agent,
        mock_run_review_agents,
        mock_run_validate_agent,
        mock_run_lint_and_test,
        mock_user_input,
        mock_bump_version,
    ):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.side_effect = [
            LintTestResult(has_errors=True, errors="", ran_pytest=True),
            LintTestResult(has_errors=False, errors=None, ran_pytest=True),
        ]
        mock_user_input.return_value = ("1", None)

        await run_build_step("test build plan", context)

        assert mock_build_agent.await_count == 2
        second_task = mock_build_agent.await_args_list[1].kwargs["task"]
        assert "no captured output" in second_task


class TestBuildFixPass:
    """Covers the fix pass that runs the suite after the concurrent build."""

    @pytest.fixture
    def mock_run_lint_and_test(self):
        with patch("demetra.workflows.build.run_lint_and_test", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_is_package_installed(self):
        with patch("demetra.workflows.build.is_package_installed", new_callable=AsyncMock) as m:
            m.return_value = True
            yield m

    @pytest.fixture
    def mock_print_message(self):
        with patch("demetra.workflows.build.print_message") as m:
            yield m

    @pytest.fixture
    def mock_pytest_enabled(self):
        with patch.dict("demetra.workflows.build.FEATURES", {"is_pytest_enabled": True}):
            yield

    def make_context(self, faker) -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses_primary",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

    @pytest.mark.asyncio
    async def test_a_skipped_check_is_not_reported_as_a_pass(
        self,
        faker,
        mock_run_lint_and_test,
        mock_is_package_installed,
        mock_print_message,
        mock_pytest_enabled,
    ):
        context = self.make_context(faker)
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=False)

        result = await run_build_fix_pass(context=context)

        assert result is True
        messages = [call.args[0] for call in mock_print_message.call_args_list]
        assert not any("Tests pass" in message for message in messages)
        assert any("skipped" in message for message in messages)

    @pytest.mark.asyncio
    async def test_a_run_that_exited_zero_is_reported_as_a_pass(
        self,
        faker,
        mock_run_lint_and_test,
        mock_is_package_installed,
        mock_print_message,
        mock_pytest_enabled,
    ):
        context = self.make_context(faker)
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

        result = await run_build_fix_pass(context=context)

        assert result is True
        messages = [call.args[0] for call in mock_print_message.call_args_list]
        assert any("Tests pass" in message for message in messages)


class TestPrimarySessionPromotion:
    """Covers which session the workflow resumes after a build."""

    def make_context(self, faker, test_plan: str | None = "plan") -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses_primary",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                test_plan=test_plan,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

    @pytest.mark.asyncio
    async def test_a_failed_feature_agent_does_not_become_the_primary_session(self, faker):
        context = self.make_context(faker)

        with (
            patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as mock_build,
            patch("demetra.workflows.build.opencode_tests_agent", new_callable=AsyncMock) as mock_tests,
            patch("demetra.workflows.build.promote_agent_session", new_callable=AsyncMock) as mock_promote,
            patch(
                "demetra.workflows.build.get_primary_agent_session_origin_step",
                new_callable=AsyncMock,
                return_value="plan",
            ),
        ):
            mock_build.return_value = (1, "", "boom")
            mock_tests.return_value = (0, "", "")

            with pytest.raises(BuildError):
                await run_feature_and_tests_agents(context=context, build_plan="plan", is_first_build=True)

        mock_promote.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_successful_build_promotes_its_session(self, faker):
        context = self.make_context(faker)

        with (
            patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as mock_build,
            patch("demetra.workflows.build.opencode_tests_agent", new_callable=AsyncMock) as mock_tests,
            patch("demetra.workflows.build.promote_agent_session", new_callable=AsyncMock) as mock_promote,
            patch(
                "demetra.workflows.build.capture_agent_session",
                new_callable=AsyncMock,
                return_value=SessionHistory(
                    id=str(uuid4()),
                    session_id="ses_fork",
                    step="build",
                    created_at=datetime.now().isoformat(),
                    task_id="TASK-1",
                ),
            ),
            patch(
                "demetra.workflows.build.get_primary_agent_session_origin_step",
                new_callable=AsyncMock,
                return_value="plan",
            ),
        ):
            mock_build.return_value = (0, "", "")
            mock_tests.return_value = (0, "", "")

            await run_feature_and_tests_agents(context=context, build_plan="plan", is_first_build=True)

        mock_promote.assert_awaited_once_with(task_id=context.task.id, session_id="ses_fork")


class TestConcurrentAgentStatus:
    """Covers the active-agent steps the concurrent workflows publish."""

    def make_context(self, faker, *, test_plan: str | None = "plan") -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses_primary",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                test_plan=test_plan,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

    @pytest.fixture
    def mock_build_agent(self):
        with patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as m:
            m.return_value = (0, "", "")
            yield m

    @pytest.fixture
    def mock_tests_agent(self):
        with patch("demetra.workflows.build.opencode_tests_agent", new_callable=AsyncMock) as m:
            m.return_value = (0, "", "")
            yield m

    @pytest.fixture
    def mock_status_publish(self):
        with patch("demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_promote_session(self):
        with (
            patch("demetra.workflows.build.promote_agent_session", new_callable=AsyncMock),
            patch(
                "demetra.workflows.build.get_primary_agent_session_origin_step",
                new_callable=AsyncMock,
                return_value="plan",
            ),
        ):
            yield

    @staticmethod
    def published_states(mock_status_publish) -> list[SessionState]:
        return [call.kwargs["state"] for call in mock_status_publish.await_args_list]

    async def _seed_build_session(self, context: Context) -> None:
        await upsert_pending_session(
            task_id=context.task.id,
            session_id="ses_primary",
            user_id="owner-user",
            name="Concurrent build",
        )
        await update_session_step(task_id=context.task.id, step="build")

    @pytest.mark.asyncio
    async def test_the_concurrent_run_publishes_both_agents_and_clears_them(
        self,
        faker,
        mock_build_agent,
        mock_tests_agent,
        mock_promote_session,
    ):
        context = self.make_context(faker)
        await self._seed_build_session(context)
        in_flight: list[list[str]] = []

        async def build(**kwargs):
            assert mock_status.await_args is not None
            in_flight.append(list(mock_status.await_args.kwargs["state"].active_steps))
            return (0, "", "")

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_status:
            mock_build_agent.side_effect = build
            await run_feature_and_tests_agents(context=context, build_plan="plan", is_first_build=True)

        assert in_flight == [["build", "tests"]]
        published = self.published_states(mock_status)
        assert published, "the concurrent build published no session status"
        assert published[0].step == "build"
        assert published[0].active_steps == ["build", "tests"]
        assert published[-1].step == "build"
        assert list(published[-1].active_steps) == []
        assert not any("tests" in state.active_steps for state in published[1:])

    @pytest.mark.asyncio
    async def test_a_run_without_a_test_plan_never_advertises_the_tests_agent(
        self,
        faker,
        mock_build_agent,
        mock_tests_agent,
        mock_promote_session,
    ):
        context = self.make_context(faker, test_plan=None)
        await self._seed_build_session(context)

        with patch(
            "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
        ) as mock_status:
            await run_feature_and_tests_agents(context=context, build_plan="plan", is_first_build=True)

        mock_tests_agent.assert_not_awaited()
        published = self.published_states(mock_status)
        assert not any("tests" in state.active_steps for state in published)
        assert all(state.active_steps in ([], ["build"]) for state in published)

        state = await get_session_state(task_id=context.task.id)
        assert state is not None
        assert state.step == "build"
        assert list(state.active_steps) == []

    @pytest.mark.asyncio
    async def test_two_review_models_publish_two_entries_and_clear_them(
        self, faker, mock_status_publish, db_task_id: str, db_session_id: str
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id, user_id="owner-user")
        await update_session_step(task_id=db_task_id, step="review")
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )
        in_flight: list[list[str]] = []

        async def review(**kwargs):
            in_flight.append(list(mock_status_publish.await_args.kwargs["state"].active_steps))
            return (0, "Raw review output from agent.", "")

        with (
            patch("demetra.workflows.review.opencode_review_agent", new_callable=AsyncMock) as mock_review,
            patch("demetra.workflows.review.summarize_review", new_callable=AsyncMock, return_value=[]),
            patch("demetra.workflows.review.should_run_coderabbit", return_value=False),
        ):
            mock_review.side_effect = review
            await run_review_agents(Path(f"/tmp/{faker.slug()}"), task_id=db_task_id, environment=environment)

        assert in_flight == [["review", "review"], ["review", "review"]]
        assert list(mock_status_publish.await_args.kwargs["state"].active_steps) == []

    @pytest.mark.asyncio
    async def test_a_single_review_model_publishes_one_entry(
        self, faker, mock_status_publish, db_task_id: str, db_session_id: str
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id, user_id="owner-user")
        await update_session_step(task_id=db_task_id, step="review")
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a"},
            user_environment={},
        )
        in_flight: list[list[str]] = []

        async def review(**kwargs):
            in_flight.append(list(mock_status_publish.await_args.kwargs["state"].active_steps))
            return (0, "Raw review output from agent.", "")

        with (
            patch("demetra.workflows.review.opencode_review_agent", new_callable=AsyncMock) as mock_review,
            patch("demetra.workflows.review.summarize_review", new_callable=AsyncMock, return_value=[]),
            patch("demetra.workflows.review.should_run_coderabbit", return_value=False),
        ):
            mock_review.side_effect = review
            await run_review_agents(Path(f"/tmp/{faker.slug()}"), task_id=db_task_id, environment=environment)

        assert in_flight == [["review"]]
        assert list(mock_status_publish.await_args.kwargs["state"].active_steps) == []

    @pytest.mark.asyncio
    async def test_the_fix_pass_stays_a_single_build_mapped_step(self, faker):
        context = self.make_context(faker)
        await self._seed_build_session(context)
        lint_result = LintTestResult(has_errors=True, errors="assert 1 == 2", ran_pytest=True)
        passing = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

        with (
            patch("demetra.workflows.build.run_lint_and_test", new_callable=AsyncMock) as mock_lint,
            patch("demetra.workflows.build.opencode_build_fix_agent", new_callable=AsyncMock) as mock_fix,
            patch("demetra.workflows.build.opencode_tests_fix_agent", new_callable=AsyncMock) as mock_tests_fix,
            patch("demetra.workflows.build.is_package_installed", new_callable=AsyncMock, return_value=True),
            patch.dict("demetra.workflows.build.FEATURES", {"is_pytest_enabled": True}),
            patch(
                "demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock
            ) as mock_status,
        ):
            mock_lint.side_effect = [lint_result, passing]
            mock_fix.return_value = (0, "", "")

            assert await run_build_fix_pass(context=context) is True

        mock_tests_fix.assert_not_awaited()
        published = self.published_states(mock_status)
        assert published, "the fix pass published no session status"
        assert all(len(state.active_steps) <= 1 for state in published)
        assert not any("tests" in state.active_steps for state in published)
        assert published[-1].step == "fix"


class TestContextCompaction:
    """Tests for check_and_compact_context in build.py."""

    @pytest.fixture
    def mock_opencode_compact_session(self):
        with patch("demetra.workflows.build.opencode_compact_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_get_opencode_session_tokens(self):
        with patch(
            "demetra.workflows.build.get_opencode_session_tokens",
            new_callable=AsyncMock,
        ) as m:
            yield m

    @pytest.fixture
    def mock_opencode_supports_compaction(self):
        with patch(
            "demetra.workflows.build.opencode_supports_compaction",
            new_callable=AsyncMock,
            return_value=True,
        ) as m:
            yield m

    @pytest.fixture
    def mock_threshold(self):
        with patch("demetra.workflows.build.CONTEXT_COMPACTION_THRESHOLD", 100_000):
            yield

    def make_context(self, faker, session_id: str | None = "ses_test123") -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id=session_id,
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            )
            if session_id
            else None,
        )

    @pytest.mark.asyncio
    async def test_logs_compaction_failure(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
    ):
        context = self.make_context(faker)
        mock_opencode_compact_session.return_value = (1, "", "error details")

        await check_and_compact_context(context, 150_000)

        mock_opencode_compact_session.assert_awaited_once()
        mock_get_opencode_session_tokens.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_compact_when_below_threshold(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
    ):
        context = self.make_context(faker)

        await check_and_compact_context(context, 50_000)

        mock_opencode_compact_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_compact_when_context_is_none(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
    ):
        context = self.make_context(faker)

        await check_and_compact_context(context, None)

        mock_opencode_compact_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_compaction_unsupported(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
    ):
        context = self.make_context(faker)
        mock_opencode_supports_compaction.return_value = False

        await check_and_compact_context(context, 150_000)

        mock_opencode_compact_session.assert_not_called()
        mock_get_opencode_session_tokens.assert_not_called()

    @pytest.mark.asyncio
    async def test_re_exports_context_after_compaction(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
    ):
        context = self.make_context(faker)
        mock_opencode_compact_session.return_value = (0, "compacted", "")
        mock_get_opencode_session_tokens.return_value = TokenUsage(input=100, output=50, context=20_000)

        await check_and_compact_context(context, 150_000)

        mock_get_opencode_session_tokens.assert_awaited_once_with(
            target_path=context.worktree_path,
            session_id=context.session_id,
            environment=context.environment,
        )


class TestCompactionReducesContext:
    """Tests that compaction is verified to actually shrink the session context."""

    @pytest.fixture
    def mock_opencode_compact_session(self):
        with patch("demetra.workflows.build.opencode_compact_session", new_callable=AsyncMock) as m:
            m.return_value = (0, "compacted", "")
            yield m

    @pytest.fixture
    def mock_get_opencode_session_tokens(self):
        with patch(
            "demetra.workflows.build.get_opencode_session_tokens",
            new_callable=AsyncMock,
        ) as m:
            yield m

    @pytest.fixture
    def mock_opencode_supports_compaction(self):
        with patch(
            "demetra.workflows.build.opencode_supports_compaction",
            new_callable=AsyncMock,
            return_value=True,
        ) as m:
            yield m

    @pytest.fixture
    def mock_threshold(self):
        with patch("demetra.workflows.build.CONTEXT_COMPACTION_THRESHOLD", 100_000):
            yield

    @pytest.fixture
    def mock_print_message(self):
        with patch("demetra.workflows.build.print_message") as m:
            yield m

    def make_context(self, faker) -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id="TASK-1",
                session_id="ses_test123",
                build_plan="plan",
                posted_to_linear=False,
                step="build",
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
        )

    @staticmethod
    def messages_by_style(mock_print_message) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for call in mock_print_message.call_args_list:
            style = call.kwargs.get("style")
            result.setdefault(style, []).append(call.args[0])
        return result

    @pytest.mark.asyncio
    async def test_warns_when_context_did_not_shrink(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
        mock_print_message,
    ):
        context = self.make_context(faker)
        mock_get_opencode_session_tokens.return_value = TokenUsage(input=100, output=50, context=160_000)

        await check_and_compact_context(context, 150_000)

        messages = self.messages_by_style(mock_print_message)
        assert any("did not reduce context" in message for message in messages.get("warning", []))

    @pytest.mark.asyncio
    async def test_does_not_warn_when_context_is_unavailable(
        self,
        faker,
        mock_get_opencode_session_tokens,
        mock_opencode_compact_session,
        mock_opencode_supports_compaction,
        mock_threshold,
        mock_print_message,
    ):
        context = self.make_context(faker)
        mock_get_opencode_session_tokens.return_value = TokenUsage(input=100, output=50, context=None)

        await check_and_compact_context(context, 150_000)

        messages = self.messages_by_style(mock_print_message)
        assert not any("did not reduce context" in message for message in messages.get("warning", []))


class TestWorkflowReview:
    @pytest.fixture
    def mock_review_agent(self):
        with patch("demetra.workflows.review.opencode_review_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_summarize_review(self):
        with patch("demetra.workflows.review.summarize_review", new_callable=AsyncMock) as m:
            yield m

    @pytest.mark.asyncio
    async def test_run_review_agents_uses_the_resolved_models(self, faker, mock_review_agent, mock_summarize_review):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Raw review output from agent.", None)
        mock_summarize_review.return_value = ["Some comments here"]
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )

        await run_review_agents(target_path, environment=environment)

        used_models = [call.kwargs["model"] for call in mock_review_agent.call_args_list]
        assert used_models == ["project/a", "project/b"]

    @pytest.mark.asyncio
    async def test_run_review_agents_no_issue_tokens(self, faker, mock_review_agent, mock_summarize_review):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "no issues found.", None)
        mock_summarize_review.return_value = []

        result = await run_review_agents(target_path)

        assert result is None
        mock_summarize_review.assert_awaited_once_with(review_output="", task_id=None, environment=None)

    @pytest.mark.asyncio
    async def test_run_review_agents_raises_on_nonzero_exit(self, faker, mock_review_agent, mock_summarize_review):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (1, "partial review output", "unexpected failure")

        with pytest.raises(ReviewError):
            await run_review_agents(target_path)

        mock_summarize_review.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_review_agents_skips_a_failed_reviewer(self, faker, mock_review_agent, mock_summarize_review):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.side_effect = [
            (0, "src/app.py:42 — returns None for empty input", None),
            (1, "partial review output", "quota exhausted"),
        ]
        mock_summarize_review.return_value = ["src/app.py:42 — returns None for empty input"]
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )

        result = await run_review_agents(target_path, environment=environment)

        assert result == "1. src/app.py:42 — returns None for empty input"
        mock_summarize_review.assert_awaited_once_with(
            review_output="src/app.py:42 — returns None for empty input", task_id=None, environment=environment
        )

    @pytest.mark.asyncio
    async def test_run_review_agents_raises_when_every_reviewer_fails(
        self, faker, mock_review_agent, mock_summarize_review
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.side_effect = [(1, "", "first failure"), (2, "", "second failure")]
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )

        with pytest.raises(ReviewError, match="first failure"):
            await run_review_agents(target_path, environment=environment)

        mock_summarize_review.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_review_agents_propagates_review_error(self, faker, mock_review_agent, mock_summarize_review):
        from demetra.library.exceptions import ReviewError

        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Some review output", None)
        mock_summarize_review.side_effect = ReviewError("Failed to summarize the review")

        with pytest.raises(ReviewError, match="Failed to summarize the review"):
            await run_review_agents(target_path)

    @pytest.mark.asyncio
    async def test_run_review_agents_cancels_siblings_before_raising(self, faker, mock_review_agent):
        from demetra.library.exceptions import AgentNetworkError

        target_path = Path(f"/tmp/{faker.slug()}")
        sibling_started = asyncio.Event()
        sibling_cancelled = asyncio.Event()
        invocations = 0

        async def review(**kwargs):
            nonlocal invocations
            invocations += 1
            if invocations == 1:
                await sibling_started.wait()
                raise AgentNetworkError(agent="review-agent", stderr="read ECONNRESET")
            sibling_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                sibling_cancelled.set()

        mock_review_agent.side_effect = review
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )

        async with asyncio.timeout(5):
            with pytest.raises(AgentNetworkError):
                await run_review_agents(target_path, environment=environment)

        assert sibling_cancelled.is_set()

    @pytest.mark.asyncio
    async def test_run_review_agents_captures_sessions_before_raising(self, faker, mock_review_agent):
        from demetra.library.exceptions import AgentNetworkError

        target_path = Path(f"/tmp/{faker.slug()}")
        invocations = 0

        async def review(**kwargs):
            nonlocal invocations
            invocations += 1
            if invocations == 1:
                raise AgentNetworkError(agent="review-agent", stderr="read ECONNRESET")
            return (0, "Some review output", "")

        mock_review_agent.side_effect = review
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b"},
            user_environment={},
        )

        with patch("demetra.workflows.review.capture_agent_session", new_callable=AsyncMock) as mock_capture:
            with pytest.raises(AgentNetworkError):
                await run_review_agents(target_path, environment=environment)

        assert mock_capture.await_count == 2

    @pytest.fixture
    def mock_coderabbit_agent(self):
        with patch("demetra.workflows.review.coderabbit_review_agent", new_callable=AsyncMock) as m:
            m.return_value = (0, [], "")
            yield m

    def _coderabbit_environment(self, *, api_key: str | None = "cr-key") -> SessionEnvironment:
        project_environment = {"OPENCODE_REVIEW_MODELS": "project/a"}
        if api_key is not None:
            project_environment["CODERABBIT_API_KEY"] = api_key
        return SessionEnvironment(project_environment=project_environment, user_environment={})

    @pytest.mark.asyncio
    async def test_run_review_agents_runs_coderabbit_on_the_first_round(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_coderabbit_agent.return_value = (
            0,
            [
                {
                    "severity": "major",
                    "file_name": "demetra/app.py",
                    "start_line": 4,
                    "end_line": 6,
                    "title": "Bug",
                    "instructions": "Fix the CodeRabbit bug",
                }
            ],
            "",
        )
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())

        mock_coderabbit_agent.assert_awaited_once()
        review_output = mock_summarize_review.call_args.kwargs["review_output"]
        assert "Fix the CodeRabbit bug" in review_output
        assert "Opencode finding text." in review_output

    @pytest.mark.asyncio
    async def test_run_review_agents_skips_coderabbit_after_the_first_round(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=2, environment=self._coderabbit_environment())

        mock_coderabbit_agent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_review_agents_runs_coderabbit_every_round_when_enabled(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": True},
        ):
            await run_review_agents(target_path, round_index=2, environment=self._coderabbit_environment())

        mock_coderabbit_agent.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_review_agents_skips_coderabbit_when_disabled(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": False, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())

        mock_coderabbit_agent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_review_agents_skips_coderabbit_without_an_api_key(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with (
            patch(
                "demetra.workflows.review.FEATURES",
                {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
            ),
            patch(
                "demetra.settings.CODERABBIT",
                {"path": Path("/usr/local/bin/coderabbit"), "api_key": None, "region": "us"},
            ),
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment(api_key=None))

        mock_coderabbit_agent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_review_agents_treats_a_coderabbit_failure_as_a_soft_warning(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_coderabbit_agent.return_value = (1, [], "review impossible")
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())

        mock_summarize_review.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_review_agents_discards_findings_from_an_incomplete_coderabbit_run(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_coderabbit_agent.return_value = (
            1,
            [
                {
                    "severity": "major",
                    "file_name": "demetra/app.py",
                    "start_line": 4,
                    "end_line": 6,
                    "title": "Incomplete finding",
                    "instructions": "Fix the CodeRabbit bug",
                }
            ],
            "review interrupted",
        )
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())

        review_output = mock_summarize_review.call_args.kwargs["review_output"]
        assert "Opencode finding text." in review_output
        assert "Fix the CodeRabbit bug" not in review_output

    @pytest.mark.asyncio
    async def test_run_review_agents_treats_a_coderabbit_os_error_as_a_soft_warning(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_review_agent.return_value = (0, "Opencode finding text.", None)
        mock_coderabbit_agent.side_effect = FileNotFoundError("coderabbit not installed")
        mock_summarize_review.return_value = ["A meaningful finding here"]

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            await run_review_agents(target_path, round_index=1, environment=self._coderabbit_environment())

        mock_summarize_review.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_review_agents_isolates_a_coderabbit_exception(
        self, faker, mock_review_agent, mock_summarize_review, mock_coderabbit_agent, caplog
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_summarize_review.return_value = ["A meaningful finding here"]
        reviews_started = asyncio.Event()
        invocations = 0

        async def review(**kwargs):
            nonlocal invocations
            invocations += 1
            if invocations == 2:
                reviews_started.set()
            await reviews_started.wait()
            await asyncio.sleep(0.05)
            return (0, "Opencode finding text.", "")

        async def coderabbit(**kwargs):
            await reviews_started.wait()
            raise ValueError("unexpected CodeRabbit output")

        mock_review_agent.side_effect = review
        mock_coderabbit_agent.side_effect = coderabbit
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a,project/b", "CODERABBIT_API_KEY": "cr-key"},
            user_environment={},
        )

        with (
            patch(
                "demetra.workflows.review.FEATURES",
                {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
            ),
            caplog.at_level(logging.WARNING, logger="demetra.workflows.review"),
        ):
            async with asyncio.timeout(5):
                await run_review_agents(target_path, round_index=1, environment=environment)

        assert invocations == 2
        review_output = mock_summarize_review.call_args.kwargs["review_output"]
        assert "Opencode finding text." in review_output
        assert "CodeRabbit" not in review_output
        assert "CodeRabbit review failed" in caplog.text

    @pytest.mark.asyncio
    async def test_run_review_agents_propagates_an_opencode_failure_with_coderabbit_running(
        self, faker, mock_review_agent, mock_coderabbit_agent
    ):
        from demetra.library.exceptions import AgentNetworkError

        target_path = Path(f"/tmp/{faker.slug()}")
        coderabbit_cancelled = asyncio.Event()

        async def coderabbit(**kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                coderabbit_cancelled.set()

        mock_review_agent.side_effect = AgentNetworkError(agent="review-agent", stderr="read ECONNRESET")
        mock_coderabbit_agent.side_effect = coderabbit
        environment = SessionEnvironment(
            project_environment={"OPENCODE_REVIEW_MODELS": "project/a", "CODERABBIT_API_KEY": "cr-key"},
            user_environment={},
        )

        with patch(
            "demetra.workflows.review.FEATURES",
            {"is_coderabbit_enabled": True, "is_coderabbit_every_round_enabled": False},
        ):
            async with asyncio.timeout(5):
                with pytest.raises(AgentNetworkError):
                    await run_review_agents(target_path, round_index=1, environment=environment)

        assert coderabbit_cancelled.is_set()


class TestWorkflowLint:
    @pytest.fixture
    def mock_is_package_installed(self):
        with patch("demetra.workflows.lint.is_package_installed", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_ruff_format(self):
        with patch("demetra.workflows.lint.run_ruff_format", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_ruff_checks(self):
        with patch("demetra.workflows.lint.run_ruff_checks", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_pytests(self):
        with patch("demetra.workflows.lint.run_pytests", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_ty_check(self):
        with patch("demetra.workflows.lint.run_ty_check", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture(autouse=True)
    def mock_extract_errors(self):
        with patch("demetra.workflows.lint.extract_errors", new_callable=AsyncMock) as m:
            m.return_value = []
            yield m

    @pytest.fixture(autouse=True)
    def mock_features_enabled(self):
        with patch.dict(
            "demetra.workflows.lint.FEATURES",
            {"is_ruff_enabled": True, "is_pytest_enabled": True},
        ):
            yield

    @pytest.mark.asyncio
    async def test_run_lint_and_test_returns_errors(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")

        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (1, "lint errors", None)
        mock_extract_errors.return_value = ["app/main.py:10:5: F401 `os` imported but unused"]

        result = await run_lint_and_test(target_path)

        assert result == LintTestResult(
            has_errors=True, errors="1. app/main.py:10:5: F401 `os` imported but unused", ran_pytest=False
        )
        mock_extract_errors.assert_awaited_once_with(
            errors_output="lint errors", source="ruff", task_id=None, environment=None
        )

    @pytest.mark.asyncio
    async def test_run_lint_and_test_returns_ty_errors(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_ty_check,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")

        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (0, "", None)
        mock_run_ty_check.return_value = (1, "demetra/x.py:1:1: error[attr-defined]: bad", "")
        mock_extract_errors.return_value = ["demetra/x.py:1:1: error[attr-defined]: bad"]

        with patch.dict("demetra.workflows.lint.FEATURES", {"is_type_check_enabled": True}):
            result = await run_lint_and_test(target_path)

        assert result == LintTestResult(
            has_errors=True, errors="1. demetra/x.py:1:1: error[attr-defined]: bad", ran_pytest=False
        )
        mock_extract_errors.assert_awaited_once_with(
            errors_output="demetra/x.py:1:1: error[attr-defined]: bad", source="ty", task_id=None, environment=None
        )

    @pytest.mark.asyncio
    async def test_run_lint_and_test_falls_back_to_raw_output_when_extraction_fails(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")

        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (1, "lint errors", None)
        mock_extract_errors.side_effect = LintError("Failed to extract the lint errors")

        result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=True, errors="lint errors", ran_pytest=False)

    @pytest.mark.asyncio
    async def test_run_lint_and_test_falls_back_to_raw_output_when_nothing_is_extracted(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")

        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (0, "", None)
        mock_run_pytests.return_value = (1, "pytest errors", None)

        result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=True, errors="pytest errors", ran_pytest=True)

    @pytest.mark.asyncio
    async def test_raw_output_fallback_is_capped_to_the_extraction_window(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        limit = ERRORS_OUTPUT_MAX_CHARS

        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (0, "", None)
        mock_run_pytests.return_value = (1, "h" * limit + "t" * limit, None)

        result = await run_lint_and_test(target_path)

        assert result.has_errors is True
        assert result.errors == "t" * limit

        mock_run_ruff_checks.return_value = (1, "h" * limit + "t" * limit, None)
        mock_extract_errors.side_effect = LintError("Failed to extract the lint errors")

        result = await run_lint_and_test(target_path)

        assert result.errors == "h" * limit

    @pytest.mark.asyncio
    async def test_run_lint_and_test_includes_stderr_when_stdout_is_empty(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
        mock_extract_errors,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (2, "", "ruff failed: TOML parse error in pyproject.toml")

        result = await run_lint_and_test(target_path)

        assert result == LintTestResult(
            has_errors=True, errors="ruff failed: TOML parse error in pyproject.toml", ran_pytest=False
        )
        mock_extract_errors.assert_awaited_once_with(
            errors_output="ruff failed: TOML parse error in pyproject.toml",
            source="ruff",
            task_id=None,
            environment=None,
        )

        mock_extract_errors.reset_mock()
        mock_run_ruff_checks.return_value = (0, "", "")
        mock_run_pytests.return_value = (4, "", "ERROR: usage: pytest [options]")

        result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=True, errors="ERROR: usage: pytest [options]", ran_pytest=True)

    @pytest.mark.asyncio
    async def test_ruff_skipped_when_feature_disabled(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_is_package_installed.return_value = True
        mock_run_pytests.return_value = (0, "", "")

        with patch.dict(
            "demetra.workflows.lint.FEATURES",
            {"is_ruff_enabled": False, "is_pytest_enabled": True},
        ):
            result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        mock_run_ruff_format.assert_not_called()
        mock_run_ruff_checks.assert_not_called()

    @pytest.mark.asyncio
    async def test_pytest_skipped_when_feature_disabled(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (0, "", None)

        with patch.dict(
            "demetra.workflows.lint.FEATURES",
            {"is_ruff_enabled": True, "is_pytest_enabled": False},
        ):
            result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=False, errors=None, ran_pytest=False)
        mock_run_pytests.assert_not_called()

    @pytest.mark.asyncio
    async def test_both_features_disabled_skips_everything(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        mock_is_package_installed.return_value = True

        with patch.dict(
            "demetra.workflows.lint.FEATURES",
            {"is_ruff_enabled": False, "is_pytest_enabled": False},
        ):
            result = await run_lint_and_test(target_path)

        assert result == LintTestResult(has_errors=False, errors=None, ran_pytest=False)
        mock_run_ruff_format.assert_not_called()
        mock_run_ruff_checks.assert_not_called()
        mock_run_pytests.assert_not_called()

    @pytest.mark.asyncio
    async def test_records_lint_and_test_history_rows(
        self,
        faker,
        mock_is_package_installed,
        mock_run_ruff_format,
        mock_run_ruff_checks,
        mock_run_pytests,
    ):
        target_path = Path(f"/tmp/{faker.slug()}")
        task_id = str(uuid4())
        mock_is_package_installed.return_value = True
        mock_run_ruff_checks.return_value = (0, "", None)
        mock_run_pytests.return_value = (0, "", None)

        with (
            patch("demetra.workflows.lint.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.workflows.lint.record_session_step", new_callable=AsyncMock) as mock_record_step,
        ):
            result = await run_lint_and_test(target_path, task_id=task_id)

        assert result == LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        assert [call.kwargs["step"] for call in mock_update_step.await_args_list] == ["lint", "test", "lint"]
        assert [call.kwargs["step"] for call in mock_record_step.await_args_list] == ["lint", "test"]

    @pytest.mark.asyncio
    async def test_records_no_history_when_features_disabled(self, faker, mock_is_package_installed):
        target_path = Path(f"/tmp/{faker.slug()}")
        task_id = str(uuid4())
        mock_is_package_installed.return_value = True

        with (
            patch.dict(
                "demetra.workflows.lint.FEATURES",
                {"is_ruff_enabled": False, "is_pytest_enabled": False},
            ),
            patch("demetra.workflows.lint.record_session_step", new_callable=AsyncMock) as mock_record_step,
        ):
            result = await run_lint_and_test(target_path, task_id=task_id)

        assert result == LintTestResult(has_errors=False, errors=None, ran_pytest=False)
        mock_record_step.assert_not_awaited()


class TestRunCiLoop:
    @pytest.fixture
    def mocks(self):
        with (
            patch("demetra.workflows.lint.run_lint_and_test", new_callable=AsyncMock) as mock_lint,
            patch("demetra.workflows.lint.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch("demetra.workflows.lint.record_session_step", new_callable=AsyncMock) as mock_record_step,
            patch("demetra.workflows.lint.opencode_build_agent", new_callable=AsyncMock) as mock_agent,
            patch("demetra.workflows.lint.capture_agent_session", new_callable=AsyncMock) as mock_capture,
            patch("demetra.workflows.lint.git_add_all", new_callable=AsyncMock) as mock_add_all,
            patch("demetra.workflows.lint.git_commit", new_callable=AsyncMock) as mock_commit,
            patch("demetra.workflows.lint.git_force_push", new_callable=AsyncMock) as mock_push,
            patch("demetra.workflows.lint.MAX_ATTEMPTS", {"ci": 5}),
        ):
            mock_agent.return_value = (0, "", "benign stderr")
            mock_add_all.return_value = True
            yield {
                "lint": mock_lint,
                "update_step": mock_update_step,
                "record_step": mock_record_step,
                "agent": mock_agent,
                "capture": mock_capture,
                "add_all": mock_add_all,
                "commit": mock_commit,
                "push": mock_push,
            }

    @staticmethod
    async def _call(target_path: Path, *, environment=None, session_id=None) -> bool:
        return await run_ci_loop(
            target_path=target_path,
            task_id="TASK-123",
            project_id="proj-1",
            branch_name="feature/branch",
            task_title="owner/repo #42 - merge",
            session_id=session_id,
            environment=environment,
        )

    @pytest.mark.asyncio
    async def test_persistent_failure_exhausts_budget(self, mocks):
        mocks["lint"].return_value = LintTestResult(has_errors=True, errors="1. still failing", ran_pytest=True)

        result = await self._call(target_path=Path("/worktree"))

        assert result is False
        assert mocks["lint"].await_count == 6
        assert mocks["agent"].await_count == 5
        assert mocks["record_step"].await_count == 5

    @pytest.mark.asyncio
    async def test_last_repair_is_rechecked_before_exhaustion(self, mocks):
        mocks["lint"].side_effect = [LintTestResult(has_errors=True, errors="1. failing", ran_pytest=True)] * 5 + [
            LintTestResult(has_errors=False, errors=None, ran_pytest=True)
        ]

        result = await self._call(target_path=Path("/worktree"))

        assert result is True
        assert mocks["lint"].await_count == 6
        assert mocks["agent"].await_count == 5

    @pytest.mark.asyncio
    async def test_failure_without_output_is_repaired_with_generic_prompt(self, mocks):
        mocks["lint"].side_effect = [
            LintTestResult(has_errors=True, errors="", ran_pytest=True),
            LintTestResult(has_errors=False, errors=None, ran_pytest=True),
        ]

        result = await self._call(target_path=Path("/worktree"))

        assert result is True
        mocks["agent"].assert_awaited_once()
        assert "no captured output" in mocks["agent"].await_args.kwargs["task"]
        assert mocks["agent"].await_args.kwargs["agent"] == "build-solo-agent"

    @pytest.mark.asyncio
    async def test_nonzero_agent_exit_raises_build_error(self, mocks):
        mocks["lint"].return_value = LintTestResult(has_errors=True, errors="1. failing", ran_pytest=True)
        mocks["agent"].return_value = (1, "", "agent failed")

        with pytest.raises(BuildError, match="exit 1"):
            await self._call(target_path=Path("/worktree"))

        mocks["commit"].assert_not_awaited()
        mocks["push"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_staged_changes_skips_commit_but_still_pushes(self, mocks):
        mocks["lint"].side_effect = [
            LintTestResult(has_errors=True, errors="1. failing", ran_pytest=True),
            LintTestResult(has_errors=False, errors=None, ran_pytest=True),
        ]
        mocks["add_all"].return_value = False

        result = await self._call(target_path=Path("/worktree"))

        assert result is True
        mocks["commit"].assert_not_awaited()
        assert mocks["push"].await_count == 2


class TestWorkflowCleanup:
    @pytest.fixture
    def mock_git_add_all(self):
        with patch("demetra.workflows.cleanup.git_add_all", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_commit(self):
        with patch("demetra.workflows.cleanup.git_commit", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_push(self):
        with patch("demetra.workflows.cleanup.git_push", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_create_pull_request(self):
        with patch("demetra.workflows.cleanup.create_pull_request", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_generate_pr_description(self):
        with patch("demetra.workflows.cleanup.generate_pr_description", new_callable=AsyncMock) as m:
            m.return_value = "## Summary\nGenerated PR body.\n\n## Changes\n- A change.\n\n## Testing\nUnit tests."
            yield m

    @pytest.fixture
    def mock_update_session_pr_link(self):
        with patch("demetra.workflows.cleanup.update_session_pr_link", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_cleanup(self):
        with patch("demetra.workflows.cleanup.git_cleanup", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_linear_cleanup(self):
        with patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_write_session_wiki_page(self):
        with patch("demetra.workflows.cleanup.write_session_wiki_page", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_commit_deps(
        self,
        mock_git_add_all,
        mock_git_commit,
        mock_git_push,
        mock_create_pull_request,
        mock_generate_pr_description,
        mock_write_session_wiki_page,
    ):
        return (
            mock_git_add_all,
            mock_git_commit,
            mock_git_push,
            mock_create_pull_request,
            mock_generate_pr_description,
            mock_write_session_wiki_page,
        )

    def make_context(self, faker, chat: bool = False) -> Context:
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=str(uuid4()),
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        task_id = "CH-1" if chat else "MNT-123"
        chat_record = (
            Chat(
                id=task_id,
                chat_id=1,
                identifier=task_id,
                title=faker.sentence(),
                description=faker.text(),
                user_id=str(uuid4()),
                project_id=project.id,
                project_name=project.name,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            )
            if chat
            else None
        )
        return Context(
            project=project,
            auto_mode=False,
            task=LinearTask(
                id=task_id,
                identifier=task_id,
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
            chat=chat_record,
        )

    @pytest.mark.asyncio
    async def test_commit_and_push_keeps_unfenced_pr_body(self, faker, mock_commit_deps):
        mock_add_all, _mock_commit, _mock_push, mock_pr, mock_pr_body, _mock_wiki = mock_commit_deps
        context = self.make_context(faker, chat=True)

        body = (
            "## Summary\nAdds the chat PR description.\n\n## Changes\n- Chat PR body.\n\n"
            "## Testing\nNo testing information available."
        )
        mock_add_all.return_value = True
        mock_pr_body.return_value = body
        mock_pr.return_value = (0, "https://github.com/test/demetra/pull/8", "")

        with patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock):
            await commit_and_push(context)

        assert mock_pr.await_args.kwargs["body"] == body

    @pytest.mark.asyncio
    async def test_commit_and_push_unwraps_outer_fence_around_code_sample(self, faker, mock_commit_deps):
        mock_add_all, _mock_commit, _mock_push, mock_pr, mock_pr_body, _mock_wiki = mock_commit_deps
        context = self.make_context(faker, chat=True)

        inner = (
            "## Summary\nGuards the humidity property.\n\n## Changes\n```python\nreturn 1\n```\n\n"
            "## Testing\nUnit tests."
        )
        body = f"````markdown\n{inner}\n````"
        mock_add_all.return_value = True
        mock_pr_body.return_value = body
        mock_pr.return_value = (0, "https://github.com/test/demetra/pull/10", "")

        with patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock):
            await commit_and_push(context)

        assert mock_pr.await_args.kwargs["body"] == inner

    @pytest.mark.asyncio
    async def test_commit_and_push_keeps_empty_fenced_pr_body(self, faker, mock_commit_deps):
        mock_add_all, _mock_commit, _mock_push, mock_pr, mock_pr_body, _mock_wiki = mock_commit_deps
        context = self.make_context(faker, chat=True)

        mock_add_all.return_value = True
        mock_pr_body.return_value = "```markdown\n```"
        mock_pr.return_value = (0, "https://github.com/test/demetra/pull/11", "")

        with (
            patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.print_message") as mock_print,
        ):
            assert await commit_and_push(context) is True

        assert mock_pr.await_args.kwargs["body"] == "```markdown\n```"
        warnings = [call.args[0] for call in mock_print.call_args_list if call.kwargs.get("style") == "warning"]
        assert any("missing the Summary, Changes, Testing section" in warning for warning in warnings)

    @pytest.mark.asyncio
    async def test_commit_and_push_warns_about_a_pr_body_missing_a_section(self, faker, mock_commit_deps):
        mock_add_all, _mock_commit, _mock_push, mock_pr, mock_pr_body, _mock_wiki = mock_commit_deps
        context = self.make_context(faker, chat=True)

        body = "## Summary\nDone.\n\n### changes\n- A change."
        mock_add_all.return_value = True
        mock_pr_body.return_value = body
        mock_pr.return_value = (0, "https://github.com/test/demetra/pull/12", "")

        with (
            patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.print_message") as mock_print,
        ):
            assert await commit_and_push(context) is True

        assert mock_pr.await_args.kwargs["body"] == body
        warnings = [call.args[0] for call in mock_print.call_args_list if call.kwargs.get("style") == "warning"]
        assert any("missing the Testing section" in warning for warning in warnings)

    @pytest.mark.asyncio
    async def test_commit_and_push_keeps_wrapped_pr_body_with_code_sample(self, faker, mock_commit_deps):
        mock_add_all, _mock_commit, _mock_push, mock_pr, mock_pr_body, _mock_wiki = mock_commit_deps
        context = self.make_context(faker, chat=True)

        body = (
            "```markdown\n## Summary\nGuards the humidity property.\n\n## Testing\nUnit tests.\n\n"
            "## Changes\n- Fixed the guard:\n\n"
            "```python\nif self.latest_log and self.latest_log.humidity is not None:\n    return 1\n```\n```"
        )
        mock_add_all.return_value = True
        mock_pr_body.return_value = body
        mock_pr.return_value = (0, "https://github.com/test/demetra/pull/11", "")

        with patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock):
            await commit_and_push(context)

        assert mock_pr.await_args.kwargs["body"] == body

    @pytest.mark.asyncio
    async def test_commit_and_push_pr_failure(self, faker, mock_commit_deps):

        _mock_add_all, _mock_commit, _mock_push, mock_pr, _mock_pr_body, mock_wiki = mock_commit_deps
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        _mock_add_all.return_value = True
        mock_pr.return_value = (1, "", "gh: could not create PR")

        with pytest.raises(PullRequestError, match="could not create PR"):
            await commit_and_push(context)
        mock_wiki.assert_awaited_once_with(context=context, wiki_root=context.worktree_path / "wiki")

    @pytest.mark.asyncio
    async def test_commit_and_push_pr_description_failure_raises_pr_description_error(self, faker, mock_commit_deps):
        from demetra.library.exceptions import PrDescriptionError

        _mock_add_all, mock_commit, mock_push, mock_pr, mock_pr_body, mock_wiki = mock_commit_deps
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        _mock_add_all.return_value = True
        mock_pr_body.side_effect = PrDescriptionError("Failed to generate the PR description")

        with pytest.raises(PrDescriptionError, match="Failed to generate the PR description"):
            await commit_and_push(context)

        mock_commit.assert_awaited_once()
        mock_push.assert_awaited_once()
        mock_pr.assert_not_awaited()
        mock_wiki.assert_awaited_once_with(context=context, wiki_root=context.worktree_path / "wiki")

    @pytest.mark.asyncio
    async def test_commit_and_push_skips_pr_link_when_url_missing(
        self,
        faker,
        mock_commit_deps,
        mock_update_session_pr_link,
    ):
        _mock_add_all, _mock_commit, _mock_push, mock_pr, _mock_pr_body, mock_wiki = mock_commit_deps
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        mock_pr.return_value = (0, "Pull request created successfully\n", "")

        await commit_and_push(context)
        mock_update_session_pr_link.assert_not_awaited()
        mock_wiki.assert_awaited_once_with(context=context, wiki_root=context.worktree_path / "wiki")

    @pytest.mark.asyncio
    async def test_commit_and_push_wiki_failure_returns_true_after_successful_push(self, faker, mock_commit_deps):
        _mock_add_all, _mock_commit, _mock_push, _mock_pr, _mock_pr_body, mock_wiki = mock_commit_deps
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        _mock_add_all.return_value = True
        _mock_pr.return_value = (0, "https://github.com/test/demetra/pull/1", "")
        mock_wiki.side_effect = OSError("disk full")

        result = await commit_and_push(context)
        assert result is True
        _mock_commit.assert_awaited_once()
        _mock_push.assert_awaited_once()
        _mock_pr.assert_awaited_once()
        assert _mock_add_all.await_count == 1

    @pytest.mark.asyncio
    async def test_cleanup_workflow_failure_with_awaiting_input(
        self,
        faker,
        mock_git_cleanup,
        mock_linear_cleanup,
    ):
        with (
            patch("demetra.workflows.cleanup.update_session_step", new_callable=AsyncMock) as mock_update_step,
            patch(
                "demetra.workflows.cleanup.record_session_step",
                new_callable=AsyncMock,
            ) as mock_record_step,
        ):
            context = Context(
                project=Project(
                    id=str(uuid4()),
                    user_id=str(uuid4()),
                    linear_project_id=str(uuid4()),
                    name="demetra",
                    state="active",
                    repository_url="https://github.com/test/demetra",
                    repository_name="demetra",
                    repository_owner="test",
                    local_path=Path(f"/tmp/{faker.slug()}"),
                    created_at=datetime.now().isoformat(),
                    updated_at=datetime.now().isoformat(),
                ),
                auto_mode=False,
                task=LinearTask(
                    id=str(uuid4()),
                    identifier="MNT-123",
                    title=faker.sentence(),
                    description=faker.text(),
                    priority=1,
                    created_at=datetime.now().isoformat(),
                ),
                branch_name="feature/test",
                worktree_path=Path(f"/tmp/{faker.slug()}"),
                session=Session(
                    task_id=str(uuid4()),
                    build_plan="plan",
                    posted_to_linear=False,
                    created_at=datetime.now().isoformat(),
                    updated_at=datetime.now().isoformat(),
                    step="plan",
                    session_id=str(uuid4()),
                ),
            )

            await cleanup_workflow(
                context=context,
                is_success=False,
                should_update_linear_status=True,
                failure_step="awaiting_input",
                failure_message="Plan questions posted to Linear, waiting for answers",
            )

            mock_update_step.assert_awaited_once_with(task_id=context.task.id, step="awaiting_input")
            mock_record_step.assert_awaited_once_with(
                task_id=context.task.id,
                step="awaiting_input",
                message="Plan questions posted to Linear, waiting for answers",
            )

    @pytest.mark.asyncio
    async def test_cleanup_workflow_keeps_chat_worktree_on_failure(self, faker):
        context = self.make_context(faker, chat=True)

        with (
            patch("demetra.workflows.cleanup.git_cleanup", new_callable=AsyncMock, wraps=git_cleanup) as mock_cleanup,
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
            patch("demetra.services.vcs.git.git_branch_delete", new_callable=AsyncMock) as mock_delete,
            patch("demetra.workflows.cleanup.invalidate_agent_sessions", new_callable=AsyncMock) as mock_invalidate,
            patch("demetra.workflows.cleanup.update_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.cleanup.record_session_step", new_callable=AsyncMock),
        ):
            await cleanup_workflow(context=context, is_success=False, should_update_linear_status=True)

        mock_cleanup.assert_awaited_once_with(context=context, is_success=False, remove_worktree=False)
        mock_remove.assert_not_awaited()
        mock_delete.assert_not_awaited()
        mock_invalidate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cleanup_workflow_removes_plan_files_with_worktree(self, faker, mock_git_cleanup):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )
        plan = plan_file_path(project=context.project, task=context.task, kind="plan", run_id=context.run_id)
        research = plan_file_path(project=context.project, task=context.task, kind="research", run_id=context.run_id)
        write_plan_file_sync(plan, "plan")
        write_plan_file_sync(research, "report")

        with (
            patch("demetra.workflows.cleanup.FEATURES", {"is_worktree_cleanup_enabled": True}),
            patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock),
        ):
            await cleanup_workflow(context=context, is_success=True, should_update_linear_status=False)

        mock_git_cleanup.assert_awaited_once()
        assert not plan.exists()
        assert not research.exists()

    @pytest.mark.asyncio
    async def test_cleanup_workflow_keeps_plan_files_of_another_run(self, faker, mock_git_cleanup):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )
        own_plan = plan_file_path(project=context.project, task=context.task, kind="plan", run_id=context.run_id)
        other_plan = plan_file_path(project=context.project, task=context.task, kind="plan", run_id="other-run")
        write_plan_file_sync(own_plan, "plan")
        write_plan_file_sync(other_plan, "plan")

        with (
            patch("demetra.workflows.cleanup.FEATURES", {"is_worktree_cleanup_enabled": True}),
            patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock),
        ):
            await cleanup_workflow(context=context, is_success=True, should_update_linear_status=False)

        assert not own_plan.exists()
        assert other_plan.exists()
        other_plan.unlink()

    @pytest.mark.asyncio
    async def test_cleanup_workflow_keeps_plan_files_when_worktree_is_kept(self, faker, mock_git_cleanup):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=True,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )
        plan = plan_file_path(project=context.project, task=context.task, kind="plan", run_id=context.run_id)
        write_plan_file_sync(plan, "plan")

        with patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock):
            await cleanup_workflow(context=context, is_success=True, should_update_linear_status=False)

        assert plan.exists()
        plan.unlink()

    @pytest.mark.asyncio
    async def test_cleanup_workflow_removes_worktree_when_cleanup_enabled(self, faker):
        context = self.make_context(faker)

        with (
            patch.dict("demetra.workflows.cleanup.FEATURES", {"is_worktree_cleanup_enabled": True}),
            patch("demetra.workflows.cleanup.git_cleanup", new_callable=AsyncMock, wraps=git_cleanup) as mock_cleanup,
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
            patch("demetra.services.vcs.git.git_branch_delete", new_callable=AsyncMock) as mock_delete,
            patch("demetra.workflows.cleanup.invalidate_agent_sessions", new_callable=AsyncMock) as mock_invalidate,
            patch("demetra.workflows.cleanup.linear_cleanup", new_callable=AsyncMock),
        ):
            await cleanup_workflow(context=context, is_success=True, should_update_linear_status=True)

        mock_cleanup.assert_awaited_once_with(context=context, is_success=True, remove_worktree=True)
        mock_remove.assert_awaited_once()
        mock_delete.assert_not_awaited()
        mock_invalidate.assert_awaited_once_with(task_id=context.task.id)

    @pytest.mark.asyncio
    async def test_git_worktree_drop_removes_worktree_and_branch(self, faker, tmp_path):
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=None,
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        worktree_path = tmp_path / project.repository_owner / project.repository_name / "feature"
        worktree_path.mkdir(parents=True)
        (worktree_path / ".git").write_text("gitdir: /tmp/worktree-git")

        with (
            patch.dict("demetra.services.vcs.git.GIT", {"worktree_path": tmp_path}),
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
            patch("demetra.services.vcs.git.git_branch_exists", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.vcs.git.git_branch_delete", new_callable=AsyncMock) as mock_delete,
        ):
            await git_worktree_drop(project=project, branch_name="feature")

        mock_remove.assert_awaited_once_with(
            target_path=project.local_path,
            worktree_path=worktree_path,
            force=True,
            environment=None,
            project_id=project.id,
        )
        mock_delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_git_worktree_has_operation_detects_merge_and_rebase_state(self, faker, tmp_path):
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=None,
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        worktree_path = tmp_path / project.repository_owner / project.repository_name / "feature"
        worktree_path.mkdir(parents=True)
        (worktree_path / ".git").write_text(f"gitdir: {tmp_path / 'gitdir'}")
        git_dir = tmp_path / "gitdir"
        git_dir.mkdir()

        with (
            patch.dict("demetra.services.vcs.git.GIT", {"worktree_path": tmp_path}),
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(0, str(git_dir), "")),
        ):
            assert await git_worktree_has_operation(project=project, branch_name="feature") is False

            for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
                (git_dir / marker).write_text("state")
                assert await git_worktree_has_operation(project=project, branch_name="feature") is True
                (git_dir / marker).unlink()
            for marker in ("rebase-merge", "rebase-apply"):
                (git_dir / marker).mkdir()
                assert await git_worktree_has_operation(project=project, branch_name="feature") is True
                (git_dir / marker).rmdir()

    @pytest.mark.asyncio
    async def test_git_worktree_has_operation_propagates_inspection_failure(self, faker, tmp_path):
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=None,
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        worktree_path = tmp_path / project.repository_owner / project.repository_name / "feature"
        worktree_path.mkdir(parents=True)
        (worktree_path / ".git").write_text("gitdir: /tmp/worktree-git")

        for exit_code, stdout, stderr in (
            (-1, "", "Command timed out"),
            (1, "", "not a repo"),
            (0, "", ""),
        ):
            with (
                patch.dict("demetra.services.vcs.git.GIT", {"worktree_path": tmp_path}),
                patch(
                    "demetra.services.vcs.git.run_command",
                    new_callable=AsyncMock,
                    return_value=(exit_code, stdout, stderr),
                ),
            ):
                with pytest.raises(RuntimeError, match="Failed to inspect worktree git directory"):
                    await git_worktree_has_operation(project=project, branch_name="feature")

    @pytest.mark.asyncio
    async def test_git_worktree_create_recreates_existing_worktree(self, faker, tmp_path):
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=None,
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        worktree_path = tmp_path / project.repository_owner / project.repository_name / "feature"
        worktree_path.mkdir(parents=True)
        (worktree_path / ".git").write_text("gitdir: /tmp/worktree-git")

        with (
            patch.dict("demetra.services.vcs.git.GIT", {"worktree_path": tmp_path}),
            patch("demetra.services.vcs.git.git_worktree_remove", new_callable=AsyncMock) as mock_remove,
            patch("demetra.services.vcs.git.git_branch_exists", new_callable=AsyncMock, return_value=False),
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(0, "", "")) as mock_run,
        ):
            result = await git_worktree_create(project=project, branch_name="feature")

        assert result == worktree_path
        mock_remove.assert_awaited_once()
        call_args = mock_run.await_args
        assert call_args is not None
        assert call_args.kwargs["command"][1:5] == ["worktree", "add", "-b", "feature"]

    @pytest.mark.asyncio
    async def test_git_worktree_create_checks_out_existing_branch(self, faker, tmp_path):
        project = Project(
            id=str(uuid4()),
            user_id=str(uuid4()),
            linear_project_id=None,
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path(f"/tmp/{faker.slug()}"),
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
        )
        worktree_path = tmp_path / project.repository_owner / project.repository_name / "feature"

        with (
            patch.dict("demetra.services.vcs.git.GIT", {"worktree_path": tmp_path}),
            patch("demetra.services.vcs.git.git_branch_exists", new_callable=AsyncMock, return_value=True),
            patch("demetra.services.vcs.git.git_branch_delete", new_callable=AsyncMock) as mock_delete,
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(0, "", "")) as mock_run,
        ):
            result = await git_worktree_create(project=project, branch_name="feature")

        assert result == worktree_path
        mock_delete.assert_not_awaited()
        call_args = mock_run.await_args
        assert call_args is not None
        assert call_args.kwargs["command"][1:] == ["worktree", "add", str(worktree_path), "feature"]

    @pytest.mark.asyncio
    async def test_git_cleanup_reports_failed_worktree_removal(self, faker):
        context = Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        with patch(
            "demetra.services.vcs.git.git_worktree_remove",
            new_callable=AsyncMock,
            side_effect=RuntimeError("worktree busy"),
        ):
            assert await git_cleanup(context=context, is_success=True) is False


class TestGitCommandFailures:
    @pytest.mark.asyncio
    async def test_git_add_all_raises_when_staging_fails(self, tmp_path):
        with (
            patch(
                "demetra.services.vcs.git.run_command",
                new_callable=AsyncMock,
                side_effect=[(1, "", "permission denied"), (0, "", "")],
            ),
            pytest.raises(RuntimeError, match="Failed to stage changes"),
        ):
            await git_add_all(target_path=tmp_path)

    @pytest.mark.asyncio
    async def test_git_add_all_raises_when_inspecting_staged_changes_fails(self, tmp_path):
        with (
            patch(
                "demetra.services.vcs.git.run_command",
                new_callable=AsyncMock,
                side_effect=[(0, "", ""), (1, "", "bad revision")],
            ),
            pytest.raises(RuntimeError, match="Failed to inspect staged changes"),
        ):
            await git_add_all(target_path=tmp_path)

    @pytest.mark.asyncio
    async def test_git_unmerged_files_splits_nul_separated_paths(self, tmp_path):
        with patch(
            "demetra.services.vcs.git.run_command",
            new_callable=AsyncMock,
            return_value=(0, "a file.txt\0src/b.py\0", ""),
        ) as mock_run:
            assert await git_unmerged_files(target_path=tmp_path) == ["a file.txt", "src/b.py"]
        assert "-z" in mock_run.await_args_list[0].kwargs["command"]

    @pytest.mark.asyncio
    async def test_git_unmerged_files_raises_on_failure(self, tmp_path):
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(128, "", "not a repo")),
            pytest.raises(RuntimeError, match="Failed to list unmerged files"),
        ):
            await git_unmerged_files(target_path=tmp_path)

    @pytest.mark.asyncio
    async def test_git_restage_files_restages_only_files_that_differ_from_the_index(self, tmp_path):
        with patch(
            "demetra.services.vcs.git.run_command",
            new_callable=AsyncMock,
            side_effect=[(0, "f[1].txt\0", ""), (0, "", "")],
        ) as mock_run:
            restaged = await git_restage_files(target_path=tmp_path, files=["f[1].txt", "clean.py"])

        assert restaged == ["f[1].txt"]
        assert mock_run.await_args_list[0].kwargs["command"] == [
            str(GIT["path"]),
            "--literal-pathspecs",
            "diff",
            "--name-only",
            "-z",
            "--",
            "f[1].txt",
            "clean.py",
        ]
        assert mock_run.await_args_list[1].kwargs["command"] == [
            str(GIT["path"]),
            "--literal-pathspecs",
            "add",
            "-A",
            "--",
            "f[1].txt",
        ]

    @pytest.mark.asyncio
    async def test_git_restage_files_skips_staging_when_index_matches(self, tmp_path):
        with patch(
            "demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(0, "", "")
        ) as mock_run:
            assert await git_restage_files(target_path=tmp_path, files=["clean.py"]) == []
        assert mock_run.await_count == 1

    @pytest.mark.asyncio
    async def test_git_restage_files_without_files_runs_nothing(self, tmp_path):
        with patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock) as mock_run:
            assert await git_restage_files(target_path=tmp_path, files=[]) == []
        mock_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_git_restage_files_raises_when_staging_fails(self, tmp_path):
        with (
            patch(
                "demetra.services.vcs.git.run_command",
                new_callable=AsyncMock,
                side_effect=[(0, "a.py\0", ""), (128, "", "index lock held")],
            ),
            pytest.raises(RuntimeError, match="Failed to restage resolved files: index lock held"),
        ):
            await git_restage_files(target_path=tmp_path, files=["a.py"])

    def test_files_with_conflict_markers(self, tmp_path):
        (tmp_path / "conflicted.py").write_text("a = 1\n<<<<<<< HEAD\nb = 2\n=======\nb = 3\n>>>>>>> origin/main\n")
        (tmp_path / "heading.md").write_text("Title\n=======\n\nBody\n")
        (tmp_path / "clean.py").write_text("a = 1\n")
        (tmp_path / "link.py").symlink_to(tmp_path / "conflicted.py")

        marked = files_with_conflict_markers(
            target_path=tmp_path, files=["conflicted.py", "heading.md", "clean.py", "link.py", "deleted.py"]
        )

        assert marked == ["conflicted.py"]

    @pytest.mark.asyncio
    async def test_git_pull_raises_on_failure(self, tmp_path):
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock, return_value=(1, "", "no remote")),
            pytest.raises(RuntimeError, match="Pull failed"),
        ):
            await git_pull(target_path=tmp_path)

    @pytest.mark.asyncio
    async def test_git_branch_delete_raises_on_failure(self, tmp_path):
        with (
            patch(
                "demetra.services.vcs.git.run_command",
                new_callable=AsyncMock,
                return_value=(1, "", "branch is checked out"),
            ),
            pytest.raises(RuntimeError, match="Failed to delete branch feature"),
        ):
            await git_branch_delete(target_path=tmp_path, branch_name="feature")

    @pytest.mark.asyncio
    async def test_git_checkout_raises_on_failure(self, tmp_path):
        with (
            patch(
                "demetra.services.vcs.git.run_command",
                new_callable=AsyncMock,
                return_value=(1, "", "pathspec did not match"),
            ),
            pytest.raises(RuntimeError, match="Checkout failed"),
        ):
            await git_checkout(target_path=tmp_path, branch_name="feature")


class TestMainBumpVersion:
    @pytest.fixture
    def context(self, faker) -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
                tags=["bug"],
            ),
            branch_name=f"feature/{faker.slug()}",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=Session(
                task_id=str(uuid4()),
                build_plan="Some build plan",
                posted_to_linear=True,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
                step="plan",
            ),
        )

    @pytest.mark.asyncio
    async def test_main_calls_build_step_before_commit(self, faker, context):
        with (
            patch("main.init_db", new_callable=AsyncMock),
            patch("main.print_heading", new_callable=AsyncMock),
            patch("main.setup_workflow", new_callable=AsyncMock, return_value=context),
            patch("main.update_ticket_status", new_callable=AsyncMock),
            patch("main.setup_session_logging", new_callable=AsyncMock),
            patch("main.verify_opencode_cli", new_callable=AsyncMock),
            patch("main.run_plan_step", new_callable=AsyncMock, return_value=True),
            patch("demetra.workflows.notifications.post_comment", new_callable=AsyncMock),
            patch("main.mark_session_posted", new_callable=AsyncMock),
            patch("main.run_build_step", new_callable=AsyncMock) as mock_build,
            patch("main.commit_and_push", new_callable=AsyncMock, return_value=True),
            patch("main.cleanup_workflow", new_callable=AsyncMock),
        ):
            from main import main

            await main(project_name="demetra", auto_mode=True)
            mock_build.assert_called_once()


class TestWorkflowResearch:
    @pytest.fixture
    def mock_research_agent(self):
        with patch("demetra.workflows.research.opencode_research_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture(autouse=True)
    def mock_research_report_file(self, mock_research_agent):
        state: dict[str, str] = {}

        async def _read(path, *, header):
            if "report" in state:
                return state["report"]
            result = mock_research_agent.return_value
            if isinstance(result, tuple) and len(result) >= 2:
                stdout = result[1]
                index = stdout.find(header)
                if index >= 0:
                    return stdout[index:].strip()
            raise PlanError("Research report file was not written")

        with patch("demetra.workflows.research.read_plan_file", new_callable=AsyncMock, side_effect=_read) as mock:
            mock.state = state
            yield mock

    @pytest.fixture
    def mock_create_research_ticket(self):
        with patch("demetra.workflows.research.create_research_ticket", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_create_issue_relation(self):
        with patch("demetra.workflows.research.create_issue_relation", new_callable=AsyncMock) as m:
            m.return_value = True
            yield m

    @pytest.fixture
    def mock_get_linear_config_value(self):
        """Compatibility shim: old tests mock ``get_linear_config_value`` but code now uses ``SessionEnvironment``."""

        from unittest.mock import MagicMock

        mock: MagicMock = MagicMock()
        mock.return_value = None
        mock.side_effect = None  # type: ignore[assignment]

        def _resolve_via_mock(name: str) -> str | None:
            if mock.side_effect is not None:
                return mock.side_effect(name, user_id=None)  # type: ignore[return-value]
            return mock.return_value  # type: ignore[return-value]

        def _linear_state(self_env: SessionEnvironment, name: str) -> str:
            result = _resolve_via_mock(name)
            if result is None:
                raise EnvironmentConfigError(f"Environment key 'LINEAR_STATE_{name.upper()}_ID' is not configured")
            return result

        def _linear_value(self_env: SessionEnvironment, name: str) -> str:
            result = _resolve_via_mock(name)
            if result is None:
                raise EnvironmentConfigError(f"Environment key 'LINEAR_{name.upper()}' is not configured")
            return result

        with (
            patch.object(SessionEnvironment, "linear_state", _linear_state),
            patch.object(SessionEnvironment, "linear_value", _linear_value),
        ):
            yield mock

    @pytest.fixture
    def mock_update_ticket_status(self):
        with patch("demetra.workflows.research.update_ticket_status", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_update_session_research_report(self):
        with patch(
            "demetra.workflows.research.update_session_research_report",
            new_callable=AsyncMock,
        ) as m:
            yield m

    @pytest.fixture
    def mock_update_session_step(self):
        with patch("demetra.workflows.research.update_session_step", new_callable=AsyncMock) as m:
            yield m

    @staticmethod
    def _make_context(faker, labels=None, linear_project_id="linear-project-1"):
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
                tags=labels or [],
                linear_project_id=linear_project_id,
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

    @pytest.mark.asyncio
    async def test_run_research_step_persists_report_to_session(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
        mock_update_session_research_report,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nPersisted findings."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: findings",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.return_value = True

        await run_research_step(context)

        mock_update_session_research_report.assert_awaited_once_with(task_id=context.task.id, research_report=report)

    @pytest.mark.asyncio
    async def test_run_research_step_retries_after_agent_failure(
        self,
        faker,
        mock_research_agent,
        mock_research_report_file,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nRecovered."
        mock_research_agent.side_effect = [(1, "", "agent crashed"), (0, report, "")]
        mock_research_report_file.state["report"] = report
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: recovered",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.return_value = True

        result = await run_research_step(context)

        assert result == report
        assert mock_research_agent.await_count == 2

    @pytest.mark.asyncio
    async def test_run_research_step_returns_none_after_all_attempts(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        mock_research_agent.return_value = (0, "output without report header", "")
        mock_get_linear_config_value.return_value = "state-123"

        with patch("demetra.workflows.research.MAX_ATTEMPTS", {"research": 1}):
            result = await run_research_step(context)

        assert result is None
        assert mock_research_agent.await_count == 1
        mock_create_research_ticket.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_research_step_retries_after_ticket_creation_failure(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nRecovered."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.side_effect = [
            LinearError("transient Linear failure"),
            {
                "ticket_id": "ticket-123",
                "identifier": "MNT-999",
                "title": "Research: recovered",
            },
        ]
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.return_value = True

        result = await run_research_step(context)

        assert result == report
        assert mock_create_research_ticket.await_count == 2
        assert mock_research_agent.await_count == 1

    @pytest.mark.asyncio
    async def test_run_research_step_raises_when_ticket_creation_fails(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        mock_research_agent.return_value = (
            0,
            f"{RESEARCH_HEADER_STRING}\nFindings.",
            "",
        )
        mock_get_linear_config_value.return_value = "state-123"
        mock_create_research_ticket.side_effect = LinearError("Failed to create research Linear ticket")

        with patch("demetra.workflows.research.MAX_ATTEMPTS", {"research": 2}):
            with pytest.raises(LinearError, match="after all attempts"):
                await run_research_step(context)

    @pytest.mark.asyncio
    async def test_run_research_step_fails_fast_without_project(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
    ):
        context = self._make_context(faker, linear_project_id=None)

        with pytest.raises(LinearConfigError, match="has no project"):
            await run_research_step(context)

        mock_research_agent.assert_not_awaited()
        mock_create_research_ticket.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_research_step_fails_fast_without_team_id(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
    ):
        def _resolve(name, *, user_id=None):
            return "state-prd" if name == "prd" else None

        context = self._make_context(faker)
        mock_get_linear_config_value.side_effect = _resolve

        with pytest.raises(LinearConfigError, match="team id is not configured"):
            await run_research_step(context)

        mock_research_agent.assert_not_awaited()
        mock_create_research_ticket.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_research_step_does_not_retry_permanent_creation_error(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
    ):
        context = self._make_context(faker)
        mock_research_agent.return_value = (
            0,
            f"{RESEARCH_HEADER_STRING}\nFindings.",
            "",
        )
        mock_get_linear_config_value.return_value = "state-123"
        mock_create_research_ticket.side_effect = LinearConfigError("Invalid label id")

        with pytest.raises(LinearConfigError, match="Invalid label id"):
            await run_research_step(context)

        mock_create_research_ticket.assert_awaited_once()
        assert mock_research_agent.await_count == 1

    @pytest.mark.asyncio
    async def test_run_research_step_fails_fast_without_in_review(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_get_linear_config_value,
    ):
        def _resolve(name, *, user_id=None):
            return {"prd": "state-prd", "team_id": "team-1"}.get(name)

        context = self._make_context(faker)
        mock_get_linear_config_value.side_effect = _resolve

        with pytest.raises(LinearConfigError, match="'in_review' is not configured"):
            await run_research_step(context)

        mock_research_agent.assert_not_awaited()
        mock_create_research_ticket.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_research_step_tolerates_status_move_failure(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nFindings body."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: findings",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.return_value = False

        result = await run_research_step(context)

        assert result == report
        mock_create_research_ticket.assert_awaited_once_with(context=context, report=report)
        assert all(call.kwargs.get("step") != "researched" for call in mock_update_session_step.await_args_list)

    @pytest.mark.asyncio
    async def test_run_research_step_tolerates_status_move_error(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nFindings body."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: findings",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.side_effect = LinearError("Linear API error: timeout")

        result = await run_research_step(context)

        assert result == report

    @pytest.mark.asyncio
    async def test_run_research_step_retries_after_link_failure(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nFindings body."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: findings",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_update_ticket_status.return_value = True
        mock_create_issue_relation.side_effect = [LinearError("transient Linear failure"), True]

        result = await run_research_step(context)

        assert result == report
        assert mock_create_issue_relation.await_count == 2
        assert mock_research_agent.await_count == 1

    @pytest.mark.asyncio
    async def test_run_research_step_raises_when_linking_fails(
        self,
        faker,
        mock_research_agent,
        mock_create_research_ticket,
        mock_create_issue_relation,
        mock_get_linear_config_value,
        mock_update_ticket_status,
        mock_update_session_step,
    ):
        context = self._make_context(faker)
        report = f"{RESEARCH_HEADER_STRING}\nFindings body."
        mock_research_agent.return_value = (0, report, "")
        mock_create_research_ticket.return_value = {
            "ticket_id": "ticket-123",
            "identifier": "MNT-999",
            "title": "Research: findings",
        }
        mock_get_linear_config_value.return_value = "state-123"
        mock_create_issue_relation.return_value = False

        with patch("demetra.workflows.research.MAX_ATTEMPTS", {"research": 2}):
            with pytest.raises(LinearError, match="Failed to link research ticket"):
                await run_research_step(context)

        assert mock_create_issue_relation.await_count == 2
        mock_update_ticket_status.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_is_research_ticket_matches_labels_case_insensitively(self, faker):
        research_context = self._make_context(faker, labels=["Research"])
        other_context = self._make_context(faker, labels=["Bug"])

        assert is_research_ticket(context=research_context) is True
        assert is_research_ticket(context=other_context) is False


class TestAgentFailureRouting:
    """Every agent step turns a classified non-zero exit into the same typed error."""

    def _make_context(self, faker) -> Context:
        return Context(
            project=Project(
                id=str(uuid4()),
                user_id=str(uuid4()),
                linear_project_id=str(uuid4()),
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path(f"/tmp/{faker.slug()}"),
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            ),
            auto_mode=False,
            task=LinearTask(
                id=str(uuid4()),
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at=datetime.now().isoformat(),
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

    @pytest.mark.asyncio
    async def test_plan_step_raises_classified_error_with_redacted_text(self, faker):
        context = self._make_context(faker)
        with (
            patch("demetra.workflows.plan.opencode_plan_agent", new_callable=AsyncMock) as mock_agent,
            patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock),
        ):
            mock_agent.return_value = (1, "", "credits exhausted; key sk-proj-abcdefghijklmnop")

            with pytest.raises(AgentQuotaError) as exc_info:
                await run_plan_step(context=context)

        assert exc_info.value.code == "quota_exhausted"
        assert "sk-proj-abcdefghijklmnop" not in str(exc_info.value)
        assert "[redacted-key]" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_build_step_raises_classified_error(self, faker):
        context = self._make_context(faker)
        context.session = Session(
            task_id=context.task.id,
            build_plan="plan",
            posted_to_linear=True,
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
            step="build",
        )
        with (
            patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as mock_agent,
            patch("demetra.workflows.build.update_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.build.record_session_step", new_callable=AsyncMock),
        ):
            mock_agent.return_value = (1, "", "UnknownError: Unexpected server error")

            with pytest.raises(AgentProviderError) as exc_info:
                await run_build_step(build_plan="plan", context=context)

        assert exc_info.value.code == "unknown_server_error"
        assert exc_info.value.retryable is False

    @pytest.mark.asyncio
    async def test_validate_step_raises_classified_error(self, faker):
        with patch("demetra.workflows.validate.opencode_validate_agent", new_callable=AsyncMock) as mock_agent:
            mock_agent.return_value = (1, "", "RATE_LIMIT_EXCEEDED: too many requests")

            with pytest.raises(AgentRateLimitError) as exc_info:
                await run_validate_agent(
                    target_path=Path(f"/tmp/{faker.slug()}"),
                    build_plan="plan",
                )

        assert exc_info.value.code == "rate_limited"
        assert exc_info.value.agent == "validate-agent"

    @pytest.mark.asyncio
    async def test_research_step_raises_classified_error_without_retry(self, faker):
        context = self._make_context(faker)
        with (
            patch("demetra.workflows.research.opencode_research_agent", new_callable=AsyncMock) as mock_agent,
            patch("demetra.workflows.research.update_session_step", new_callable=AsyncMock),
            patch("demetra.workflows.research._validate_research_ticket_prerequisites", new_callable=AsyncMock),
        ):
            mock_agent.return_value = (1, "", "credits exhausted; key sk-proj-abcdefghijklmnop")

            with pytest.raises(AgentQuotaError) as exc_info:
                await run_research_step(context=context)

        assert mock_agent.await_count == 1
        assert "sk-proj-abcdefghijklmnop" not in str(exc_info.value)


def _flow_context(
    faker,
    *,
    labels: list[str] | None = None,
    step: StepType = "initial",
    test_plan: str | None = None,
    auto_mode: bool = False,
    plan_loop: bool = False,
    task_id: str | None = None,
    build_plan: str = "",
) -> Context:
    task = LinearTask(
        id=task_id or str(uuid4()),
        identifier="MNT-343",
        title="Jev and FastTrack",
        description="Decide the session flow before the workflow runs",
        priority=1,
        created_at=datetime.now().isoformat(),
    )
    project = Project(
        id=str(uuid4()),
        user_id=str(uuid4()),
        linear_project_id=str(uuid4()),
        name="demetra",
        state="active",
        repository_url="https://github.com/test/demetra",
        repository_name="demetra",
        repository_owner="test",
        local_path=Path(f"/tmp/{faker.slug()}"),
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
    )
    session = Session(
        task_id=task.id,
        session_id="ses-fasttrack",
        build_plan=build_plan,
        posted_to_linear=bool(build_plan),
        step=step,
        labels=list(labels or []),
        test_plan=test_plan,
        created_at=datetime.now().isoformat(),
        updated_at=datetime.now().isoformat(),
    )
    return Context(
        project=project,
        auto_mode=auto_mode,
        plan_loop=plan_loop,
        task=task,
        branch_name="feature/mnt-343-jev-and-fasttrack",
        worktree_path=Path(f"/tmp/{faker.slug()}"),
        session=session,
    )


def _keep_session(context: Context):
    """Return a ``save_session`` stand-in that keeps the context's own session.

    ``run_plan_step`` replaces ``context.session`` with the saved record, so a
    bare mock would erase the flow label the gating depends on.

    Args:
        context: The workflow context whose session must survive the call.

    Returns:
        The stand-in coroutine.
    """

    async def _save(**kwargs):
        return context.session

    return _save


class TestPlanFastTrackGating:
    """Covers a FastTrack session planning without the Test plan agent."""

    @pytest.fixture
    def mock_plan_agent(self):
        with patch("demetra.workflows.plan.opencode_plan_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_read_plan_file(self):
        with patch("demetra.workflows.plan.read_plan_file", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_extract_questions(self):
        with patch("demetra.workflows.plan.extract_questions", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_save_session(self):
        with patch("demetra.workflows.plan.save_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_update_session_step(self):
        with patch("demetra.workflows.plan.update_session_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_test_plan_step(self):
        with patch("demetra.workflows.plan.run_test_plan_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_resolve_step(self):
        with patch("demetra.workflows.plan.run_resolve_step", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_test_plan_agent(self):
        with patch("demetra.workflows.test_plan.opencode_test_plan_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_plan_attempts(self):
        with patch("demetra.workflows.plan.MAX_ATTEMPTS", {"plan": 3}):
            yield

    @pytest.mark.asyncio
    async def test_a_fasttrack_session_plans_without_the_test_plan_agent(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
        mock_update_session_step,
        mock_run_test_plan_step,
        mock_test_plan_agent,
    ):
        context = _flow_context(faker, labels=["FastTrack"])
        mock_save_session.side_effect = _keep_session(context)
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = []

        result = await run_plan_step(context)

        assert result == "build plan"
        mock_run_test_plan_step.assert_not_awaited()
        mock_test_plan_agent.assert_not_awaited()
        steps = [call.kwargs["step"] for call in mock_update_session_step.await_args_list]
        assert steps == ["plan"]
        assert "test_plan" not in steps

    @pytest.mark.asyncio
    async def test_a_fasttrack_plan_loop_still_skips_the_test_plan_agent(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
        mock_update_session_step,
        mock_run_test_plan_step,
        mock_run_resolve_step,
        mock_plan_attempts,
    ):
        context = _flow_context(faker, labels=["FastTrack"], auto_mode=True, plan_loop=True)
        mock_save_session.side_effect = _keep_session(context)
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.side_effect = ["build plan v1", "build plan v2"]
        mock_extract_questions.side_effect = [["How does the flow decide?"], []]
        mock_run_resolve_step.return_value = "resolved answers"

        result = await run_plan_step(context)

        assert result == "build plan v2"
        assert mock_run_resolve_step.await_count == 1
        mock_run_test_plan_step.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_fasttrack_manual_approval_still_skips_the_test_plan_agent(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
        mock_update_session_step,
        mock_run_test_plan_step,
    ):
        context = _flow_context(faker, labels=["FastTrack"], auto_mode=False)
        mock_save_session.side_effect = _keep_session(context)
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = ["How does the flow decide?"]

        with patch("demetra.workflows.plan.user_input", new_callable=AsyncMock) as mock_user_input:
            mock_user_input.return_value = ("approve", "")
            result = await run_plan_step(context)

        assert result == "build plan"
        mock_run_test_plan_step.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("labels", [["FullFlow"], []])
    async def test_a_full_flow_session_still_runs_the_test_plan_agent(
        self,
        faker,
        labels,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
        mock_update_session_step,
        mock_run_test_plan_step,
        mock_plan_attempts,
        mock_run_resolve_step,
    ):
        context = _flow_context(faker, labels=labels, auto_mode=True, plan_loop=True)
        mock_save_session.side_effect = _keep_session(context)
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.side_effect = [["How does the flow decide?"], []]
        mock_run_resolve_step.return_value = "resolved answers"

        result = await run_plan_step(context)

        assert result == "build plan"
        mock_run_test_plan_step.assert_awaited_once()
        assert mock_run_test_plan_step.await_args.kwargs["context"] is context
        task = mock_run_test_plan_step.await_args.kwargs["task"]
        assert context.task.text in task
        assert "Resolved Answers:\nresolved answers" in task

    @pytest.mark.asyncio
    async def test_an_unlabelled_session_without_questions_passes_the_ticket_text(
        self,
        faker,
        mock_plan_agent,
        mock_read_plan_file,
        mock_extract_questions,
        mock_save_session,
        mock_update_session_step,
        mock_run_test_plan_step,
    ):
        context = _flow_context(faker, labels=[])
        mock_save_session.side_effect = _keep_session(context)
        mock_plan_agent.return_value = (0, "## Implementation Plan\nsteps", "")
        mock_read_plan_file.return_value = "build plan"
        mock_extract_questions.return_value = []

        await run_plan_step(context)

        mock_run_test_plan_step.assert_awaited_once_with(context=context, task=context.task.text)


class TestBuildFastTrackGating:
    """Covers a FastTrack build running one agent and keeping the CI loop."""

    @pytest.fixture
    def mock_build_agent(self):
        with patch("demetra.workflows.build.opencode_build_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_tests_agent(self):
        with patch("demetra.workflows.build.opencode_tests_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_build_fix_agent(self):
        with patch("demetra.workflows.build.opencode_build_fix_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_tests_fix_agent(self):
        with patch("demetra.workflows.build.opencode_tests_fix_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_build_fix_pass(self):
        with patch("demetra.workflows.build.run_build_fix_pass", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_git_add_all(self):
        with patch("demetra.workflows.build.git_add_all", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_validate_agent(self):
        with patch("demetra.workflows.build.run_validate_agent", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_review_agents(self):
        with patch("demetra.workflows.build.run_review_agents", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_run_lint_and_test(self):
        with patch("demetra.workflows.build.run_lint_and_test", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_bump_version(self):
        with patch("demetra.workflows.build.bump_project_version", return_value="1.16.0") as m:
            yield m

    @pytest.fixture
    def mock_origin_step(self):
        with patch(
            "demetra.workflows.build.get_primary_agent_session_origin_step",
            new_callable=AsyncMock,
            return_value="build",
        ) as m:
            yield m

    @pytest.fixture
    def mock_promote_session(self):
        with patch("demetra.workflows.build.promote_agent_session", new_callable=AsyncMock) as m:
            yield m

    @pytest.fixture
    def mock_published_status(self):
        with patch("demetra.services.persistence.database.publish_session_status", new_callable=AsyncMock) as m:
            yield m

    @pytest.mark.asyncio
    async def test_a_fasttrack_build_runs_one_agent(
        self,
        faker,
        db_task_id,
        db_session_id,
        mock_build_agent,
        mock_tests_agent,
        mock_origin_step,
        mock_promote_session,
        mock_published_status,
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        context = _flow_context(faker, labels=["FastTrack"], task_id=db_task_id, step="build")
        mock_build_agent.return_value = (0, "", "")

        await run_feature_and_tests_agents(context=context, build_plan="build plan", is_first_build=True)

        mock_build_agent.assert_awaited_once()
        mock_tests_agent.assert_not_awaited()
        published = [call.kwargs["state"] for call in mock_published_status.await_args_list]
        assert all("tests" not in state.active_steps for state in published)
        assert context.session is not None
        assert context.session.test_plan is None

    @pytest.mark.asyncio
    async def test_a_fasttrack_build_ignores_a_plan_left_from_the_full_flow(
        self,
        faker,
        db_task_id,
        db_session_id,
        mock_build_agent,
        mock_tests_agent,
        mock_origin_step,
        mock_promote_session,
        mock_published_status,
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        context = _flow_context(
            faker,
            labels=["FastTrack"],
            task_id=db_task_id,
            step="build",
            test_plan="## Test Plan\n- case",
        )
        mock_build_agent.return_value = (0, "", "")

        await run_feature_and_tests_agents(context=context, build_plan="build plan", is_first_build=True)

        mock_build_agent.assert_awaited_once()
        mock_tests_agent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_fasttrack_build_with_a_stale_test_plan_never_runs_the_tests_agents(
        self,
        faker,
        db_task_id,
        db_session_id,
        mock_build_agent,
        mock_tests_agent,
        mock_build_fix_agent,
        mock_tests_fix_agent,
        mock_run_build_fix_pass,
        mock_git_add_all,
        mock_run_validate_agent,
        mock_run_review_agents,
        mock_run_lint_and_test,
        mock_bump_version,
        mock_origin_step,
        mock_promote_session,
        mock_published_status,
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        context = _flow_context(
            faker,
            labels=["FastTrack"],
            task_id=db_task_id,
            step="build",
            test_plan="## Test Plan\n- case",
            auto_mode=True,
        )
        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

        await run_build_step("build plan", context)

        mock_tests_agent.assert_not_awaited()
        mock_tests_fix_agent.assert_not_awaited()
        mock_run_build_fix_pass.assert_not_awaited()
        mock_git_add_all.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_fasttrack_build_skips_the_test_agents_and_stages_before_validate(
        self,
        faker,
        db_task_id,
        db_session_id,
        mock_build_agent,
        mock_tests_agent,
        mock_build_fix_agent,
        mock_tests_fix_agent,
        mock_run_build_fix_pass,
        mock_git_add_all,
        mock_run_validate_agent,
        mock_run_review_agents,
        mock_run_lint_and_test,
        mock_bump_version,
        mock_origin_step,
        mock_promote_session,
        mock_published_status,
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        context = _flow_context(faker, labels=["FastTrack"], task_id=db_task_id, step="build", auto_mode=True)
        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.return_value = LintTestResult(has_errors=False, errors=None, ran_pytest=True)

        await run_build_step("build plan", context)

        mock_run_build_fix_pass.assert_not_awaited()
        mock_tests_fix_agent.assert_not_awaited()
        mock_tests_agent.assert_not_awaited()
        mock_git_add_all.assert_awaited_once()
        mock_run_validate_agent.assert_awaited_once()
        mock_run_review_agents.assert_awaited_once()
        mock_run_lint_and_test.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_fasttrack_build_keeps_the_lint_and_test_feedback_loop(
        self,
        faker,
        db_task_id,
        db_session_id,
        mock_build_agent,
        mock_tests_agent,
        mock_build_fix_agent,
        mock_tests_fix_agent,
        mock_run_build_fix_pass,
        mock_git_add_all,
        mock_run_validate_agent,
        mock_run_review_agents,
        mock_run_lint_and_test,
        mock_bump_version,
        mock_origin_step,
        mock_promote_session,
        mock_published_status,
    ):
        await upsert_pending_session(task_id=db_task_id, session_id=db_session_id)
        context = _flow_context(faker, labels=["FastTrack"], task_id=db_task_id, step="build", auto_mode=True)
        mock_build_agent.return_value = (0, "", "")
        mock_run_validate_agent.return_value = None
        mock_run_review_agents.return_value = None
        mock_run_lint_and_test.side_effect = [
            LintTestResult(has_errors=True, errors="E   assert False", ran_pytest=True),
            LintTestResult(has_errors=False, errors=None, ran_pytest=True),
        ]

        await run_build_step("build plan", context)

        assert mock_build_agent.await_count == 2
        second_task = mock_build_agent.await_args_list[1].kwargs["task"]
        assert "E   assert False" in second_task
        assert mock_run_lint_and_test.await_count == 2
