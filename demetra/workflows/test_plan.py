import time

from demetra.library.exceptions import AgentFailureError, LinearError, PlanError
from demetra.library.models import Context
from demetra.services.agents.opencode import (
    TEST_PLAN_HEADER_STRING,
    agent_failure_error,
    capture_agent_session,
    opencode_test_plan_agent,
)
from demetra.services.persistence.database import (
    mark_session_test_plan_posted,
    update_session_step,
    update_session_test_plan,
)
from demetra.services.runtime.plan_file import plan_file_path, read_plan_file, remove_plan_file
from demetra.services.runtime.tui import print_message
from demetra.settings import MAX_ATTEMPTS
from demetra.workflows.notifications import notify_message


async def _run_test_plan_agent(context: Context, task: str) -> str | None:
    """Run the test-plan agent until it returns a plan or the budget runs out.

    Args:
        context: The workflow context.
        task: The task text handed to the agent, typically the ticket plus any
            resolved answers.

    Returns:
        str | None: The persisted test plan, or None when no plan could be
            produced after ``MAX_ATTEMPTS["test_plan"]`` attempts.

    Raises:
        AgentFailureError: When the test-plan agent's output matches a known
            failure signature.
        PlanError: When the test-plan agent exits with an unclassified error.
    """
    attempts = MAX_ATTEMPTS["test_plan"]
    test_plan_file = plan_file_path(project=context.project, task=context.task, kind="test_plan", run_id=context.run_id)
    task_title = f"{context.task.full_title} - test plan"
    while attempts > 0:
        print_message("Running TEST PLAN agent", style="heading")
        await update_session_step(task_id=context.task.id, step="test_plan")
        remove_plan_file(path=test_plan_file)

        invoked_at = int(time.time() * 1000)
        try:
            exit_code, stdout, stderr = await opencode_test_plan_agent(
                target_path=context.worktree_path,
                task=task,
                task_title=task_title,
                project_id=context.project.id,
                environment=context.environment,
                plan_file=test_plan_file,
            )
        except OSError as e:
            print_message(f"Test-plan agent could not run: {e}; continuing without a test plan.", style="warning")
            return None
        if exit_code != 0:
            raise agent_failure_error(
                agent="test-plan-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=PlanError,
            )

        await capture_agent_session(
            task_id=context.task.id,
            step="test_plan",
            target_path=context.worktree_path,
            task_title=task_title,
            is_primary=False,
            environment=context.environment,
            invoked_at=invoked_at,
        )

        try:
            test_plan = await read_plan_file(path=test_plan_file, header=TEST_PLAN_HEADER_STRING)
        except PlanError as e:
            print_message(f"Test plan file unavailable: {e}, retrying.", style="warning")
            attempts -= 1
            continue

        print_message(f"Test plan:\n{test_plan}")
        if not await update_session_test_plan(task_id=context.task.id, test_plan=test_plan):
            print_message("Failed to persist test plan: no session matched task_id, continuing.", style="warning")
        if context.session is not None:
            context.session.test_plan = test_plan
        return test_plan

    return None


async def _post_test_plan(context: Context, test_plan: str) -> None:
    """Post the test plan to the ticket once, skipping an already-posted plan.

    Args:
        context: The workflow context.
        test_plan: The test plan markdown to post.
    """
    if context.session is not None and context.session.test_plan_posted:
        print_message("Test plan already posted, skipping.", style="info")
        return

    try:
        posted = await notify_message(context=context, body=test_plan, kind="comment")
    except LinearError as e:
        print_message(f"Failed to post the test plan to the ticket: {e}, continuing.", style="warning")
        return

    if posted:
        await mark_session_test_plan_posted(task_id=context.task.id)
        if context.session is not None:
            context.session.test_plan_posted = True
        print_message("Test plan posted to the ticket.", style="result")
    else:
        print_message("Failed to post the test plan to the ticket, continuing.", style="warning")


async def run_test_plan_step(context: Context, task: str | None = None) -> str | None:
    """Run the test-plan agent, persist its plan and post it once to the ticket.

    The test-plan agent runs from a fresh session, derives test-case
    specifications from the ticket's acceptance criteria, and writes them to a
    test-plan artifact file. Any plan from an earlier run is cleared first, so a
    failed regeneration cannot leave the build reading specifications that
    belong to a previous build plan. The plan is persisted on the session and
    posted as a ticket comment once. Clearing the old plan also resets the
    posted flag, so a regenerated plan is posted instead of being skipped. The test plan is optional: a failing
    test-plan agent is logged and the build falls back to the solo agent.

    Args:
        context: The workflow context.
        task: Optional task text for the agent; defaults to the ticket text.

    Returns:
        str | None: The persisted test plan, or None when the agent failed or
            produced nothing after all attempts.
    """
    if context.session is not None:
        context.session.test_plan = None
        context.session.test_plan_posted = False
    await update_session_test_plan(task_id=context.task.id, test_plan=None)

    try:
        test_plan = await _run_test_plan_agent(context=context, task=task or context.task.text)
    except (AgentFailureError, PlanError) as e:
        print_message(f"Test-plan agent failed: {e}; continuing without a test plan.", style="warning")
        return None
    if test_plan is None:
        print_message("Test-plan agent produced no plan after all attempts.", style="error")
        return None

    await _post_test_plan(context=context, test_plan=test_plan)
    return test_plan
