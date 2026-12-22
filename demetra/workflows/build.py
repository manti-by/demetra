import asyncio
import time

from demetra.library.exceptions import BuildError, InfiniteLoopError
from demetra.library.models import Context, SessionHistory
from demetra.services.agents.opencode import (
    FEEDBACK_POLICY,
    TESTS_FEEDBACK_POLICY,
    agent_failure_error,
    capture_agent_session,
    get_opencode_session_tokens,
    opencode_build_agent,
    opencode_build_fix_agent,
    opencode_compact_session,
    opencode_supports_compaction,
    opencode_tests_agent,
    opencode_tests_fix_agent,
)
from demetra.services.persistence.database import (
    get_primary_agent_session_origin_step,
    increment_review_attempts,
    promote_agent_session,
    record_session_step,
    reset_review_attempts,
    update_session_active_steps,
    update_session_step,
)
from demetra.services.runtime.flow import user_input
from demetra.services.runtime.project import bump_project_version
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import is_package_installed
from demetra.services.vcs.git import git_add_all
from demetra.settings import CONTEXT_COMPACTION_THRESHOLD, FEATURES, MAX_ATTEMPTS
from demetra.workflows.lint import run_lint_and_test
from demetra.workflows.review import run_review_agents
from demetra.workflows.validate import run_validate_agent


SOLO_BUILD_NOTE = "\n\nNo test plan was produced for this build: also write the tests it implies."

FASTTRACK_BUILD_NOTE = (
    "\n\nThis session runs the FastTrack flow: implement the change and the tests it needs in one pass."
)


async def check_and_compact_context(context: Context, context_tokens: int | None = None) -> None:
    """Compact the build session when its context snapshot exceeds the threshold.

    ``context_tokens`` is the gauge recorded on the build invocation row (the
    last assistant turn's ``input + cache.read``). When this opencode version has
    no ``run --command`` there is no CLI compaction path, so the fork-once build
    design is documented and reported as the only context bound instead of
    silently paying for a full-context turn that changes nothing. When
    compaction does run, the session is re-exported so the measured context is
    confirmed to have shrunk.

    Args:
        context: The workflow context with the active session.
        context_tokens: The recorded context snapshot, or None when unavailable.
    """
    if context.session_id is None or context_tokens is None:
        return
    if context_tokens <= CONTEXT_COMPACTION_THRESHOLD:
        return

    if not await opencode_supports_compaction(target_path=context.worktree_path, environment=context.environment):
        print_message(
            f"Context size ({context_tokens:,} tokens) exceeds threshold ({CONTEXT_COMPACTION_THRESHOLD:,}) "
            "but this opencode version has no compaction command; the fork-once build session bounds context.",
            style="warning",
        )
        return

    print_message(
        f"Context size ({context_tokens:,} tokens) exceeds threshold ({CONTEXT_COMPACTION_THRESHOLD:,}), compacting.",
        style="info",
    )
    compact_exit_code, _, compact_stderr = await opencode_compact_session(
        target_path=context.worktree_path, session_id=context.session_id, environment=context.environment
    )
    if compact_exit_code != 0:
        print_message(f"Failed to compact session: {compact_stderr.strip()}", style="error")
        return

    usage = await get_opencode_session_tokens(
        target_path=context.worktree_path,
        session_id=context.session_id,
        environment=context.environment,
    )
    if usage is None or usage.context is None:
        return
    if usage.context >= context_tokens:
        print_message(
            f"Compaction did not reduce context ({usage.context:,} tokens, was {context_tokens:,}); "
            "the fork-once build session remains the only context bound.",
            style="warning",
        )
        return
    print_message(f"Context size after compaction: {usage.context:,} tokens.", style="info")


async def run_feature_and_tests_agents(
    context: Context, build_plan: str, is_first_build: bool, feedback: str | None = None
) -> SessionHistory | None:
    """Run the feature-code and tests agents concurrently on one worktree.

    With a persisted test plan, the feature agent keeps the fork-once session
    behaviour so the build inherits the plan context, and the tests agent starts
    a fresh session so it writes the tests from the test plan independently. Edit
    ownership is disjoint by permission for the file-editing tools: the tests
    agent may only write test paths and the feature agent may not. Shell commands
    run with the host user's authority and no per-agent isolation, so both agent
    prompts state the same boundary. Both runs are awaited before either
    result is inspected; a non-zero exit from either raises a typed agent error.
    Without a test plan the fallback ``build-solo-agent`` implements the feature
    and its tests together, so test ownership stays with an agent that can edit
    test files and the regular build agent still never writes them. A FastTrack
    session has no test plan by definition, so it always takes that solo path.
    On a later iteration the tests agent receives the active feedback on top of
    the test plan, so a review or validate comment that asks for a test change
    reaches the agent allowed to make it. ``feedback`` carries first-iteration
    feedback (such as a CodeRabbit review summary) straight to the tests agent
    without exposing the initial implementation plan to it. The feature session
    only becomes the task's primary session once both agents succeeded, so a
    failed run is never the session the next run resumes.

    Args:
        context: The workflow context.
        build_plan: The plan fed to the feature agent.
        is_first_build: Whether this is the first build iteration, which forks
            the plan session once. A primary session that is already a build
            session (a rerun or commit retry) is resumed instead of re-forked,
            so fork chains never nest.
        feedback: Optional first-iteration feedback to hand to the tests agent
            alongside the test plan.

    Returns:
        SessionHistory | None: The feature agent's captured invocation, or None
            when it could not be attributed.

    Raises:
        AgentFailureError: When either agent's output matches a known failure
            signature, or a run exhausts its retry budget.
        BuildError: When either agent exits with an unclassified error.
    """
    # The decision uses the step that created the primary session, not its
    # current step: a feature repair records ``fix`` on the build session, and
    # a mutable step would fork that session again on the next review batch.
    fork = (
        is_first_build
        and bool(context.session_id)
        and await get_primary_agent_session_origin_step(task_id=context.task.id) != "build"
    )
    invoked_at = int(time.time() * 1000)
    tests_title = f"{context.task.full_title} - tests"
    is_fasttrack = context.session is not None and context.session.is_fasttrack
    # A FastTrack session runs the plan and build agents only: the change and
    # the tests it needs come from the single solo build agent below, so any
    # plan left on the session from an earlier full-flow run is ignored.
    test_plan = None if is_fasttrack else (context.session.test_plan if context.session is not None else None)
    feedback_items = build_plan
    if not is_first_build:
        build_plan = f"{build_plan}{FEEDBACK_POLICY}"

    if not test_plan:
        # Without a test plan there is nothing for the dedicated tests agent to
        # implement, so the fallback solo agent implements the feature and its
        # tests together; the feature-only build agent never writes tests.
        print_message("Running BUILD agent", style="heading")
        solo_note = FASTTRACK_BUILD_NOTE if is_fasttrack else SOLO_BUILD_NOTE
        exit_code, stdout, stderr = await opencode_build_agent(
            target_path=context.worktree_path,
            task=f"{build_plan}{solo_note}",
            session_id=context.session_id,
            task_title=context.task.full_title,
            project_id=context.project.id,
            environment=context.environment,
            fork=fork,
            agent="build-solo-agent",
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="build-solo-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )
        history = await capture_agent_session(
            task_id=context.task.id,
            step="build",
            target_path=context.worktree_path,
            task_title=context.task.full_title,
            session_id=context.session_id,
            forked=fork,
            is_primary=is_first_build,
            environment=context.environment,
            invoked_at=invoked_at,
        )
        if history is not None and history.session_id and context.session is not None:
            context.session.session_id = history.session_id
        return history

    print_message("Running BUILD and TESTS agents", style="heading")
    # On a later iteration the feature agent receives the review, validate or
    # lint feedback; the tests agent receives the same feedback on top of the
    # test plan so test-file changes reach the only agent allowed to make them.
    # On the first iteration an explicit ``feedback`` value (such as a
    # CodeRabbit summary) also reaches the tests agent, while the initial
    # implementation plan stays out of its prompt.
    tests_feedback = feedback if is_first_build else feedback_items
    tests_task = test_plan
    if tests_feedback:
        tests_task = f"{test_plan}\n\nFeedback to apply to the tests:\n{tests_feedback}"
    # Both agents start together, so the session advertises the pair until they
    # finish: the diagram draws one chip per concurrently active agent step.
    await update_session_active_steps(task_id=context.task.id, active_steps=["build", "tests"])
    futures = {
        "build-agent": asyncio.ensure_future(
            opencode_build_agent(
                target_path=context.worktree_path,
                task=build_plan,
                session_id=context.session_id,
                task_title=context.task.full_title,
                project_id=context.project.id,
                environment=context.environment,
                fork=fork,
                stage=False,
            )
        ),
        "tests-agent": asyncio.ensure_future(
            opencode_tests_agent(
                target_path=context.worktree_path,
                task=tests_task,
                task_title=tests_title,
                project_id=context.project.id,
                environment=context.environment,
                stage=False,
                instructions="" if is_first_build else TESTS_FEEDBACK_POLICY,
            )
        ),
    }
    failure: BaseException | None = None
    tasks = list(futures.values())
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        # ``asyncio.wait`` does not cancel the tasks it leaves pending, so a
        # cancelled parent would let an agent run on after the build exits.
        # Cancel and join every task before the cancellation propagates;
        # run_command stops each agent's whole process tree, including the
        # groups of the shell commands OpenCode started detached, and confirms
        # they exited, so nothing can keep writing to the worktree after the join.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Neither agent runs any more, so the session stops advertising the
        # pair: the diagram should not keep blinking two agents between stages.
        await update_session_active_steps(task_id=context.task.id, active_steps=[])

    results: dict[str, tuple[int, str, str]] = {}
    for name, future in futures.items():
        if future.cancelled():
            continue
        exception = future.exception()
        if exception is not None:
            if failure is None:
                failure = exception
            continue
        results[name] = future.result()

    history = await capture_agent_session(
        task_id=context.task.id,
        step="build",
        target_path=context.worktree_path,
        task_title=context.task.full_title,
        session_id=context.session_id,
        forked=fork,
        environment=context.environment,
        invoked_at=invoked_at,
    )
    await capture_agent_session(
        task_id=context.task.id,
        step="tests",
        target_path=context.worktree_path,
        task_title=tests_title,
        environment=context.environment,
        invoked_at=invoked_at,
    )

    if failure is not None:
        raise failure

    for name, (exit_code, stdout, stderr) in results.items():
        if exit_code != 0:
            raise agent_failure_error(
                agent=name,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )

    # The fork only becomes the primary session once the agents succeeded: a
    # failed run must not be the session the next run resumes.
    if is_first_build and history is not None and history.session_id:
        await promote_agent_session(task_id=context.task.id, session_id=history.session_id)

    if history is not None and history.session_id and context.session is not None:
        context.session.session_id = history.session_id

    return history


async def run_build_fix_pass(context: Context) -> bool:
    """Run the suite after the concurrent build and fix failing tests.

    Runs only the test suite, not ruff: neither fix agent may fix style in a
    test file, so lint errors are left to the main loop's lint step, whose
    feedback reaches the tests agent too. When pytest is disabled or not
    installed the checks are reported as skipped instead of claimed as passed.
    Extracts the actionable errors and re-invokes the feature agent with them.
    The feature agent only changes feature code: a test that is itself wrong is
    corrected by the tests agent, whose policy permits a correction but never a
    weakened, skipped or deleted test. The suite is rechecked after the feature
    repair, so the tests agent is skipped when the repair already fixed the
    failure and otherwise receives the refreshed errors. Repeats up to
    ``MAX_ATTEMPTS["build_fix"]`` times and rechecks after the last fix. Budget
    exhaustion is reported but does not abort the workflow; the caller's
    validate/review/lint loop continues.

    Args:
        context: The workflow context.

    Returns:
        bool: True when the suite passes or the check is skipped, False when
            the fix budget is spent.

    Raises:
        AgentFailureError: When either fix agent's output matches a known
            failure signature.
        BuildError: When either fix agent exits with an unclassified error.
    """
    attempts = MAX_ATTEMPTS["build_fix"]
    pytest_available = FEATURES["is_pytest_enabled"] and await is_package_installed(
        target_path=context.worktree_path, package_name="pytest", environment=context.environment
    )
    if not pytest_available:
        print_message("Tests skipped after the build: pytest is disabled or not installed.", style="warning")
        return True
    for attempt in range(attempts + 1):
        result = await run_lint_and_test(
            target_path=context.worktree_path,
            session_id=context.session_id,
            task_id=context.task.id,
            environment=context.environment,
            full_suite=True,
            include_lint=False,
        )
        if not result.has_errors:
            if result.ran_pytest:
                print_message("Tests pass after the build.", style="result")
            else:
                print_message("Tests skipped after the build: pytest is disabled or not installed.", style="warning")
            return True
        errors = result.errors
        if attempt == attempts:
            break
        if not errors:
            errors = "Tests failed with no captured output; inspect the worktree and fix the feature."

        await update_session_step(task_id=context.task.id, step="fix")
        await record_session_step(task_id=context.task.id, step="fix", repeat=True)
        print_message(f"Running BUILD agent to fix failing tests (attempt {attempt + 1}/{attempts})", style="heading")
        invoked_at = int(time.time() * 1000)
        exit_code, stdout, stderr = await opencode_build_fix_agent(
            target_path=context.worktree_path,
            task=errors,
            session_id=context.session_id,
            task_title=context.task.full_title,
            project_id=context.project.id,
            environment=context.environment,
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="build-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )
        await capture_agent_session(
            task_id=context.task.id,
            step="fix",
            target_path=context.worktree_path,
            task_title=context.task.full_title,
            session_id=context.session_id,
            environment=context.environment,
            invoked_at=invoked_at,
        )

        # The feature repair may already have fixed the failure, so recheck
        # before invoking the tests agent with the stale errors.
        result = await run_lint_and_test(
            target_path=context.worktree_path,
            session_id=context.session_id,
            task_id=context.task.id,
            environment=context.environment,
            full_suite=True,
            include_lint=False,
        )
        if not result.has_errors:
            if result.ran_pytest:
                print_message("Tests pass after the build.", style="result")
            else:
                print_message("Tests skipped after the build: pytest is disabled or not installed.", style="warning")
            return True
        errors = result.errors
        if not errors:
            errors = "Tests failed with no captured output; inspect the worktree and fix the feature."

        tests_title = f"{context.task.full_title} - fix tests"
        test_plan = context.session.test_plan if context.session is not None else None
        print_message(
            f"Running TESTS agent to correct a wrong test (attempt {attempt + 1}/{attempts})", style="heading"
        )
        tests_invoked_at = int(time.time() * 1000)
        exit_code, stdout, stderr = await opencode_tests_fix_agent(
            target_path=context.worktree_path,
            task=errors,
            test_plan=test_plan,
            task_title=tests_title,
            project_id=context.project.id,
            environment=context.environment,
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="tests-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )
        await capture_agent_session(
            task_id=context.task.id,
            step="fix",
            target_path=context.worktree_path,
            task_title=tests_title,
            environment=context.environment,
            invoked_at=tests_invoked_at,
        )

    print_message(f"Fix pass exhausted after {attempts} attempts, continuing to validation.", style="warning")
    return False


async def run_build_step(build_plan: str, context: Context, feedback: str | None = None) -> None:
    """Run the build, validate, review, version bump and lint/test loop.

    Iterates the build agent, feeding it missing plan items, review comments or
    lint/test failures as the next task until the pipeline is clean or the
    attempt budget is exhausted. The review-round budget is durable
    (``sessions.review_attempts``): rounds whose comments were applied are
    counted there, so a workflow restart resumes the stored count instead of
    renewing the budget. The first invocation forks the plan session
    once; every later iteration resumes the fork so the context is bounded
    exactly once. A ``kind='step'`` history row is recorded every time the
    build starts, so the feedback-loop transitions the step-count query reads
    stay visible even when the agent fails before capturing an invocation row.
    The validate agent checks the staged diff for plan coverage
    before the review agents run; the project version is bumped once after the
    first clean pass.

    Args:
        build_plan: The plan to feed the build agent on the first iteration.
        context: The workflow context.
        feedback: Optional first-iteration feedback (such as a review summary
            from the comments workflow) forwarded to the tests agent alongside
            the test plan, keeping the initial implementation plan out of it.

    Raises:
        AgentFailureError: When a build or validate agent's output matches a
            known failure signature.
        BuildError: When the build or validate agent exits with an unclassified
            error.
        InfiniteLoopError: When the attempt budget is exhausted.
    """
    current_task: str = build_plan
    rerun_attempts = MAX_ATTEMPTS["build"]
    validate_attempts = MAX_ATTEMPTS["build"]
    # The review budget is durable: sessions.review_attempts counts the rounds
    # whose comments were already applied, so a watcher restart resumes the
    # stored count instead of granting a fresh budget every run.
    review_attempts = MAX_ATTEMPTS["review"] - (context.session.review_attempts if context.session else 0)
    if review_attempts <= 0:
        review_attempts = 0
        print_message(
            f"Durable review budget exhausted ({MAX_ATTEMPTS['review']} rounds already applied).",
            style="warning",
        )
    is_version_updated = False
    review_step_finished = False
    is_first_build = True
    fix_pass_done = False
    review_round = 0
    while rerun_attempts:
        await update_session_step(task_id=context.task.id, step="build")
        await record_session_step(task_id=context.task.id, step="build", repeat=True)

        history = await run_feature_and_tests_agents(
            context=context, build_plan=current_task, is_first_build=is_first_build, feedback=feedback
        )
        context_tokens = history.context_tokens if history is not None else None
        is_first_build = False

        await check_and_compact_context(context, context_tokens)

        has_test_plan = (
            context.session is not None and bool(context.session.test_plan) and not context.session.is_fasttrack
        )
        if has_test_plan and not fix_pass_done:
            fix_pass_done = True
            await run_build_fix_pass(context=context)

        # The concurrent agents leave their changes unstaged to avoid racing on
        # the git index, and a solo agent may forget to stage; validate and
        # review read only the staged diff.
        await git_add_all(
            target_path=context.worktree_path,
            environment=context.environment,
            project_id=context.project.id,
        )

        if review_attempts > 0 and validate_attempts > 0 and not review_step_finished:
            await update_session_step(task_id=context.task.id, step="validate")
            missing_items = await run_validate_agent(
                target_path=context.worktree_path,
                build_plan=build_plan,
                task_title=context.task.full_title,
                task_id=context.task.id,
                project_id=context.project.id,
                environment=context.environment,
            )
            if missing_items:
                if context.auto_mode:
                    current_task = missing_items
                    rerun_attempts -= 1
                    validate_attempts -= 1
                    continue

                result, _ = await user_input(options=[("1", "apply missing plan items"), ("2", "skip")])
                if result == "apply missing plan items":
                    print_message(message="Applying missing plan items.")
                    current_task = missing_items
                    rerun_attempts -= 1
                    validate_attempts -= 1
                    continue
                else:
                    print_message("Continuing the workflow.", style="result")
                    rerun_attempts = MAX_ATTEMPTS["build"]
                    validate_attempts = MAX_ATTEMPTS["build"]
                    review_attempts = MAX_ATTEMPTS["review"]
                    await reset_review_attempts(task_id=context.task.id)

            await update_session_step(task_id=context.task.id, step="review")
            review_round += 1
            review_comments = await run_review_agents(
                target_path=context.worktree_path,
                task_id=context.task.id,
                task_title=context.task.full_title,
                round_index=review_round,
                project_id=context.project.id,
                environment=context.environment,
            )
            if review_comments:
                if context.auto_mode:
                    current_task = review_comments
                    rerun_attempts -= 1
                    review_attempts -= 1
                    await increment_review_attempts(task_id=context.task.id)
                    continue

                result, _ = await user_input([("1", "apply review comments"), ("2", "skip")])
                if result == "apply review comments":
                    print_message("Applying proposed changes.")
                    current_task = review_comments
                    rerun_attempts -= 1
                    review_attempts -= 1
                    await increment_review_attempts(task_id=context.task.id)
                    continue
                else:
                    print_message("Continuing the workflow.", style="result")
                    rerun_attempts = MAX_ATTEMPTS["build"]
                    validate_attempts = MAX_ATTEMPTS["build"]
                    review_attempts = MAX_ATTEMPTS["review"]
                    await reset_review_attempts(task_id=context.task.id)
        else:
            print_message("Skipping CODE REVIEW (attempt budget reached)", style="warning")

        review_step_finished = True

        if not is_version_updated:
            new_version = bump_project_version(target_path=context.worktree_path)
            print_message(f"Updated project version to {new_version}", style="info")
            is_version_updated = True

        lint_result = await run_lint_and_test(
            target_path=context.worktree_path,
            session_id=context.session_id,
            task_id=context.task.id,
            environment=context.environment,
            full_suite=True,
        )
        if lint_result.has_errors:
            current_task = (
                lint_result.errors
                or "Lint or tests failed with no captured output; inspect the worktree and fix the failure."
            )
            rerun_attempts -= 1
            continue
        return

    raise InfiniteLoopError
