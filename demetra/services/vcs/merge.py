import logging
import time
from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.agents.opencode import capture_agent_session, opencode_merge_agent
from demetra.services.llm.prompt import get_prompt
from demetra.services.runtime.subprocess import run_command
from demetra.services.vcs.git import (
    files_with_conflict_markers,
    git_force_push,
    git_restage_files,
    git_unmerged_files,
)
from demetra.services.vcs.github import pr_comment
from demetra.settings import GIT, MAX_ATTEMPTS


logger = logging.getLogger(__name__)


async def perform_git_merge(
    worktree_path: Path,
    head_branch: str,
    base_branch: str,
    environment: SessionEnvironment | None = None,
    pr_number: int | None = None,
    full_name: str | None = None,
    project_id: str | None = None,
    task_id: str | None = None,
) -> bool:
    """
    Handles the Git merge process, including conflict resolution with opencode-merge-agent.
    """
    merge_cmd = [str(GIT["path"]), "merge", "-X", "theirs", f"origin/{base_branch}", "--no-edit"]
    exit_code, _, stderr = await run_command(
        command=merge_cmd, target_path=worktree_path, environment=environment, project_id=project_id
    )

    if exit_code == 0:
        pushed = await git_force_push(
            target_path=worktree_path, branch_name=head_branch, environment=environment, project_id=project_id
        )
        if not pushed:
            logger.info(f"Nothing to push for branch {head_branch} — already up-to-date")
            if pr_number is not None and full_name is not None:
                comment_body = f"Base branch `{base_branch}` has no new changes to merge into `{head_branch}` — already up-to-date."
                await pr_comment(
                    pr_number=pr_number,
                    full_name=full_name,
                    body=comment_body,
                    target_path=worktree_path,
                    environment=environment,
                    project_id=project_id,
                )
        else:
            logger.info(f"Successfully merged base into head for branch {head_branch}")
        return True

    logger.warning(f"Merge with -X theirs failed, attempting conflict resolution: {stderr.strip()[:500]}")

    resolved_files: list[str] = []
    for attempt in range(MAX_ATTEMPTS["merge"]):
        conflicted = await git_unmerged_files(target_path=worktree_path, environment=environment, project_id=project_id)
        if not conflicted:
            break
        resolved_files.extend(path for path in conflicted if path not in resolved_files)

        logger.info(f"Conflict resolution attempt {attempt + 1}/{MAX_ATTEMPTS['merge']}")

        task = await get_prompt(
            name="merge_agent",
            conflicted_files="\n".join(f"- {path}" for path in conflicted),
            base_branch=base_branch,
            merge_error=stderr.strip()[:2000],
        )

        invoked_at = int(time.time() * 1000)
        agent_exit, agent_out, agent_err = await opencode_merge_agent(
            target_path=worktree_path,
            task=task,
            task_title=f"{full_name or 'merge'} #{pr_number} - merge",
            environment=environment,
            project_id=project_id,
        )

        await capture_agent_session(
            task_id=task_id,
            step="merge",
            target_path=worktree_path,
            task_title=f"{full_name or 'merge'} #{pr_number} - merge",
            environment=environment,
            invoked_at=invoked_at,
        )

        if agent_exit != 0:
            logger.error(f"Conflict resolution via merge-agent failed: {(agent_err or agent_out).strip()[:500]}")
            return False

    if not resolved_files:
        logger.error(f"Merge failed without conflicts to resolve: {stderr.strip()[:500]}")
        return False

    remaining = await git_unmerged_files(target_path=worktree_path, environment=environment, project_id=project_id)
    if remaining:
        logger.error(
            f"Conflicts remain after {MAX_ATTEMPTS['merge']} resolution attempts: {', '.join(remaining)[:500]}"
        )
        return False
    if restaged := await git_restage_files(
        target_path=worktree_path, files=resolved_files, environment=environment, project_id=project_id
    ):
        logger.warning(f"Restaged resolved files edited after staging: {', '.join(restaged)[:500]}")
    if marked := files_with_conflict_markers(target_path=worktree_path, files=resolved_files):
        logger.error(f"Conflict markers remain after merge-agent resolution: {', '.join(marked)[:500]}")
        return False

    commit_cmd = [str(GIT["path"]), "commit", "--no-edit"]
    commit_exit, _, commit_err = await run_command(
        command=commit_cmd, target_path=worktree_path, environment=environment, project_id=project_id
    )
    if commit_exit != 0:
        logger.error(f"Failed to commit the resolved merge: {commit_err.strip()[:500]}")
        return False

    pushed = await git_force_push(
        target_path=worktree_path, branch_name=head_branch, environment=environment, project_id=project_id
    )
    if not pushed:
        logger.info(f"Nothing to push for branch {head_branch} after conflict resolution — already up-to-date")
    else:
        logger.info(f"Successfully merged and resolved conflicts for branch {head_branch}")
    return True
