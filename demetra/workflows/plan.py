import time

from demetra.library.exceptions import (
    AutoCancelledError,
    AwaitingInputError,
    EnvironmentConfigError,
    InfiniteLoopError,
    LinearError,
    PlanError,
    UserCancelledError,
)
from demetra.library.models import Context
from demetra.services.agents.opencode import (
    PLAN_HEADER_STRING,
    agent_failure_error,
    capture_agent_session,
    opencode_plan_agent,
)
from demetra.services.chat.tasks import (
    QUESTION_HEADER,
    compile_all_question_answers,
    compile_question_answers,
)
from demetra.services.llm.openrouter import extract_questions
from demetra.services.persistence.database import (
    clear_session_build_plan,
    list_chat_messages,
    mark_messages_added_to_context,
    save_session,
    update_session_step,
)
from demetra.services.runtime.flow import user_input
from demetra.services.runtime.plan_file import plan_file_path, read_plan_file, remove_plan_file
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import NO_ISSUE_TOKENS
from demetra.settings import MAX_ATTEMPTS
from demetra.workflows.notifications import notify_message, notify_status
from demetra.workflows.resolve import run_resolve_step
from demetra.workflows.test_plan import run_test_plan_step


AWAITING_INPUT_RECOVERY_BODY = (
    "## Awaiting Input\n"
    "The ticket could not be moved to the Awaiting Input column automatically. "
    "Move it manually so the questions are not picked up again."
)


async def _park_linear_task(context: Context) -> None:
    """Move a Linear ticket to Awaiting Input, or report how to recover.

    Args:
        context: The workflow context.

    Raises:
        AwaitingInputError: When the ticket could not be moved, after a
            best-effort recovery comment on the ticket.
    """
    try:
        moved = await notify_status(context=context, state="awaiting_input")
    except EnvironmentConfigError as e:
        raise AwaitingInputError("Linear state 'awaiting_input' is not configured") from e
    except LinearError as e:
        raise AwaitingInputError(f"Failed to move the ticket to Awaiting Input: {e}") from e
    if moved:
        return

    print_message("Failed to move the ticket to Awaiting Input in Linear; move it manually.", style="error")
    try:
        await notify_message(context=context, body=AWAITING_INPUT_RECOVERY_BODY, kind="failure")
    except LinearError as e:
        print_message(f"Failed to comment on the ticket: {e}", style="error")
    raise AwaitingInputError("Failed to move the ticket to Awaiting Input in Linear")


async def move_to_awaiting_input(context: Context, reason: str | None = None) -> None:
    """Move the task to Awaiting Input and stop the workflow.

    Updates the Linear ticket status (Linear tasks only) and then raises
    AutoCancelledError (carrying ``reason`` for the session history) so the
    caller's cleanup rolls back the worktree and branch without moving the
    status again. A park that did not happen raises AwaitingInputError instead:
    the ticket stays in its column for manual recovery, and the persisted build
    plan is cleared first, so a later run replans rather than building from the
    answers to questions that were never answered. The recovery comment on the
    ticket is best effort and cannot change that outcome. The session step is
    not published here: chat-mode cleanup publishes the terminal step after the
    worktree is cleaned, so a rerun or resume request cannot claim the session
    while this worker still owns the worktree.

    Args:
        context: The workflow context.
        reason: Optional explanation recorded with the awaiting-input step.

    Raises:
        AwaitingInputError: When the ticket could not be moved to Awaiting
            Input, so the ticket is left for manual recovery.
        AutoCancelledError: When the ticket was parked, to halt the workflow.
    """
    if not context.is_chat:
        try:
            await _park_linear_task(context=context)
        except AwaitingInputError:
            await clear_session_build_plan(task_id=context.task.id)
            raise
    print_message("Task moved to Awaiting Input state.", style="result")
    raise AutoCancelledError(reason)


async def _run_test_plan_if_full_flow(context: Context, task: str, *, is_fasttrack: bool) -> None:
    """Run the test-plan agent unless the session runs the FastTrack flow.

    A FastTrack session implements the change and the tests it needs with the
    single build agent, so neither the test plan nor the tests agent runs.

    Args:
        context: The workflow context.
        task: The task text handed to the test-plan agent.
        is_fasttrack: Whether the session runs the FastTrack flow. The decision
            is taken when the plan step starts, because saving the plan replaces
            the context session with the saved record.
    """
    if is_fasttrack:
        print_message("FastTrack session: skipping the test-plan agent.", style="info")
        return
    await run_test_plan_step(context=context, task=task)


async def run_plan_step(context: Context) -> str | None:
    """Run the plan agent and finalize a build plan for the task.

    Iterates the plan agent, reads and saves the build plan file, records
    session token history, and resolves open questions either automatically
    (plan loop / resolve agent), via Linear comments, or through user input.
    The loop resumes the session of the current iteration: a fresh invocation
    that cannot be attributed starts fresh again instead of resuming the
    stored session of an earlier one.

    Args:
        context: The workflow context.

    Returns:
        str | None: The finalized build plan, or None when the plan is empty.

    Raises:
        AgentFailureError: When the plan agent's output matches a known failure signature.
        PlanError: When the plan agent exits with an unclassified error.
        AutoCancelledError: When the workflow stops awaiting user input, either
            because auto mode posted questions to Linear or because reading the
            plan file failed.
        UserCancelledError: When the user exits the workflow.
        InfiniteLoopError: When the plan loop attempt budget is exhausted.
    """
    current_task: str = context.task.text
    # The flow decision is taken once here: saving the plan below replaces the
    # context session with the saved record.
    is_fasttrack = context.session is not None and context.session.is_fasttrack
    # The test-plan agent receives the clarified requirements (ticket plus the
    # answers resolved during planning) without the plan-revision instructions
    # the resolve path appends to ``current_task``.
    test_plan_task: str = current_task
    answer_ids: list[str] = []
    if context.is_chat:
        messages = await list_chat_messages(task_id=context.task.id)
        question_block, answer_ids = compile_question_answers(messages=messages)
        if question_block:
            current_task = f"{current_task}\n\nAnswers to your questions:\n{question_block}"
        # The test-plan agent starts a fresh session, so it needs every
        # question-answer pair, including the answers already added to the
        # resumed build planner's context.
        all_answers_block, _ = compile_all_question_answers(messages=messages)
        if all_answers_block:
            test_plan_task = f"{test_plan_task}\n\nAnswers to your questions:\n{all_answers_block}"

    plan_file = plan_file_path(project=context.project, task=context.task, kind="plan", run_id=context.run_id)
    plan_attempts = MAX_ATTEMPTS["plan"] if context.plan_loop else 1
    resume_plan_session = bool(answer_ids)
    # The session of the current invocation, tracked apart from the stored one:
    # a fresh invocation that cannot be attributed must not resume the stale
    # session the previous iteration left behind.
    plan_session_id = context.session_id if resume_plan_session else None
    fresh_plan_runs = 0
    while plan_attempts > 0:
        print_message("Running PLAN agent", style="heading")
        await update_session_step(task_id=context.task.id, step="plan")
        remove_plan_file(path=plan_file)

        resumed_session_id = plan_session_id if resume_plan_session else None
        if resumed_session_id is None:
            # A fresh run gets its own title, so the session it creates is the
            # only one the title can match: an older session of the same task
            # is never mistaken for the run that just happened.
            fresh_plan_runs += 1
            plan_title = f"{context.task.full_title} - plan a{fresh_plan_runs}"
        else:
            plan_title = context.task.full_title
        invoked_at = int(time.time() * 1000)
        exit_code, stdout, stderr = await opencode_plan_agent(
            target_path=context.worktree_path,
            task=current_task,
            task_title=plan_title,
            project_id=context.project.id,
            environment=context.environment,
            session_id=resumed_session_id,
            plan_file=plan_file,
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="plan-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=PlanError,
            )

        # Each plan run is its own session; capture it (resolving the id from the
        # unique title, which also fixes the plan-loop stale-id bug) and mark it
        # primary so sessions.session_id always points at the live plan session.
        # A resumed run passes its known id, so no title lookup can pick an
        # older session instead.
        history = await capture_agent_session(
            task_id=context.task.id,
            step="plan",
            target_path=context.worktree_path,
            task_title=plan_title,
            session_id=resumed_session_id,
            is_primary=True,
            environment=context.environment,
            invoked_at=invoked_at,
        )
        # A captured session is the one this invocation used; a resumed run
        # keeps its session even when the capture fails, but a fresh run that
        # cannot be attributed has no session to resume.
        plan_session_id = (history.session_id if history is not None else None) or resumed_session_id
        if history is not None and history.session_id and context.session is not None:
            context.session.session_id = history.session_id

        plan_output = stdout.strip()
        print_message(f"Plain plan agent output:\n{plan_output}", style="info")

        try:
            build_plan = await read_plan_file(path=plan_file, header=PLAN_HEADER_STRING)
        except PlanError as e:
            print_message(f"Plan step failed: {e}", style="error")
            await notify_message(context=context, body=f"## Error\nPlan step failed: {e}", kind="failure")
            await move_to_awaiting_input(context=context, reason=f"Plan step failed: {e}")
        if not build_plan:
            print_message("Plan is empty, exiting the workflow.", style="error")
            return None

        context.session = await save_session(
            task_id=context.task.id,
            build_plan=build_plan,
            name=context.task.full_title,
            linear_link=context.task.url,
            kind=context.task.kind,
        )
        if context.session_id:
            print_message(f"Saved session {context.session_id}.", style="result")
        else:
            print_message("No opencode session found, saved build plan without session_id.", style="warning")

        print_message("Plan step is completed", style="heading")
        print_message(f"Plan output:\n{build_plan}")

        questions = await extract_questions(
            plan_output=f"{build_plan}\n{plan_output}" if plan_output else build_plan,
            task_id=context.task.id,
            environment=context.environment,
        )
        questions = [q for q in questions if q.lower() not in NO_ISSUE_TOKENS]
        if not questions:
            print_message("Plan is ready, proceeding to build automatically.", style="heading")
            await _run_test_plan_if_full_flow(context=context, task=test_plan_task, is_fasttrack=is_fasttrack)
            if answer_ids:
                await mark_messages_added_to_context(message_ids=answer_ids)
            return build_plan

        print_message(f"Questions detected:\n{questions}", style="heading")

        if context.plan_loop and context.auto_mode:
            plan_attempts -= 1
            if plan_attempts <= 0:
                print_message("Plan loop attempts exhausted, exiting the workflow.", style="error")
                raise InfiniteLoopError

            print_message(
                f"Plan loop enabled, sending questions to RESOLVE agent (attempts left: {plan_attempts}).",
                style="heading",
            )
            resolve_output = await run_resolve_step(
                context=context, original_task=context.task.text, questions=questions
            )
            resolved_answers = f"Resolved Answers:\n{resolve_output}"
            current_task = (
                f"Original Task:\n{context.task.text}\n\n{resolved_answers}\n\n"
                "Revisit your plan with these resolved answers, finalize it, "
                "and re-emit the Implementation Plan section."
            )
            test_plan_task = f"{test_plan_task}\n\n{resolved_answers}"
            resume_plan_session = bool(plan_session_id)
            continue

        if context.auto_mode:
            destination = "the chat thread" if context.is_chat else "Linear"
            print_message(f"Auto mode: posting questions to {destination} and exiting.", style="heading")
            for question in questions:
                if not await notify_message(context=context, body=f"{QUESTION_HEADER}\n{question}", kind="question"):
                    print_message(f"Failed to post question to {destination}", style="error")

            await move_to_awaiting_input(
                context=context, reason=f"Plan questions posted to {destination}, waiting for answers"
            )

        print_message("Waiting for user input.", style="heading")

        result, comment = await user_input([("1", "approve"), ("2", "comment"), ("3", "exit")])
        if result == "exit":
            print_message("Cancelled, exiting the workflow.", style="error")
            raise UserCancelledError

        elif result == "comment" and comment:
            current_task = comment
            test_plan_task = f"{test_plan_task}\n\nAdditional requirements:\n{comment}"
            continue

        await _run_test_plan_if_full_flow(context=context, task=test_plan_task, is_fasttrack=is_fasttrack)
        if answer_ids:
            await mark_messages_added_to_context(message_ids=answer_ids)
        return build_plan
