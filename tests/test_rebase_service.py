from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from demetra.library.models import SessionEnvironment
from demetra.services.vcs.rebase import perform_git_rebase
from demetra.settings import GIT


WORKTREE_PATH = Path("/tmp/worktree/feature-branch")
ENV = SessionEnvironment(
    project_environment={"GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@test.com"},
    user_environment={},
)


class TestPerformGitRebase:
    @pytest.fixture
    def mock_run_command(self):
        with patch("demetra.services.vcs.rebase.run_command", new_callable=AsyncMock) as mock:
            mock.return_value = (0, "", "")
            yield mock

    @pytest.fixture
    def mock_git_force_push(self):
        with patch("demetra.services.vcs.rebase.git_force_push", new_callable=AsyncMock) as mock:
            mock.return_value = True
            yield mock

    @pytest.fixture
    def mock_pr_comment(self):
        with patch("demetra.services.vcs.rebase.pr_comment", new_callable=AsyncMock) as mock:
            mock.return_value = True
            yield mock

    @pytest.mark.asyncio
    async def test_rebase_success_and_pushed(self, mock_run_command, mock_git_force_push):
        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        mock_git_force_push.assert_awaited_once_with(
            target_path=WORKTREE_PATH,
            branch_name="feature/branch",
            environment=ENV,
            project_id=None,
        )

    @pytest.mark.asyncio
    async def test_rebase_success_nothing_to_push_without_pr_info(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_pr_comment,
    ):
        mock_git_force_push.return_value = False

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        mock_pr_comment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rebase_success_nothing_to_push_with_pr_info(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_pr_comment,
    ):
        mock_git_force_push.return_value = False

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
            pr_number=42,
            full_name="owner/repo",
        )

        assert result is True
        mock_pr_comment.assert_awaited_once_with(
            pr_number=42,
            full_name="owner/repo",
            body="Base branch `main` has no new changes to rebase onto \u2014 already up-to-date.",
            target_path=WORKTREE_PATH,
            environment=ENV,
            project_id=None,
        )

    @pytest.fixture
    def mock_unmerged(self):
        with patch("demetra.services.vcs.rebase.git_unmerged_files", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_markers(self):
        with patch("demetra.services.vcs.rebase.files_with_conflict_markers", return_value=[]) as mock:
            yield mock

    @pytest.fixture(autouse=True)
    def mock_restage(self):
        with patch("demetra.services.vcs.rebase.git_restage_files", new_callable=AsyncMock) as mock:
            mock.return_value = []
            yield mock

    @pytest.fixture
    def mock_get_prompt(self):
        with patch("demetra.services.vcs.rebase.get_prompt", new_callable=AsyncMock) as mock:
            mock.return_value = "resolve this"
            yield mock

    @pytest.fixture
    def mock_agent(self):
        with patch("demetra.services.vcs.rebase.opencode_rebase_agent", new_callable=AsyncMock) as mock:
            mock.return_value = (0, "", "")
            yield mock

    @pytest.mark.asyncio
    async def test_rebase_conflict_and_resolved(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [
            (1, "", "conflict in file.txt"),
            (0, "", ""),
        ]
        mock_unmerged.side_effect = [["file.txt"], []]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        assert mock_run_command.await_args_list[1].kwargs["command"] == [
            str(GIT["path"]),
            "-c",
            "core.editor=true",
            "rebase",
            "--continue",
        ]
        mock_get_prompt.assert_awaited_once_with(
            name="rebase_agent",
            conflicted_files="- file.txt",
            base_branch="main",
            rebase_error="conflict in file.txt",
        )
        mock_markers.assert_called_once_with(target_path=WORKTREE_PATH, files=["file.txt"])
        mock_git_force_push.assert_awaited_once_with(
            target_path=WORKTREE_PATH,
            branch_name="feature/branch",
            environment=ENV,
            project_id=None,
        )

    @pytest.mark.asyncio
    async def test_rebase_resolves_consecutive_conflicts(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [
            (1, "", "conflict in a.txt"),
            (1, "", "conflict in b.txt"),
            (0, "", ""),
        ]
        mock_unmerged.side_effect = [["a.txt"], [], ["b.txt", "c.txt"], []]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        assert mock_agent.await_count == 2
        assert mock_get_prompt.await_args_list[1].kwargs["conflicted_files"] == "- b.txt\n- c.txt"
        assert mock_get_prompt.await_args_list[1].kwargs["rebase_error"] == "conflict in b.txt"
        mock_git_force_push.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_rebase_retries_agent_while_files_stay_unmerged(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [
            (1, "", "conflict in file.txt"),
            (0, "", ""),
        ]
        mock_unmerged.side_effect = [["file.txt"], ["file.txt"], ["file.txt"], []]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        assert mock_agent.await_count == 2
        assert mock_run_command.await_count == 2

    @pytest.mark.asyncio
    async def test_rebase_conflict_not_resolved(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "conflict in file.txt")]
        mock_unmerged.side_effect = [["file.txt"]]
        mock_agent.return_value = (1, "", "agent failed")

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is False
        mock_git_force_push.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rebase_restages_resolved_files_before_the_marker_check(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_restage,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "conflict in file.txt"), (0, "", "")]
        mock_unmerged.side_effect = [["file.txt"], []]
        order: list[str] = []
        mock_restage.side_effect = lambda **kwargs: order.append("restage") or ["file.txt"]
        mock_markers.side_effect = lambda **kwargs: order.append("markers") or []

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        mock_restage.assert_awaited_once_with(
            target_path=WORKTREE_PATH, files=["file.txt"], environment=ENV, project_id=None
        )
        assert order == ["restage", "markers"]

    @pytest.mark.asyncio
    async def test_rebase_restages_files_resolved_in_an_earlier_attempt(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_restage,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "conflict"), (0, "", "")]
        mock_unmerged.side_effect = [["a.txt", "b.txt"], ["b.txt"], ["b.txt"], []]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        mock_restage.assert_awaited_once_with(
            target_path=WORKTREE_PATH, files=["a.txt", "b.txt"], environment=ENV, project_id=None
        )
        mock_markers.assert_called_once_with(target_path=WORKTREE_PATH, files=["a.txt", "b.txt"])

    @pytest.mark.asyncio
    async def test_rebase_scopes_restaging_to_the_current_stop(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_restage,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "conflict in a.txt"), (1, "", "conflict in b.txt"), (0, "", "")]
        mock_unmerged.side_effect = [["a.txt"], [], ["b.txt"], []]
        restaged_files: list[list[str]] = []
        mock_restage.side_effect = lambda **kwargs: restaged_files.append(list(kwargs["files"])) or []

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is True
        assert restaged_files == [["a.txt"], ["b.txt"]]

    @pytest.mark.asyncio
    async def test_rebase_stops_when_conflict_markers_remain(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "conflict in file.txt")]
        mock_unmerged.side_effect = [["file.txt"], []]
        mock_markers.return_value = ["file.txt"]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is False
        assert mock_run_command.await_count == 1
        mock_git_force_push.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rebase_continue_fails(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_markers,
        mock_get_prompt,
        mock_agent,
    ):
        mock_run_command.side_effect = [
            (1, "", "conflict in file.txt"),
            (1, "", "rebase --continue failed"),
        ]
        mock_unmerged.side_effect = [["file.txt"], [], []]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is False
        mock_git_force_push.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rebase_failure_without_conflicts(
        self,
        mock_run_command,
        mock_git_force_push,
        mock_unmerged,
        mock_agent,
    ):
        mock_run_command.side_effect = [(1, "", "fatal: invalid upstream")]
        mock_unmerged.side_effect = [[]]

        result = await perform_git_rebase(
            worktree_path=WORKTREE_PATH,
            head_branch="feature/branch",
            base_branch="main",
            environment=ENV,
        )

        assert result is False
        mock_agent.assert_not_awaited()
        mock_git_force_push.assert_not_awaited()
