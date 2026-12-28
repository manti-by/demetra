import re
import time
from pathlib import Path

from demetra.library.exceptions import BuildError
from demetra.library.models import SessionEnvironment
from demetra.services.agents.opencode import agent_failure_error, capture_agent_session, opencode_validate_agent
from demetra.services.persistence.database import update_session_active_steps
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import NO_ISSUE_TOKENS_CASE


MISSING_ITEM_RE = re.compile(
    r"^(?:\d+[.)]|[-*])?\s*`?(Plan step \d+:.*?\bnot\s+(?:yet\s+)?implemented\b.*?)`?$", re.IGNORECASE
)


async def run_validate_agent(
    target_path: Path,
    build_plan: str,
    *,
    task_title: str | None = None,
    task_id: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> str | None:
    """Run the validate agent and return missing plan items, or None on full coverage.

    Invokes the read-only validate agent against the staged diff and the build
    plan, dropping no-issue lines and blank output. An empty result means every
    plan step has a corresponding change in the diff. Each run's session is
    attributed to the ``validate`` step. When a task id is supplied, the run is
    advertised as the single active agent step for its stage so the session
    diagram shows the validate agent while it works; the set is cleared when the
    run ends, including when it fails.

    Args:
        target_path: Directory to run the validate agent in.
        build_plan: The finalized build plan to check coverage against.
        task_title: Optional unique session title used to attribute the run.
        task_id: Optional task id used to record the invocation.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        str | None: The numbered missing plan items, or None when the plan is
            fully covered.

    Raises:
        AgentFailureError: When the validate agent's output matches a known
            failure signature.
        BuildError: When the validate agent exits with an unclassified error.
    """
    print_message(message="Running VALIDATE agent", style="heading")

    invoked_at = int(time.time() * 1000)
    if task_id is not None:
        await update_session_active_steps(task_id=task_id, active_steps=["validate"])
    try:
        exit_code, stdout, stderr = await opencode_validate_agent(
            target_path=target_path,
            build_plan=build_plan,
            task_title=task_title,
            project_id=project_id,
            environment=environment,
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="validate-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )

        await capture_agent_session(
            task_id=task_id,
            step="validate",
            target_path=target_path,
            task_title=task_title,
            environment=environment,
            invoked_at=invoked_at,
        )
    finally:
        if task_id is not None:
            await update_session_active_steps(task_id=task_id, active_steps=[])

    parts: list[str] = []
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.casefold() in NO_ISSUE_TOKENS_CASE:
            continue
        if match := MISSING_ITEM_RE.match(stripped):
            parts.append(match.group(1))
    if not parts:
        print_message(message="All plan steps are covered, continuing the workflow.", style="result")
        return None

    missing_items = "\n".join(parts)
    print_message(message="Validate agent returned missing plan items", style="result")
    print_message(message=missing_items, style="result")
    return missing_items
