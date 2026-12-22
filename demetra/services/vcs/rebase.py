import logging
import time
from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.agents.opencode import capture_agent_session, opencode_rebase_agent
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

REBASE_CONTINUE_COMMAND = [str(GIT["path"]), "-c", "core.editor=true", "rebase", "--continue"]


async def perform_git_rebase(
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
    Handles the Git rebase process, including conflict resolution with opencode-rebase-agent.
    """
    # During rebase, ours/theirs are swapped relative to merge: the branch being rebased
    # onto (origin/{base_branch}) is "ours". -X ours keeps the base version on conflict.
    rebase_cmd = [str(GIT["path"]), "rebase", "-X", "ours", f"origin/{base_branch}"]
    exit_code, _, stderr = await run_command(
        command=rebase_cmd, target_path=worktree_path, environment=environment, project_id=project_id
    )

    if exit_code == 0:
        pushed = await git_force_push(
            target_path=worktree_path, branch_name=head_branch, environment=environment, project_id=project_id
        )
        if not pushed:
            logger.info(f"Nothing to push for branch {head_branch} \u2014 already up-to-date")
            if pr_number is not None and full_name is not None:
                comment_body = (
                    f"Base branch `{base_branch}` has no new changes to rebase onto \u2014 already up-to-date."
                )
                await pr_comment(
                    pr_number=pr_number,
                    full_name=full_name,
                    body=comment_body,
                    target_path=worktree_path,
                    environment=environment,
                    project_id=project_id,
                )
        else:
            logger.info(f"Successfully rebased branch {head_branch} onto {base_branch}")
        return True

    logger.warning(f"Rebase with -X ours failed, attempting conflict resolution: {stderr.strip()[:500]}")

    rebase_error = stderr
    completed = False
    # Every path seen at the current stop stays in scope: an agent can stage a
    # file and edit it again while another stays unmerged, and the next attempt
    # only lists the remaining one.
    resolved_files: list[str] = []
    for attempt in range(MAX_ATTEMPTS["rebase"]):
        conflicted = await git_unmerged_files(target_path=worktree_path, environment=environment, project_id=project_id)
        if not conflicted:
            break
        resolved_files.extend(path for path in conflicted if path not in resolved_files)

        logger.info(f"Conflict resolution attempt {attempt + 1}/{MAX_ATTEMPTS['rebase']}")

        task = await get_prompt(
            name="rebase_agent",
            conflicted_files="\n".join(f"- {path}" for path in conflicted),
            base_branch=base_branch,
            rebase_error=rebase_error.strip()[:2000],
        )

        invoked_at = int(time.time() * 1000)
        agent_exit, agent_out, agent_err = await opencode_rebase_agent(
            target_path=worktree_path,
            task=task,
            task_title=f"{full_name or 'rebase'} #{pr_number} - rebase",
            environment=environment,
            project_id=project_id,
        )

        await capture_agent_session(
            task_id=task_id,
            step="rebase",
            target_path=worktree_path,
            task_title=f"{full_name or 'rebase'} #{pr_number} - rebase",
            environment=environment,
            invoked_at=invoked_at,
        )

        if agent_exit != 0:
            logger.error(f"Conflict resolution via rebase-agent failed: {(agent_err or agent_out).strip()[:500]}")
            return False

        if await git_unmerged_files(target_path=worktree_path, environment=environment, project_id=project_id):
            continue
        if restaged := await git_restage_files(
            target_path=worktree_path, files=resolved_files, environment=environment, project_id=project_id
        ):
            logger.warning(f"Restaged resolved files edited after staging: {', '.join(restaged)[:500]}")
        if marked := files_with_conflict_markers(target_path=worktree_path, files=resolved_files):
            logger.error(f"Conflict markers remain after rebase-agent resolution: {', '.join(marked)[:500]}")
            return False

        continue_exit, _, continue_err = await run_command(
            command=REBASE_CONTINUE_COMMAND, target_path=worktree_path, environment=environment, project_id=project_id
        )
        if continue_exit == 0:
            completed = True
            break
        rebase_error = continue_err
        # A failed continuation starts a new stop: the paths of the previous one
        # are committed, and a replayed change may legitimately reintroduce a
        # marker-looking line in them. Retries of the same stop keep the list.
        resolved_files.clear()

    if not completed:
        logger.error(
            f"Rebase did not complete after {MAX_ATTEMPTS['rebase']} resolution attempts: {rebase_error.strip()[:500]}"
        )
        return False

    await git_force_push(
        target_path=worktree_path, branch_name=head_branch, environment=environment, project_id=project_id
    )
    logger.info(f"Successfully rebased and resolved conflicts for branch {head_branch}")
    return True
