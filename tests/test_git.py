from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from demetra.services.vcs.git import PUSH_MAX_ATTEMPTS, git_force_push, git_push


WORKTREE_PATH = Path("/tmp/worktree/feature-branch")


class TestGitPushRetries:
    @pytest.mark.asyncio
    async def test_force_push_retries_transient_errors_with_exponential_backoff(self):
        responses = [
            (128, "", "ssh: Could not resolve hostname github.com: Temporary failure in name resolution"),
            (128, "", "Connection reset by peer"),
            (0, "", "Everything up-to-date"),
        ]
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock) as mock_run,
            patch("demetra.services.vcs.git.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            patch("demetra.services.vcs.git.print_message"),
        ):
            mock_run.side_effect = responses

            result = await git_force_push(target_path=WORKTREE_PATH, branch_name="feature/branch")

        assert result is False
        assert mock_run.await_count == PUSH_MAX_ATTEMPTS
        assert [call.args[0] for call in mock_sleep.await_args_list] == [1.0, 2.0]

    @pytest.mark.asyncio
    async def test_force_push_raises_after_retry_budget_is_exhausted(self):
        error = "ssh: Could not resolve hostname github.com: Temporary failure in name resolution"
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock) as mock_run,
            patch("demetra.services.vcs.git.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            patch("demetra.services.vcs.git.print_message"),
        ):
            mock_run.return_value = (128, "", error)

            with pytest.raises(RuntimeError, match="Force push failed"):
                await git_force_push(target_path=WORKTREE_PATH, branch_name="feature/branch")

        assert mock_run.await_count == PUSH_MAX_ATTEMPTS
        assert mock_sleep.await_count == PUSH_MAX_ATTEMPTS - 1

    @pytest.mark.asyncio
    async def test_force_push_does_not_retry_rejected_push(self):
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock) as mock_run,
            patch("demetra.services.vcs.git.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            patch("demetra.services.vcs.git.print_message"),
        ):
            mock_run.return_value = (1, "", "! [rejected] feature/branch -> feature/branch (stale info)")

            with pytest.raises(RuntimeError, match="Force push failed"):
                await git_force_push(target_path=WORKTREE_PATH, branch_name="feature/branch")

        mock_run.assert_awaited_once()
        mock_sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_git_push_retries_transient_error_and_succeeds(self):
        responses = [
            (128, "", "ssh: connect to host github.com port 22: Connection timed out"),
            (0, "", "branch pushed"),
        ]
        with (
            patch("demetra.services.vcs.git.run_command", new_callable=AsyncMock) as mock_run,
            patch("demetra.services.vcs.git.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            patch("demetra.services.vcs.git.print_message"),
        ):
            mock_run.side_effect = responses

            await git_push(target_path=WORKTREE_PATH, branch_name="feature/branch")

        assert mock_run.await_count == 2
        mock_sleep.assert_awaited_once_with(1.0)
