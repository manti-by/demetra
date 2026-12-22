from demetra.library.exceptions import (
    AgentFailureError,
    AgentNetworkError,
    BuildError,
    DemetraError,
    EnvironmentConfigError,
    LinearError,
    PrDescriptionError,
    ReviewError,
    WikiError,
)
from demetra.library.models import Context
from demetra.services.linear import post_comment, record_linear_comment, update_ticket_status
from demetra.services.runtime.template import get_template
from demetra.services.runtime.tui import print_message
from demetra.workflows.notifications import notify_message, resolve_state


async def notify_linear_failure(context: Context, body: str, comment_label: str) -> None:
    """Post a failure comment and move the task to ``Awaiting Input``.

    The target column is resolved by name, so a mis-pointed
    ``LINEAR_STATE_AWAITING_INPUT_ID`` cannot park the ticket in a different
    column. Chat-mode tasks append the failure to their thread instead of a
    Linear ticket; their session step is published by the cleanup path after the
    worktree is cleaned, so a rerun cannot claim the session before this
    worker finishes. Linear API failures and failed status updates surface a
    manual-recovery message instead of failing silently, since cleanup will not
    move the ticket.

    Args:
        context: The workflow context.
        body: The comment body to post to the ticket.
        comment_label: Short label for the comment, used in error messages.
    """
    if context.is_chat:
        if not await notify_message(context=context, body=body, kind="failure"):
            print_message(f"Failed to post {comment_label} message to the chat thread", style="error")
        return

    try:
        comment_id = await post_comment(task_id=context.task.id, body=body)
        comment_posted = bool(comment_id)
        if comment_posted:
            await record_linear_comment(task_id=context.task.id, body=body, kind="failure", external_id=comment_id)
        state_id = await resolve_state(context=context, state="awaiting_input")
        status_updated = state_id is not None and await update_ticket_status(task_id=context.task.id, state_id=state_id)
    except (LinearError, EnvironmentConfigError) as e:
        print_message(
            f"Failed to update Linear after failure: {e}. Move the ticket to Awaiting Input manually.",
            style="error",
        )
    else:
        if not comment_posted:
            print_message(f"Failed to post {comment_label} comment to Linear", style="error")
        if not status_updated:
            print_message(
                "Failed to move the ticket to Awaiting Input in Linear; move it manually.",
                style="error",
            )


async def process_pr_failure(context: Context, error: DemetraError) -> None:
    """Handle a workflow failure: notify Linear and set recovery state.

    Posts a Linear comment describing the failure and moves the ticket to
    ``Awaiting Input``. For a pull request creation failure the branch already
    lives on the remote, so the comment includes the branch and a manual
    compare URL; for a review summarization failure it reports the error.

    Args:
        context: The workflow context.
        error: The pull request creation or review summarization error.
    """
    if isinstance(error, ReviewError):
        print_message(f"Review summarization failed: {error}", style="error")
        body = await get_template("review_failed", error=error)
        comment_label = "review-failure"
    else:
        print_message(f"Pull request creation failed: {error}", style="error")
        body = await get_template(
            "pr_creation_failed",
            branch_name=context.branch_name,
            repository_owner=context.project.repository_owner,
            repository_name=context.project.repository_name,
            error=error,
        )
        comment_label = "PR-creation-failure"
    await notify_linear_failure(context=context, body=body, comment_label=comment_label)


async def process_pr_description_failure(context: Context, error: PrDescriptionError) -> None:
    """Handle a PR description generation failure: notify and set recovery state.

    The branch was already committed and pushed when the description failed, so
    the comment carries the compare link for opening the pull request manually.
    Chat-mode sessions get the Re-run action instead of a ticket instruction:
    a reply restarts planning, while a rerun resumes the approved plan.

    Args:
        context: The workflow context.
        error: The PR description generation error.
    """
    print_message(f"PR description generation failed: {error}", style="error")
    recovery = (
        "Use Re-run to resume this run and retry the description."
        if context.is_chat
        else "Create the pull request from the link above, or move the ticket back to `In Progress` to retry."
    )
    body = await get_template(
        "pr_description_failed",
        branch_name=context.branch_name,
        repository_owner=context.project.repository_owner,
        repository_name=context.project.repository_name,
        error=error,
        recovery=recovery,
    )
    await notify_linear_failure(context=context, body=body, comment_label="PR-description-failure")


async def process_build_failure(context: Context, error: BuildError) -> None:
    """Handle a build agent failure: notify Linear and set recovery state.

    Posts a Linear comment describing the build failure (e.g. an OpenCode
    gateway error such as a workspace spending limit) and moves the ticket to
    ``Awaiting Input``.

    Args:
        context: The workflow context.
        error: The build agent error.
    """
    print_message(f"Build agent failed: {error}", style="error")
    body = await get_template("build_failed", error=error)
    await notify_linear_failure(context=context, body=body, comment_label="build-failure")


async def process_agent_network_failure(context: Context, error: AgentNetworkError) -> None:
    """Handle an agent network failure: notify Linear and set recovery state.

    The retry budget inside ``run_opencode_agent`` was exhausted by transient
    network errors, so the run is stopped before the ticket is marked failed and
    the comment carries the agent name with its last captured stderr.

    Args:
        context: The workflow context.
        error: The agent network error.
    """
    print_message(f"Agent network failure: {error}", style="error")
    body = await get_template("agent_network_failed", agent_name=error.agent, error=error.stderr)
    await notify_linear_failure(context=context, body=body, comment_label="agent-network-failure")


async def process_agent_failure(context: Context, error: AgentFailureError) -> None:
    """Handle a classified agent failure: notify Linear and set recovery state.

    The error carries a redacted stderr, a typed code and a template chosen by
    the classifier, so the comment explains the actual cause instead of showing
    raw provider output. Every classified failure parks the ticket in Awaiting
    Input; a retryable one also tells the human when a re-run is safe.

    Args:
        context: The workflow context.
        error: The classified agent failure.
    """
    print_message(f"Agent failure ({error.code}): {error}", style="error")
    if error.retryable:
        retry_hint = "Retrying is safe once the condition clears."
        if error.retry_after_ms is not None:
            retry_hint = f"Wait at least {error.retry_after_ms} ms before retrying."
    else:
        retry_hint = "Retrying will not help until the underlying condition is fixed."
    recovery = (
        "Send another message in this chat to re-run."
        if context.is_chat
        else "Move the ticket back to `In Progress` to re-run."
    )
    body = await get_template(
        error.template,
        agent_name=error.agent,
        error=error.stderr,
        code=error.code,
        retry_hint=retry_hint,
        recovery=recovery,
    )
    await notify_linear_failure(context=context, body=body, comment_label="agent-failure")


async def process_wiki_failure(context: Context, error: WikiError) -> None:
    """Handle a wiki page generation failure: notify Linear and set recovery state.

    Posts a Linear comment describing the wiki failure and moves the ticket to
    ``Awaiting Input``. The build changes are already committed and pushed, so
    the branch and pull request exist without the wiki page and can be recovered
    manually.

    Args:
        context: The workflow context.
        error: The wiki page generation error.
    """
    print_message(f"Wiki page generation failed: {error}", style="error")
    body = await get_template("wiki_failed", error=error)
    await notify_linear_failure(context=context, body=body, comment_label="wiki-failure")
