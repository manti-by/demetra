import time

from demetra.library.exceptions import PlanError
from demetra.library.models import Context
from demetra.services.agents.opencode import agent_failure_error, capture_agent_session, opencode_resolve_agent
from demetra.services.llm.prompt import get_prompt
from demetra.services.runtime.tui import print_message


async def run_resolve_step(context: Context, original_task: str, questions: list[str]) -> str:
    """Run the resolve agent to answer a task's open questions.

    Builds a numbered question prompt and returns the raw resolve agent
    output.

    Args:
        context: The workflow context.
        original_task: The original task description.
        questions: The open questions to resolve.

    Returns:
        str: The resolve agent output.

    Raises:
        AgentFailureError: When the resolve agent's output matches a known
            failure signature.
        PlanError: When the resolve agent exits with an unclassified error.
    """
    print_message("Running RESOLVE agent", style="heading")

    numbered_questions = "\n".join(f"{index}. {question}" for index, question in enumerate(questions, start=1))
    task = await get_prompt(
        name="resolve_questions",
        original_task=original_task,
        numbered_questions=numbered_questions,
    )

    task_title = f"{context.task.full_title} - resolve"
    invoked_at = int(time.time() * 1000)
    exit_code, resolve_output, stderr = await opencode_resolve_agent(
        target_path=context.worktree_path,
        task=task,
        task_title=task_title,
        project_id=context.project.id,
        environment=context.environment,
    )
    if exit_code != 0:
        raise agent_failure_error(
            agent="resolve-agent",
            exit_code=exit_code,
            stdout=resolve_output,
            stderr=stderr,
            fallback=PlanError,
        )

    await capture_agent_session(
        task_id=context.task.id,
        step="resolve",
        target_path=context.worktree_path,
        task_title=task_title,
        environment=context.environment,
        invoked_at=invoked_at,
    )

    print_message(f"Resolve agent output:\n{resolve_output}", style="info")
    return resolve_output
