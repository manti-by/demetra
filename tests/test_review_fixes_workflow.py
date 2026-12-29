from contextlib import ExitStack
from pathlib import Path
from unittest.mock import ANY, AsyncMock, patch

import pytest

from demetra.library.exceptions import WikiError
from demetra.library.models import LinearTask, Session
from demetra.services import wiki as wiki_service
from demetra.workflows.review_fixes import run_review_fixes_workflow


PROJECT_DATA = {
    "id": "proj-1",
    "user_id": "user-1",
    "linear_project_id": "linear-1",
    "name": "test-project",
    "repository_url": "https://github.com/owner/repo.git",
    "repository_name": "repo",
    "repository_owner": "owner",
    "local_path": "/tmp/test-project",
    "state": "active",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}

SESSION = Session(
    task_id="TASK-123",
    build_plan="plan",
    posted_to_linear=True,
    created_at="2026-01-01T00:00:00Z",
    updated_at="2026-01-01T00:00:00Z",
    step="completed",
    project_id="proj-1",
    user_id="user-1",
    pr_link="https://github.com/owner/repo/pull/42",
)

TASK = LinearTask(
    id="TASK-123",
    kind="linear",
    identifier="MNT-123",
    title="Address review threads",
    description="Fix findings",
)

THREADS: list[dict] = [
    {
        "path": "demetra/app.py",
        "line": 12,
        "isOutdated": False,
        "comments": {"nodes": [{"body": "Handle missing header", "author": {"login": "reviewer"}}]},
    }
]


@pytest.fixture
def base_mocks(tmp_path: Path):
    worktree_path = tmp_path / "worktree"
    worktree_path.mkdir()
    with ExitStack() as stack:
        mock_get_session = stack.enter_context(
            patch("demetra.workflows.review_fixes.get_session", new_callable=AsyncMock)
        )
        stack.enter_context(patch("demetra.workflows.review_fixes.setup_session_logging", new_callable=AsyncMock))
        mock_get_project = stack.enter_context(
            patch("demetra.workflows.review_fixes.get_project_by_id_system", new_callable=AsyncMock)
        )
        mock_get_env = stack.enter_context(
            patch("demetra.workflows.review_fixes.get_project_environments", new_callable=AsyncMock)
        )
        mock_get_user_env = stack.enter_context(
            patch("demetra.workflows.review_fixes.get_user_environments_decrypted", new_callable=AsyncMock)
        )
        stack.enter_context(patch("demetra.workflows.review_fixes.setup_project_venv", new_callable=AsyncMock))
        mock_pr_info = stack.enter_context(patch("demetra.workflows.review_fixes.get_pr_info", new_callable=AsyncMock))
        stack.enter_context(patch("demetra.workflows.review_fixes.git_fetch", new_callable=AsyncMock))
        mock_wt_create = stack.enter_context(
            patch("demetra.workflows.review_fixes.git_worktree_create", new_callable=AsyncMock)
        )
        mock_wt_remove = stack.enter_context(
            patch("demetra.workflows.review_fixes.git_worktree_remove", new_callable=AsyncMock)
        )
        mock_threads = stack.enter_context(
            patch("demetra.workflows.review_fixes.get_unresolved_review_threads", new_callable=AsyncMock)
        )
        mock_agent = stack.enter_context(
            patch("demetra.workflows.review_fixes.opencode_review_fixes_agent", new_callable=AsyncMock)
        )
        mock_add_all = stack.enter_context(patch("demetra.workflows.review_fixes.git_add_all", new_callable=AsyncMock))
        mock_has_unpushed = stack.enter_context(
            patch("demetra.workflows.review_fixes.git_has_unpushed_commits", new_callable=AsyncMock)
        )
        mock_commit = stack.enter_context(patch("demetra.workflows.review_fixes.git_commit", new_callable=AsyncMock))
        mock_push = stack.enter_context(patch("demetra.workflows.review_fixes.git_force_push", new_callable=AsyncMock))
        mock_pr_comment = stack.enter_context(
            patch("demetra.workflows.review_fixes.pr_comment", new_callable=AsyncMock)
        )
        mock_resolve_task = stack.enter_context(
            patch("demetra.workflows.review_fixes.resolve_task_by_id", new_callable=AsyncMock)
        )
        mock_write_wiki = stack.enter_context(
            patch("demetra.workflows.review_fixes.write_session_wiki_page", new_callable=AsyncMock)
        )
        mock_update_step = stack.enter_context(
            patch("demetra.workflows.review_fixes.update_session_step", new_callable=AsyncMock)
        )
        mock_record_step = stack.enter_context(
            patch("demetra.workflows.review_fixes.set_session_step", new_callable=AsyncMock)
        )
        mock_capture = stack.enter_context(
            patch("demetra.workflows.review_fixes.capture_agent_session", new_callable=AsyncMock)
        )
        stack.enter_context(patch("demetra.workflows.review_fixes.print_message"))
        mock_get_session.return_value = SESSION
        mock_get_project.return_value = PROJECT_DATA
        mock_get_env.return_value = {}
        mock_get_user_env.return_value = {}
        mock_pr_info.return_value = ("feature/branch", "master")
        mock_wt_create.return_value = worktree_path
        mock_threads.return_value = THREADS
        mock_agent.return_value = (0, "ok", "")
        mock_add_all.return_value = True
        mock_has_unpushed.return_value = False
        mock_pr_comment.return_value = True
        mock_resolve_task.return_value = TASK
        yield {
            "worktree_path": worktree_path,
            "mock_get_project": mock_get_project,
            "mock_get_env": mock_get_env,
            "mock_wt_remove": mock_wt_remove,
            "mock_add_all": mock_add_all,
            "mock_has_unpushed": mock_has_unpushed,
            "mock_commit": mock_commit,
            "mock_push": mock_push,
            "mock_pr_comment": mock_pr_comment,
            "mock_resolve_task": mock_resolve_task,
            "mock_write_wiki": mock_write_wiki,
            "mock_update_step": mock_update_step,
            "mock_record_step": mock_record_step,
            "mock_capture": mock_capture,
        }


class TestRunReviewFixesWorkflow:
    @pytest.mark.asyncio
    async def test_reports_build_while_the_fix_agent_runs(self, base_mocks):
        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        assert [call.kwargs["step"] for call in base_mocks["mock_update_step"].await_args_list] == [
            "completed",
        ]
        base_mocks["mock_record_step"].assert_awaited_once_with(task_id="TASK-123", step="build")
        assert base_mocks["mock_capture"].await_args_list[0].kwargs["step"] == "build"

    @pytest.mark.asyncio
    async def test_restores_the_step_when_the_project_is_missing(self, base_mocks):
        base_mocks["mock_get_project"].return_value = None

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-missing",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is False
        assert [call.kwargs["step"] for call in base_mocks["mock_update_step"].await_args_list] == [
            "completed",
        ]

    @pytest.mark.asyncio
    async def test_restores_the_step_when_the_environment_load_fails(self, base_mocks):
        base_mocks["mock_get_env"].side_effect = ValueError("bad environment")

        with pytest.raises(ValueError, match="bad environment"):
            await run_review_fixes_workflow(
                task_id="TASK-123",
                project_id="proj-1",
                pr_number=42,
                full_name="owner/repo",
            )

        assert [call.kwargs["step"] for call in base_mocks["mock_update_step"].await_args_list] == [
            "completed",
        ]

    @pytest.mark.asyncio
    async def test_writes_wiki_to_worktree_stages_and_commits_before_push(self, base_mocks):
        events: list[str] = []
        worktree_path = base_mocks["worktree_path"]

        async def record_add(**kwargs):
            events.append("add")
            return True

        async def record_wiki(*, context, wiki_root):
            events.append("wiki")
            assert wiki_root == worktree_path / "wiki"
            assert context.worktree_path == worktree_path

        async def record_commit(**kwargs):
            events.append("commit")

        async def record_push(**kwargs):
            events.append("push")

        async def record_remove(**kwargs):
            events.append("remove")

        base_mocks["mock_add_all"].side_effect = record_add
        base_mocks["mock_write_wiki"].side_effect = record_wiki
        base_mocks["mock_commit"].side_effect = record_commit
        base_mocks["mock_push"].side_effect = record_push
        base_mocks["mock_wt_remove"].side_effect = record_remove

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        assert events == ["add", "wiki", "add", "commit", "push", "remove"]
        assert list(wiki_service.PAGES_ROOT.glob("*.md")) == []
        assert not wiki_service.INDEX_PATH.exists()

    @pytest.mark.asyncio
    async def test_commits_wiki_when_agent_already_committed_changes(self, base_mocks):
        base_mocks["mock_add_all"].side_effect = [False, True]
        base_mocks["mock_has_unpushed"].return_value = True

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        base_mocks["mock_write_wiki"].assert_awaited_once()
        assert base_mocks["mock_write_wiki"].await_args.kwargs["wiki_root"] == base_mocks["worktree_path"] / "wiki"
        assert base_mocks["mock_add_all"].await_count == 2
        base_mocks["mock_commit"].assert_awaited_once()
        base_mocks["mock_push"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_wiki_failure_is_best_effort_and_still_commits_staged_fixes(self, base_mocks):
        base_mocks["mock_write_wiki"].side_effect = WikiError("LLM unavailable")

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        base_mocks["mock_add_all"].assert_awaited_once()
        base_mocks["mock_commit"].assert_awaited_once()
        base_mocks["mock_push"].assert_awaited_once()
        base_mocks["mock_wt_remove"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_changes_skips_wiki_write_and_commit(self, base_mocks):
        base_mocks["mock_add_all"].return_value = False
        base_mocks["mock_has_unpushed"].return_value = False

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        base_mocks["mock_write_wiki"].assert_not_awaited()
        base_mocks["mock_commit"].assert_not_awaited()
        base_mocks["mock_push"].assert_not_awaited()

    @pytest.mark.asyncio
    async def test_posts_failure_comment_when_push_fails(self, base_mocks):
        base_mocks["mock_push"].side_effect = RuntimeError("Force push failed: ssh: Could not resolve hostname")

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is False
        base_mocks["mock_pr_comment"].assert_awaited_once_with(
            pr_number=42,
            full_name="owner/repo",
            body="Failed to apply review fixes for PR #42: Force push failed: ssh: Could not resolve hostname",
            target_path=base_mocks["worktree_path"],
            environment=ANY,
            project_id="proj-1",
        )
        base_mocks["mock_wt_remove"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failure_comment_error_does_not_mask_workflow_failure(self, base_mocks):
        base_mocks["mock_push"].side_effect = RuntimeError("Force push failed: network down")
        base_mocks["mock_pr_comment"].side_effect = OSError("gh unavailable")

        result = await run_review_fixes_workflow(
            task_id="TASK-123",
            project_id="proj-1",
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is False
        base_mocks["mock_pr_comment"].assert_awaited_once()
        base_mocks["mock_wt_remove"].assert_awaited_once()
