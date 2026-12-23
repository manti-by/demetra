import re

from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import PullRequestError, WikiError
from demetra.library.models import Context
from demetra.services.linear import linear_cleanup
from demetra.services.llm.openrouter import generate_pr_description
from demetra.services.persistence.database import (
    invalidate_agent_sessions,
    record_session_step,
    set_session_step,
    update_session_pr_link,
    update_session_step,
)
from demetra.services.runtime.plan_file import plan_file_path, remove_plan_file
from demetra.services.runtime.tui import print_message
from demetra.services.vcs.git import git_add_all, git_cleanup, git_commit, git_push
from demetra.services.vcs.github import create_pull_request, extract_pr_link, unwrap_pr_body
from demetra.services.wiki import write_session_wiki_page
from demetra.settings import FEATURES


PR_BODY_REQUIRED_SECTIONS = ("Summary", "Changes", "Testing")


def _missing_pr_sections(body: str) -> list[str]:
    """Return the required PR description sections the body has no heading for.

    Any heading level is accepted, so ``### Testing`` satisfies ``Testing``.

    Args:
        body: The unwrapped PR description.

    Returns:
        list[str]: The missing section names, in their required order.
    """
    return [
        section
        for section in PR_BODY_REQUIRED_SECTIONS
        if not re.search(pattern=rf"^#{{1,6}}\s+{section}\b", string=body, flags=re.IGNORECASE | re.MULTILINE)
    ]


async def commit_and_push(context: Context) -> bool:
    """Commit, push and open a pull request for the current branch.

    Stages the build changes, generates the session wiki page into the
    worktree (so it is part of the same commit), stages the wiki files, commits
    with the task title, pushes the branch, generates a PR description, creates
    the PR and records the PR link and final session step. The description is
    generated after the push, so a failed generation leaves the pushed branch
    (and the worktree) intact for a retry. A markdown code fence
    wrapped around the generated description is unwrapped, so chat and Linear
    sessions both open the PR with a plain body. A description missing one of
    the ``PR_BODY_REQUIRED_SECTIONS`` headings is only reported: the branch is
    already pushed, so the PR is still created with the body as generated.

    Args:
        context: The workflow context.

    Returns:
        bool: True when the PR was created, False when there were no files to
            commit.

    Raises:
        PrDescriptionError: When the PR description cannot be generated; the
            branch is already pushed.
        PullRequestError: When the PR creation fails.
    """
    print_message("Committing changes", style="heading")

    has_files = await git_add_all(
        target_path=context.worktree_path, environment=context.environment, project_id=context.project.id
    )
    if not has_files:
        print_message("No files to commit, looping back to build agent", style="warning")
        return False

    print_message("Generating wiki page", style="heading")
    await set_session_step(task_id=context.task.id, step="wiki")
    wiki_error: WikiError | None = None
    try:
        await write_session_wiki_page(context=context, wiki_root=context.worktree_path / "wiki")
    except WikiError as e:
        wiki_error = e
    except Exception as e:  # noqa: BLE001
        wiki_error = WikiError(f"Failed to write wiki page: {e}")
        wiki_error.__cause__ = e
    if wiki_error is None:
        if not await git_add_all(
            target_path=context.worktree_path, environment=context.environment, project_id=context.project.id
        ):
            print_message("No files to commit after wiki page generation, looping back to build agent", style="warning")
            return False
    else:
        print_message(
            f"Wiki page generation failed: {wiki_error}, committing build changes without wiki page",
            style="warning",
        )

    await set_session_step(task_id=context.task.id, step="push")
    await git_commit(
        target_path=context.worktree_path,
        message=context.task.full_title,
        environment=context.environment,
        project_id=context.project.id,
    )

    print_message("Pushing changes", style="heading")
    await git_push(
        target_path=context.worktree_path,
        branch_name=context.branch_name,
        environment=context.environment,
        project_id=context.project.id,
    )

    print_message("Generating PR description", style="heading")
    task_details = f"{context.task.full_title}\n\n{context.task.description}"
    pr_body = unwrap_pr_body(
        body=await generate_pr_description(
            task_details=task_details,
            build_plan=context.build_plan,
            task_id=context.task.id,
            environment=context.environment,
        )
    )
    if missing := _missing_pr_sections(body=pr_body):
        print_message(
            f"The PR description is missing the {', '.join(missing)} section(s), creating the PR with it as is",
            style="warning",
        )

    print_message("Creating GitHub PR", style="heading")

    exit_code, stdout, stderr = await create_pull_request(
        target_path=context.worktree_path,
        branch_name=context.branch_name,
        title=context.task.full_title,
        body=pr_body,
        environment=context.environment,
        project_id=context.project.id,
    )
    if exit_code != 0:
        raise PullRequestError(f"Failed to create PR: {stderr or stdout}")

    print_message(stdout.strip(), style="result")

    if pr_link := extract_pr_link(stdout):
        try:
            await update_session_pr_link(task_id=context.task.id, pr_link=pr_link)
        except SQLAlchemyError:
            print_message("Failed to persist PR link, continuing.", style="warning")

    if context.is_chat:
        await record_session_step(task_id=context.task.id, step="completed")
    else:
        await set_session_step(task_id=context.task.id, step="completed")

    if wiki_error is not None:
        print_message(
            f"Wiki page generation failed ({wiki_error}); commit and PR succeeded without wiki page",
            style="warning",
        )

    return True


async def cleanup_workflow(
    context: Context,
    is_success: bool,
    should_update_linear_status: bool,
    failure_step: str = "failed",
    failure_message: str | None = None,
) -> None:
    """Finalize a workflow run: record the terminal step, clean up git and update Linear.

    On failure the session step is advanced and a ``kind='step'`` history row is
    recorded under ``failure_step``, carrying ``failure_message`` as the reason
    context shown in session history. The worktree and branch are kept by
    default so a rerun continues the same code; with ``WORKTREE_CLEANUP``
    enabled the worktree is removed instead. When requested, the Linear ticket
    is moved according to the outcome. Removing the worktree invalidates any
    primary agent session marker (history still resolves by ``task_id``, so
    nothing is hidden); a preserved worktree keeps its marker, because the
    session is still resolvable.

    Chat-mode terminal steps are published only after the worktree cleanup, so a
    resume request can never start a new run while the previous one is still
    removing its worktree. A cleanup failure publishes the failure step (in a
    ``finally`` block) instead of leaving the session at an active step or
    reporting success; a worktree that could not be removed keeps the run from
    being published as ``completed``.

    Args:
        context: The workflow context.
        is_success: Whether the workflow completed successfully.
        should_update_linear_status: Whether to move the Linear ticket.
        failure_step: Step name to record on failure.
        failure_message: Failure reason to record with the failure step row.
    """
    if not is_success and not context.is_chat:
        await set_session_step(task_id=context.task.id, step=failure_step, message=failure_message)

    remove_worktree = FEATURES["is_worktree_cleanup_enabled"]
    worktree_cleaned = False
    cleanup_succeeded = False
    try:
        worktree_cleaned = await git_cleanup(context=context, is_success=is_success, remove_worktree=remove_worktree)
        if remove_worktree:
            remove_plan_file(
                path=plan_file_path(project=context.project, task=context.task, kind="plan", run_id=context.run_id)
            )
            remove_plan_file(
                path=plan_file_path(project=context.project, task=context.task, kind="research", run_id=context.run_id)
            )
            remove_plan_file(
                path=plan_file_path(project=context.project, task=context.task, kind="test_plan", run_id=context.run_id)
            )
        if not context.is_research and remove_worktree:
            await invalidate_agent_sessions(task_id=context.task.id)
        if should_update_linear_status and not context.is_chat:
            await linear_cleanup(context=context, is_success=is_success)
        cleanup_succeeded = worktree_cleaned
    finally:
        if context.is_chat:
            if is_success and cleanup_succeeded:
                if not context.is_research:
                    await update_session_step(task_id=context.task.id, step="completed")
            else:
                await set_session_step(task_id=context.task.id, step=failure_step, message=failure_message)
