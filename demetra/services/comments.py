import logging
from collections.abc import Sequence
from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.persistence.database import reset_listener_attempts
from demetra.services.persistence.queue import clear_pending_comments
from demetra.services.vcs.github import resolve_review_threads


logger = logging.getLogger(__name__)


def format_comments_for_summary(comments: Sequence[object]) -> str:
    """Format saved CodeRabbit comments as raw review text for summarization.

    Args:
        comments: The CodeRabbit comment records saved by the listener.

    Returns:
        str: Comment bodies with their file locations and diff hunks.
    """
    lines: list[str] = []
    for index, comment in enumerate(comments, 1):
        if not isinstance(comment, dict):
            continue
        path = comment.get("path", "")
        line = comment.get("line")
        header = f"Comment {index}"
        if path:
            header += f" — {path}"
            if line:
                header += f":{line}"
        lines.append(header)
        if body := (comment.get("body") or "").strip():
            lines.append(f"  {body}")
        if diff_hunk := (comment.get("diff_hunk") or "").strip():
            lines.append(f"  diffHunk: {diff_hunk[:500]}")
    return "\n".join(lines).strip()


async def release_batch(task_id: str, comments: dict | None) -> None:
    """Release the pending batch and the listener retry budget for a task.

    Args:
        task_id: The task identifier.
        comments: The batch this run loaded, or None when none was loaded.
    """
    if comments:
        clear_pending_comments(task_id=task_id, comments=comments)
    try:
        await reset_listener_attempts(task_id=task_id)
    except (OSError, RuntimeError) as e:
        logger.warning(f"Failed to reset listener attempts for {task_id}: {e}")


async def resolve_pending_comments(
    comments: dict,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> list[str]:
    """Resolve the saved CodeRabbit threads after their fixes were pushed.

    Acts on the batch handed over by the workflow instead of reloading the key
    by task id, so an older run cannot resolve or clear a newer batch. The
    caller decides whether to retry or release the batch on failure; it is
    removed on success after GitHub confirmed every thread.

    Args:
        comments: The batch payload loaded by the workflow.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the CLI.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        list[str]: Thread ids still unresolved, empty when every saved thread
            was resolved or there was nothing to resolve.
    """
    task_id = comments.get("task_id", "")
    thread_ids = list(
        dict.fromkeys(
            comment.get("thread_id")
            for comment in comments.get("comments", [])
            if isinstance(comment, dict) and isinstance(comment.get("thread_id"), str) and comment["thread_id"]
        )
    )
    if not thread_ids:
        clear_pending_comments(task_id=task_id, comments=comments)
        return []

    try:
        resolved = await resolve_review_threads(
            thread_ids=thread_ids,
            target_path=target_path,
            environment=environment,
            project_id=project_id,
        )
    except (OSError, RuntimeError) as e:
        logger.error(f"Failed to resolve saved comments for {task_id}: {e}")
        return thread_ids

    if resolved != len(thread_ids):
        logger.warning(f"Resolved {resolved} of {len(thread_ids)} saved threads for {task_id}")
        return thread_ids

    clear_pending_comments(task_id=task_id, comments=comments)
    return []
