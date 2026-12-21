import copy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio

import demetra.services.linear.states as linear_states
from demetra.library.exceptions import EnvironmentConfigError, LinearConfigError, LinearError
from demetra.library.models import Context, LinearTask, Project, SessionEnvironment
from demetra.library.tables import project_environments, projects
from demetra.services.linear import (
    create_issue_relation,
    create_linear_ticket,
    create_research_ticket,
    extract_comments,
    extract_labels,
    get_issue_ids_by_state,
    get_issues_by_state,
    get_linear_task,
    get_linear_task_by_id,
    get_linked_projects,
    get_todo_issues,
    linear_cleanup,
    post_comment,
    update_ticket_status,
)
from demetra.services.linear.graphql import get_query
from demetra.services.linear.states import (
    LinearState,
    fetch_team_states,
    resolve_state_id,
)
from demetra.services.persistence.database import (
    create_project,
    list_messages,
)
from demetra.services.persistence.database import (
    get_connection as _get_connection,
)


class TestLinearService:
    @pytest.fixture
    def mock_linked(self, mock_linked_projects):
        with patch("demetra.services.linear.get_linked_projects", new_callable=AsyncMock) as m:
            m.return_value = mock_linked_projects
            yield m

    @pytest.fixture
    def mock_linear_settings(self):
        settings = {
            "team_id": "team-123",
            "default_state": "s1",
            "default_project": "p1",
            "feature_label_id": "l1",
            "states": {"todo": "state-todo"},
            "projects": {},
        }
        with patch("demetra.services.linear.LINEAR", settings):
            yield settings

    @pytest.mark.asyncio
    async def test_get_issues_by_state_walks_every_page_when_paginated(
        self,
        graphql_todo_issues_multiple_response_demetra: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        first = copy.deepcopy(graphql_todo_issues_multiple_response_demetra)
        first["data"]["issues"]["pageInfo"] = {"hasNextPage": True, "endCursor": "cursor-1"}
        second = copy.deepcopy(graphql_todo_issues_multiple_response_demetra)
        second["data"]["issues"]["pageInfo"] = {"hasNextPage": False, "endCursor": "cursor-2"}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.side_effect = [first, second]

            issues = await get_issues_by_state(state_name="todo", paginate=True)

        assert len(issues) == 4
        assert "after" not in mock_request.await_args_list[0].kwargs["variables"]
        assert mock_request.await_args_list[1].kwargs["variables"]["after"] == "cursor-1"

    @pytest.mark.asyncio
    async def test_get_issue_ids_by_state_walks_every_page(self, mock_linear_settings: dict):
        first = {"data": {"issues": {"nodes": [{"id": "a"}], "pageInfo": {"hasNextPage": True, "endCursor": "c-1"}}}}
        second = {"data": {"issues": {"nodes": [{"id": "b"}], "pageInfo": {"hasNextPage": False, "endCursor": "c-2"}}}}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.side_effect = [first, second]

            issue_ids = await get_issue_ids_by_state(state_name="todo")

        assert issue_ids == ["a", "b"]
        first_variables = mock_request.await_args_list[0].kwargs["variables"]
        assert "after" not in first_variables
        assert "updatedAt" not in first_variables["filter"]
        assert mock_request.await_args_list[1].kwargs["variables"]["after"] == "c-1"

    @pytest.mark.asyncio
    async def test_get_issue_ids_by_state_filters_on_recent_updates(self, mock_linear_settings: dict):
        page = {"data": {"issues": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        since = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = page

            await get_issue_ids_by_state(state_name="todo", updated_since=since)

        issue_filter = mock_request.await_args_list[0].kwargs["variables"]["filter"]
        assert issue_filter["updatedAt"] == {"gte": since.isoformat()}
        assert "state" in issue_filter

    @pytest.mark.asyncio
    async def test_get_issues_by_state_stops_after_the_first_page_without_pagination(
        self,
        graphql_todo_issues_multiple_response_demetra: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        page = copy.deepcopy(graphql_todo_issues_multiple_response_demetra)
        page["data"]["issues"]["pageInfo"] = {"hasNextPage": True, "endCursor": "cursor-1"}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = page

            issues = await get_issues_by_state(state_name="todo")

        assert len(issues) == 2
        mock_request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_linear_task_returns_first_by_priority(
        self,
        graphql_todo_issues_multiple_response_demetra: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_todo_issues_multiple_response_demetra

            task = await get_linear_task("demetra")

        assert task is not None

    @pytest.mark.asyncio
    async def test_get_linear_task_returns_none_when_no_issues(
        self,
        graphql_empty_response: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_empty_response

            task = await get_linear_task("demetra")

        assert task is None

    @pytest.mark.asyncio
    async def test_update_ticket_status_returns_true_on_success(
        self,
        graphql_update_success_response: dict,
    ):
        with (
            patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request,
        ):
            mock_request.return_value = graphql_update_success_response
            result = await update_ticket_status("issue-1", "state-1")

        assert result is True

    @pytest.mark.asyncio
    async def test_post_comment_returns_the_comment_id_on_success(
        self,
        graphql_comment_success_response: dict,
    ):
        with (
            patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request,
        ):
            mock_request.return_value = graphql_comment_success_response
            result = await post_comment("issue-1", "Test comment")

        assert result == graphql_comment_success_response["data"]["commentCreate"]["comment"]["id"]

    @pytest.mark.asyncio
    async def test_post_comment_returns_none_on_failure(
        self,
        graphql_comment_failure_response: dict,
    ):
        with (
            patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request,
        ):
            mock_request.return_value = graphql_comment_failure_response
            result = await post_comment("issue-1", "Test comment")

        assert result is None

    @pytest.mark.asyncio
    async def test_get_todo_issues_includes_comments(
        self,
        graphql_todo_issues_response_with_comments: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        mock_linear_settings["comments"] = {}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_todo_issues_response_with_comments

            issues = await get_todo_issues("demetra")

        assert len(issues) == 1
        assert len(issues[0].message_bodies) == 3
        assert issues[0].message_bodies[0] == "First question from the team?"
        assert issues[0].message_bodies[1] == "Answer to first question"
        assert issues[0].message_bodies[2] == "Second question about the implementation?"

    @pytest.mark.asyncio
    async def test_linear_task_text_includes_comments(
        self,
        graphql_todo_issues_response_with_comments: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_todo_issues_response_with_comments

            issues = await get_todo_issues("demetra")

        task_text = issues[0].text
        assert "Comments:" in task_text
        assert "First question" in task_text
        assert "Second question" in task_text

    @pytest.mark.asyncio
    async def test_get_todo_issues_filter_labels_skips_non_matching(
        self,
        graphql_todo_issues_response_with_labels: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        mock_linear_settings["filter_labels"] = ["backend"]

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_todo_issues_response_with_labels

            issues = await get_todo_issues("demetra")

        assert issues == []

    @pytest.mark.asyncio
    async def test_get_todo_issues_filter_labels_case_insensitive(
        self,
        graphql_todo_issues_response_with_labels: dict,
        mock_linked: AsyncMock,
        mock_linear_settings: dict,
    ):
        mock_linear_settings["filter_labels"] = ["FRONTEND"]

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_todo_issues_response_with_labels

            issues = await get_todo_issues("demetra")

        assert len(issues) == 1


class TestExtractComments:
    def test_extract_unresolved_comments_with_children(self):
        issue = {
            "comments": {
                "nodes": [
                    {
                        "body": "Parent question",
                        "resolvedAt": None,
                        "children": {
                            "edges": [
                                {"node": {"body": "Reply answer"}},
                            ]
                        },
                    }
                ]
            }
        }
        result = extract_comments(issue)
        assert result == ["Parent question", "Reply answer"]

    def test_extract_skips_resolved_comments(self):
        issue = {
            "comments": {
                "nodes": [
                    {"body": "Resolved question", "resolvedAt": "2026-01-01T00:00:00Z", "children": {"edges": []}},
                    {"body": "Unresolved question", "resolvedAt": None, "children": {"edges": []}},
                ]
            }
        }
        result = extract_comments(issue)
        assert result == ["Unresolved question"]

    def test_extract_handles_missing_child_body(self):
        issue = {
            "comments": {
                "nodes": [
                    {
                        "body": "Parent",
                        "resolvedAt": None,
                        "children": {"edges": [{"node": {"body": None}}]},
                    }
                ]
            }
        }
        result = extract_comments(issue)
        assert result == ["Parent"]


class TestExtractLabels:
    def test_extract_labels_returns_names(self):
        issue = {
            "labels": {
                "nodes": [
                    {"id": "l1", "name": "bug"},
                    {"id": "l2", "name": "frontend"},
                ]
            }
        }
        assert extract_labels(issue) == ["bug", "frontend"]

    def test_extract_labels_skips_missing_name(self):
        issue = {
            "labels": {
                "nodes": [
                    {"id": "l1", "name": "bug"},
                    {"id": "l2", "name": None},
                    {"id": "l3"},
                ]
            }
        }
        assert extract_labels(issue) == ["bug"]


class TestGetLinkedProjects:
    @pytest_asyncio.fixture(autouse=True)
    async def _clean_projects(self, setup_test_db):
        yield
        async with _get_connection() as conn:
            await conn.execute(project_environments.delete())
            await conn.execute(projects.delete())
            await conn.commit()

    @pytest.mark.asyncio
    async def test_get_linked_projects_returns_mapping(self, faker, setup_test_db):
        proj_a = await create_project(
            user_id="user-1",
            name="project-alpha",
            repository_url="https://github.com/owner/alpha",
            repository_owner="owner",
            repository_name="alpha",
            linear_project_id="linear-proj-aaa",
        )
        proj_b = await create_project(
            user_id="user-2",
            name="project-beta",
            repository_url="https://github.com/owner/beta",
            repository_owner="owner",
            repository_name="beta",
            linear_project_id="linear-proj-bbb",
        )

        result = await get_linked_projects()

        assert result["linear-proj-aaa"] == (proj_a["id"], "user-1")
        assert result["project-alpha"] == (proj_a["id"], "user-1")
        assert result["linear-proj-bbb"] == (proj_b["id"], "user-2")
        assert result["project-beta"] == (proj_b["id"], "user-2")


class TestCreateLinearTicket:
    @pytest.fixture(autouse=True)
    def mock_linear_settings(self):
        with patch(
            "demetra.settings.LINEAR",
            {"team_id": "team-123", "default_state": "state-default", "states": {}},
        ):
            yield

    @pytest.fixture
    def mock_get_query(self):
        with patch("demetra.services.linear.get_query", new_callable=AsyncMock) as m:
            yield m

    @pytest.mark.asyncio
    async def test_create_ticket_raises_on_failure(
        self,
        graphql_create_ticket_failure_response: dict,
        mock_get_query: AsyncMock,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_create_ticket_failure_response

            with pytest.raises(LinearError, match="Failed to create Linear ticket"):
                await create_linear_ticket(
                    title="Test",
                    description="Test",
                    technical_requirements="Test",
                    acceptance_criteria="Test",
                )

    @pytest.mark.asyncio
    async def test_create_ticket_raises_when_no_issue_data(
        self,
        graphql_create_ticket_no_issue_response: dict,
        mock_get_query: AsyncMock,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_create_ticket_no_issue_response

            with pytest.raises(LinearError, match="success but no issue data"):
                await create_linear_ticket(
                    title="Test",
                    description="Test",
                    technical_requirements="Test",
                    acceptance_criteria="Test",
                )


class TestCreateResearchTicket:
    @pytest.fixture
    def mock_get_query(self):
        with patch("demetra.services.linear.get_query", new_callable=AsyncMock) as m:
            m.return_value = "mutation IssueCreate..."
            yield m

    @pytest.fixture
    def mock_labels(self):
        settings = {
            "feature_label_id": "feature-label",
            "backend_label_id": "backend-label",
            "frontend_label_id": "frontend-label",
        }
        with patch("demetra.services.linear.LINEAR", settings):
            yield settings

    @pytest.fixture
    def mock_config(self):
        def _linear_state(self, name: str) -> str:
            values = {"prd": "state-prd"}
            if name in values:
                return values[name]
            raise EnvironmentConfigError(f"Environment key 'LINEAR_STATE_{name.upper()}_ID' is not configured")

        def _linear_value(self, name: str) -> str:
            values = {"team_id": "team-123"}
            if name in values:
                return values[name]
            raise EnvironmentConfigError(f"Environment key 'LINEAR_{name.upper()}' is not configured")

        with (
            patch.object(SessionEnvironment, "linear_state", _linear_state),
            patch.object(SessionEnvironment, "linear_value", _linear_value),
        ):
            yield

    @staticmethod
    def _make_context(labels=None, priority=2, linear_project_id="linear-project-1"):
        return Context(
            project=Project(
                id="project-id",
                user_id="user-id",
                linear_project_id="linear-project-1",
                name="demetra",
                state="active",
                repository_url="https://github.com/test/demetra",
                repository_name="demetra",
                repository_owner="test",
                local_path=Path("/tmp/demetra"),
                created_at="2026-01-01T00:00:00",
                updated_at="2026-01-01T00:00:00",
            ),
            auto_mode=False,
            task=LinearTask(
                id="issue-1",
                identifier="MNT-123",
                title="Research something",
                description="desc",
                priority=priority,
                created_at="2026-01-01T00:00:00",
                tags=labels or [],
                linear_project_id=linear_project_id,
            ),
            branch_name="feature/test",
            worktree_path=Path("/tmp/demetra"),
            session=None,
        )

    @pytest.mark.asyncio
    async def test_create_research_ticket_adds_frontend_label(
        self,
        graphql_create_ticket_success_response: dict,
        mock_get_query: AsyncMock,
        mock_labels: dict,
        mock_config: AsyncMock,
    ):
        context = self._make_context(labels=["Research", "Frontend"])

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_create_ticket_success_response
            await create_research_ticket(context=context, report="report")

        _, kwargs = mock_request.call_args
        assert kwargs["variables"]["input"]["labelIds"] == ["feature-label", "frontend-label"]

    @pytest.mark.asyncio
    async def test_create_research_ticket_adds_both_labels_case_insensitively(
        self,
        graphql_create_ticket_success_response: dict,
        mock_get_query: AsyncMock,
        mock_labels: dict,
        mock_config: AsyncMock,
    ):
        context = self._make_context(labels=["Research", "backend", "frontend"])

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_create_ticket_success_response
            await create_research_ticket(context=context, report="report")

        _, kwargs = mock_request.call_args
        assert kwargs["variables"]["input"]["labelIds"] == ["feature-label", "backend-label", "frontend-label"]

    @pytest.mark.asyncio
    async def test_create_research_ticket_raises_without_project(
        self,
        mock_get_query: AsyncMock,
        mock_labels: dict,
        mock_config: AsyncMock,
    ):
        context = self._make_context(linear_project_id=None)

        with pytest.raises(LinearConfigError, match="has no project"):
            await create_research_ticket(context=context, report="report")

    @pytest.mark.asyncio
    async def test_create_research_ticket_raises_without_prd_state(
        self,
        mock_get_query: AsyncMock,
        mock_labels: dict,
    ):
        def _linear_state(self, name: str) -> str:
            if name == "prd":
                raise EnvironmentConfigError("Environment key 'LINEAR_STATE_PRD_ID' is not configured")
            return "state-prd"

        def _linear_value(self, name: str) -> str:
            if name == "team_id":
                return "team-123"
            raise EnvironmentConfigError(f"Environment key 'LINEAR_{name.upper()}' is not configured")

        context = self._make_context()
        with (
            patch.object(SessionEnvironment, "linear_state", _linear_state),
            patch.object(SessionEnvironment, "linear_value", _linear_value),
            pytest.raises(LinearConfigError, match="'prd' is not configured"),
        ):
            await create_research_ticket(context=context, report="report")

    @pytest.mark.asyncio
    async def test_create_research_ticket_raises_on_graphql_error(
        self,
        mock_get_query: AsyncMock,
        mock_labels: dict,
        mock_config: AsyncMock,
    ):
        context = self._make_context(labels=["Research", "Backend"])
        response = {"data": None, "errors": [{"message": "Invalid label id"}]}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.side_effect = [
                {"data": {"issues": {"nodes": []}}},
                response,
            ]
            with pytest.raises(LinearError, match="Invalid label id"):
                await create_research_ticket(context=context, report="report")

    @pytest.mark.asyncio
    async def test_create_research_ticket_reuses_existing_issue(
        self,
        mock_get_query: AsyncMock,
        mock_labels: dict,
        mock_config: AsyncMock,
    ):
        context = self._make_context(labels=["Research"])
        existing = {"id": "existing-1", "identifier": "MNT-42", "title": "Research: MNT-123 — Research something"}

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.side_effect = [
                {"data": {"issues": {"nodes": [existing]}}},
                {"data": {"issueUpdate": {"success": True, "issue": existing}}},
            ]
            result = await create_research_ticket(context=context, report="report")

        assert result == {
            "ticket_id": "existing-1",
            "identifier": "MNT-42",
            "title": "Research: MNT-123 — Research something",
        }
        assert mock_request.await_count == 2
        first_kwargs = mock_request.call_args_list[0].kwargs
        assert first_kwargs["variables"] == {
            "projectId": "linear-project-1",
            "title": "Research: MNT-123 — Research something",
        }
        second_kwargs = mock_request.call_args_list[1].kwargs
        assert second_kwargs["variables"] == {"id": "existing-1", "input": {"description": "report"}}

    @pytest.mark.asyncio
    async def test_create_research_ticket_raises_without_team_id(
        self,
        mock_get_query: AsyncMock,
        mock_labels: dict,
    ):
        def _linear_state(self, name: str) -> str:
            if name == "prd":
                return "state-prd"
            raise EnvironmentConfigError(f"Environment key 'LINEAR_STATE_{name.upper()}_ID' is not configured")

        def _linear_value(self, name: str) -> str:
            if name == "team_id":
                raise EnvironmentConfigError("Environment key 'LINEAR_TEAM_ID' is not configured")
            return "team-123"

        context = self._make_context()
        with (
            patch.object(SessionEnvironment, "linear_state", _linear_state),
            patch.object(SessionEnvironment, "linear_value", _linear_value),
            pytest.raises(LinearConfigError, match="team id is not configured"),
        ):
            await create_research_ticket(context=context, report="report")


class TestCreateIssueRelation:
    @pytest.mark.asyncio
    async def test_create_issue_relation_uses_custom_relation_type(self):
        with patch("demetra.services.linear.get_query", new_callable=AsyncMock):
            with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
                mock_request.return_value = {"data": {"issueRelationCreate": {"success": True}}}

                await create_issue_relation(task_id="issue-1", related_task_id="issue-2", relation_type="blocks")

                _, kwargs = mock_request.call_args

        assert kwargs["variables"]["input"]["type"] == "blocks"

    @pytest.mark.asyncio
    async def test_create_issue_relation_returns_false_on_empty_response(self):
        with patch("demetra.services.linear.get_query", new_callable=AsyncMock):
            with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
                mock_request.return_value = None

                result = await create_issue_relation(task_id="issue-1", related_task_id="issue-2")

        assert result is False

    @pytest.mark.asyncio
    async def test_create_issue_relation_returns_false_on_missing_data(self):
        with patch("demetra.services.linear.get_query", new_callable=AsyncMock):
            with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
                mock_request.return_value = {"errors": ["nope"]}

                result = await create_issue_relation(task_id="issue-1", related_task_id="issue-2")

        assert result is False


class TestGetLinearTaskById:
    @pytest.fixture(autouse=True)
    def mock_comment_pages(self):
        """Keep the paginated comment fetch of the mirror local.

        The mirror reads the complete comment connection of an issue before it
        stores it, so the request has to be answered without the Linear API.
        """
        with patch(
            "demetra.services.linear.mirror.graphql_request",
            new_callable=AsyncMock,
        ) as mock_request:
            mock_request.return_value = {
                "data": {"issue": {"comments": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}
            }
            yield mock_request

    @pytest.fixture
    def mock_linked(self, mock_linked_projects):
        with patch("demetra.services.linear.get_linked_projects", new_callable=AsyncMock) as m:
            m.return_value = mock_linked_projects
            yield m

    @pytest.mark.asyncio
    async def test_get_linear_task_by_id_mirrors_the_comments(
        self,
        graphql_get_issue_by_id_response_with_comments: dict,
        mock_linked: AsyncMock,
    ):
        issue = graphql_get_issue_by_id_response_with_comments["data"]["issue"]

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_get_issue_by_id_response_with_comments
            task = await get_linear_task_by_id(issue["id"])

        assert task is not None
        messages = await list_messages(issue["id"])

        assert [message.body for message in messages] == [
            "First question from the team?",
            "Answer to first question",
            "Second question about the implementation?",
        ]
        assert messages[1].parent_id == messages[0].id
        assert messages[2].parent_id is None

    @pytest.mark.asyncio
    async def test_the_issue_query_selects_the_comment_ids(self):
        """The mirror keys comments by their id, so the query has to fetch it."""
        query = await get_query(name="get_issue_by_id")

        comment_block = query.split("comments(first: 100")[1].split("children")[0]
        assert "id" in comment_block

    @pytest.mark.asyncio
    async def test_get_linear_task_by_id_returns_none_when_not_found(
        self,
        graphql_get_issue_by_id_not_found_response: dict,
        mock_linked: AsyncMock,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_get_issue_by_id_not_found_response

            task = await get_linear_task_by_id("invalid-id")

        assert task is None

    @pytest.mark.asyncio
    async def test_get_linear_task_by_id_extracts_comments(
        self,
        graphql_get_issue_by_id_response_with_comments: dict,
        mock_linked: AsyncMock,
    ):
        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = graphql_get_issue_by_id_response_with_comments

            task = await get_linear_task_by_id("issue-1")

        assert task is not None
        assert len(task.message_bodies) > 0
        assert "First question" in task.message_bodies[0]
        assert "Answer to first question" in task.message_bodies[1]

    @pytest.mark.asyncio
    async def test_get_linear_task_by_id_treats_a_null_description_as_empty(
        self,
        graphql_get_issue_by_id_response_with_comments: dict,
        mock_linked: AsyncMock,
    ):
        response = copy.deepcopy(graphql_get_issue_by_id_response_with_comments)
        response["data"]["issue"]["description"] = None

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = response

            task = await get_linear_task_by_id("issue-1")

        assert task is not None
        assert task.description == ""
        assert task.text.startswith(f"{task.title.strip()}\n()")


class TestLinearCleanup:
    @pytest.fixture
    def mock_linear_settings(self, linear_full_settings):
        with patch("demetra.settings.LINEAR", linear_full_settings):
            yield linear_full_settings

    @pytest.fixture
    def mock_print_message(self):
        with patch("demetra.services.linear.print_message"):
            yield

    @pytest.fixture(autouse=True)
    def mock_empty_user_environment(self):
        with patch("demetra.services.linear.get_user_environments_decrypted", new_callable=AsyncMock, return_value={}):
            yield

    @pytest.mark.asyncio
    async def test_cleanup_success_moves_to_in_review(
        self,
        faker,
        mock_linear_settings: dict,
        mock_print_message,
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
                created_at="2026-01-01T00:00:00",
                updated_at="2026-01-01T00:00:00",
            ),
            auto_mode=False,
            task=LinearTask(
                id="linear-task-123",
                identifier="MNT-123",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at="2026-01-01T00:00:00",
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        with patch("demetra.services.linear.update_ticket_status", new_callable=AsyncMock) as mock_update:
            await linear_cleanup(context, is_success=True)

        mock_update.assert_awaited_once_with(
            task_id="linear-task-123",
            state_id=mock_linear_settings["states"]["in_review"],
        )

    @pytest.mark.asyncio
    async def test_cleanup_failure_moves_to_todo(
        self,
        faker,
        mock_linear_settings: dict,
        mock_print_message,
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
                created_at="2026-01-01T00:00:00",
                updated_at="2026-01-01T00:00:00",
            ),
            auto_mode=False,
            task=LinearTask(
                id="linear-task-456",
                identifier="MNT-456",
                title=faker.sentence(),
                description=faker.text(),
                priority=1,
                created_at="2026-01-01T00:00:00",
            ),
            branch_name="feature/test",
            worktree_path=Path(f"/tmp/{faker.slug()}"),
            session=None,
        )

        with patch("demetra.services.linear.update_ticket_status", new_callable=AsyncMock) as mock_update:
            await linear_cleanup(context, is_success=False)

        mock_update.assert_awaited_once_with(
            task_id="linear-task-456",
            state_id=mock_linear_settings["states"]["todo"],
        )


class TestResolveLinearState:
    TEAM_STATES = [
        LinearState(id="state-failed", name="Failed", type="started"),
        LinearState(id="state-awaiting", name="Awaiting Input", type="started"),
        LinearState(id="state-todo", name="Todo", type="unstarted"),
    ]

    @pytest.mark.asyncio
    async def test_resolves_the_column_named_after_the_state(self):
        """A configured id pointing at another column must not win: the reported
        symptom was a ticket parked in 'Failed' instead of 'Awaiting Input'."""
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=self.TEAM_STATES,
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-failed", team_id="team-123"
            )

        assert state_id == "state-awaiting"
        assert warning is not None
        assert "'Failed'" in warning
        assert "'Awaiting Input'" in warning

    @pytest.mark.asyncio
    async def test_keeps_the_configured_id_when_it_is_the_named_column(self):
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=self.TEAM_STATES,
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-awaiting", team_id="team-123"
            )

        assert state_id == "state-awaiting"
        assert warning is None

    @pytest.mark.asyncio
    async def test_reports_a_configured_id_from_another_team(self):
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=self.TEAM_STATES,
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-unknown", team_id="team-123"
            )

        assert state_id == "state-awaiting"
        assert warning is not None
        assert "not a column of team team-123" in warning

    @pytest.mark.asyncio
    async def test_keeps_the_configured_id_without_a_team(self):
        with patch("demetra.services.linear.states.fetch_team_states", new_callable=AsyncMock) as mock_fetch:
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-failed", team_id=None
            )

        assert state_id == "state-failed"
        assert warning is None
        mock_fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_refuses_a_configured_id_for_a_missing_awaiting_input_column(self):
        """A team without an 'Awaiting Input' column must not park the ticket in
        the column the configured id happens to point at."""
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=[
                LinearState(id="state-failed", name="Failed", type="started"),
                LinearState(id="state-todo", name="Todo", type="unstarted"),
            ],
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-failed", team_id="team-123"
            )

        assert state_id is None
        assert warning is not None
        assert "'Failed'" in warning
        assert "no 'Awaiting Input' column" in warning

    @pytest.mark.asyncio
    async def test_keeps_an_unknown_configured_id_for_a_missing_awaiting_input_column(self):
        """An id that is not one of the team's columns cannot be checked, so the
        configured value is kept."""
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=[LinearState(id="state-todo", name="Todo", type="unstarted")],
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-elsewhere", team_id="team-123"
            )

        assert state_id == "state-elsewhere"
        assert warning is None

    @pytest.mark.asyncio
    async def test_keeps_the_configured_id_when_the_columns_are_unavailable(self):
        with patch(
            "demetra.services.linear.states.fetch_team_states",
            new_callable=AsyncMock,
            return_value=[],
        ):
            state_id, warning = await resolve_state_id(
                name="awaiting_input", configured_id="state-failed", team_id="team-123"
            )

        assert state_id == "state-failed"
        assert warning is None

    @pytest.mark.asyncio
    async def test_fetch_team_states_caches_per_team(self):
        response = {
            "data": {
                "team": {"id": "team-123", "states": {"nodes": [{"id": "s1", "name": "Todo", "type": "unstarted"}]}}
            }
        }

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = response
            await fetch_team_states("team-123")
            await fetch_team_states("team-123")

        mock_request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_team_states_refetches_an_expired_cache(self):
        """A renamed column is picked up without restarting the process."""
        response = {
            "data": {
                "team": {"id": "team-123", "states": {"nodes": [{"id": "s1", "name": "Todo", "type": "unstarted"}]}}
            }
        }

        with patch("demetra.services.linear.graphql_request", new_callable=AsyncMock) as mock_request:
            mock_request.return_value = response
            await fetch_team_states("team-123")
            fetched_at, states = linear_states._TEAM_STATES["team-123"]
            linear_states._TEAM_STATES["team-123"] = (fetched_at - linear_states._TEAM_STATES_TTL, states)
            await fetch_team_states("team-123")

        assert mock_request.await_count == 2

    @pytest.mark.asyncio
    async def test_fetch_team_states_returns_empty_when_linear_fails(self):
        with patch(
            "demetra.services.linear.graphql_request",
            new_callable=AsyncMock,
            side_effect=LinearError("Linear API error: timeout"),
        ):
            states = await fetch_team_states("team-123")

        assert states == []
