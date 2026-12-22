import time
from pathlib import Path
from typing import NamedTuple

from demetra.library.exceptions import BuildError, LintError
from demetra.library.models import SessionEnvironment
from demetra.services.agents.opencode import (
    FEEDBACK_POLICY,
    agent_failure_error,
    capture_agent_session,
    opencode_build_agent,
)
from demetra.services.llm.openrouter import ERRORS_OUTPUT_MAX_CHARS, ErrorSource, extract_errors
from demetra.services.persistence.database import record_session_step, update_session_step
from demetra.services.quality.errors import parse_pytest_errors, parse_ruff_errors
from demetra.services.quality.lint import run_ruff_checks, run_ruff_format, run_ty_check
from demetra.services.quality.test import run_pytests
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import is_package_installed
from demetra.services.vcs.git import git_add_all, git_commit, git_force_push
from demetra.settings import FEATURES, MAX_ATTEMPTS


class LintTestResult(NamedTuple):
    """The outcome of the optional ruff and pytest checks.

    ``has_errors`` alone cannot tell a passing check from a skipped one: both
    report no errors. The steps that ran are named next to it, so a caller
    never reports a pass for a check that never ran.
    """

    has_errors: bool
    errors: str | None
    ran_pytest: bool


async def _extract_errors(
    raw_output: str,
    *,
    stderr: str | None = None,
    source: ErrorSource,
    task_id: str | None,
    environment: SessionEnvironment | None,
) -> str:
    """Return the cleaned errors for the build agent, or the capped raw output.

    The errors are parsed deterministically first: the pytest parser reads only
    the short-summary section, so the captured output a test printed cannot
    hide the real failure. The LLM extractor only runs when ``stdout`` holds no
    recognizable format, combining ``stdout`` and ``stderr`` so tool failures
    written only to ``stderr`` (such as an invalid configuration) still reach
    the agent. When the LLM call fails or returns nothing, the combined output
    is passed through, capped to the same window ``extract_errors`` reads (head
    for ruff and ty, tail for pytest).

    Args:
        raw_output: The raw ruff, ty or pytest stdout.
        stderr: Optional raw stderr from the same invocation.
        source: The tool that produced the output, ``ruff``, ``ty`` or ``pytest``.
        task_id: Optional task id used to record the LLM call in the session history.
        environment: The resolved session environment forwarded to the LLM.

    Returns:
        str: The numbered error list, or the capped output when extraction failed.
    """
    parsed: list[str] = []
    if source == "ruff":
        parsed = parse_ruff_errors(output=raw_output)
    elif source == "pytest":
        parsed = parse_pytest_errors(output=raw_output)
    if parsed:
        return "\n".join(f"{i + 1}. {error}" for i, error in enumerate(parsed))

    combined_stderr = stderr
    if source == "pytest" and stderr:
        # Reserve most of the tail window for stdout: pytest's short summary and
        # INTERNALERROR tracebacks sit at the end of stdout, and an unbounded
        # stderr appended after them would push them out of the capped output.
        stderr_budget = max(1, ERRORS_OUTPUT_MAX_CHARS // 4)
        combined_stderr = stderr[-stderr_budget:]
    combined = "\n".join(part for part in (raw_output, combined_stderr) if part and part.strip())
    if not combined:
        return ""

    capped = combined[:ERRORS_OUTPUT_MAX_CHARS] if source in ("ruff", "ty") else combined[-ERRORS_OUTPUT_MAX_CHARS:]
    try:
        findings = await extract_errors(errors_output=combined, source=source, task_id=task_id, environment=environment)
    except LintError:
        print_message("Failed to extract the errors, sending the raw output to the build agent.", style="warning")
        return capped

    if not findings:
        return capped
    return "\n".join(f"{i + 1}. {finding}" for i, finding in enumerate(findings))


async def _mark_step(task_id: str, step: str, *, status: str | None = None) -> None:
    """Advance the session step, keeping a pinned status when one is given.

    The merge and rebase workflows report their own status for the whole run,
    so their CI phases must not overwrite it with ``build``, ``lint`` or
    ``test`` while they execute.

    Args:
        task_id: The task identifier.
        step: The step being run.
        status: The session status to report instead of ``step``, if any.
    """
    await update_session_step(task_id=task_id, step=status or step)


async def run_lint_and_test(
    target_path: Path,
    *,
    session_id: str | None = None,
    task_id: str | None = None,
    environment: SessionEnvironment | None = None,
    full_suite: bool = False,
    step: str | None = None,
    include_lint: bool = True,
) -> LintTestResult:
    """Run the optional ruff, ty and pytest steps over a project directory.

    Ruff, ty and pytest only run when the package is installed and the matching
    feature flag is enabled. The first failing step returns its extracted
    errors as feedback for the build agent. A step that is skipped is
    reported as not run, so a caller cannot mistake it for a pass.

    Args:
        target_path: Directory to lint and test.
        session_id: Optional opencode session id forwarded to the pytest runner.
        task_id: Optional task id used to advance the session step, record the
            lint/test history rows and record the error-extraction LLM call.
        environment: The resolved session environment forwarded to the subprocess
            and to the error-extraction LLM call.
        full_suite: Run the whole pytest suite instead of only the last failures.
        step: Optional session status to report instead of ``lint`` or ``test``,
            used by the merge and rebase workflows.
        include_lint: Run the ruff and ty steps before pytest; False runs only pytest.

    Returns:
        LintTestResult: Whether a step failed, the failure output when one did
            and whether pytest actually ran.
    """
    if (
        include_lint
        and await is_package_installed(target_path=target_path, package_name="ruff", environment=environment)
        and FEATURES["is_ruff_enabled"]
    ):
        print_message("Running RUFF linter", style="heading")
        if task_id:
            await _mark_step(task_id=task_id, step="lint", status=step)
            await record_session_step(task_id=task_id, step="lint", repeat=True)

        await run_ruff_format(target_path=target_path, environment=environment)
        ruff_exit_code, ruff_result, ruff_stderr = await run_ruff_checks(
            target_path=target_path, environment=environment
        )
        if ruff_exit_code:
            print_message("Processing RUFF comments", style="result")
            errors = await _extract_errors(
                raw_output=ruff_result,
                stderr=ruff_stderr,
                source="ruff",
                task_id=task_id,
                environment=environment,
            )
            print_message(errors, style="info")
            if task_id:
                await _mark_step(task_id=task_id, step="lint", status=step)
            return LintTestResult(has_errors=True, errors=errors, ran_pytest=False)

    if (
        include_lint
        and await is_package_installed(target_path=target_path, package_name="ty", environment=environment)
        and FEATURES["is_type_check_enabled"]
    ):
        print_message(message="Running TY type checker", style="heading")
        if task_id:
            await _mark_step(task_id=task_id, step="lint", status=step)
            await record_session_step(task_id=task_id, step="lint", repeat=True)

        ty_exit_code, ty_result, ty_stderr = await run_ty_check(target_path=target_path, environment=environment)
        if ty_exit_code:
            print_message(message="Processing TY errors", style="result")
            errors = await _extract_errors(
                raw_output=ty_result,
                stderr=ty_stderr,
                source="ty",
                task_id=task_id,
                environment=environment,
            )
            print_message(message=errors, style="info")
            if task_id:
                await _mark_step(task_id=task_id, step="lint", status=step)
            return LintTestResult(has_errors=True, errors=errors, ran_pytest=False)

    ran_pytest = False

    if (
        await is_package_installed(target_path=target_path, package_name="pytest", environment=environment)
        and FEATURES["is_pytest_enabled"]
    ):
        print_message("Running PYTESTs", style="heading")
        ran_pytest = True
        if task_id:
            await _mark_step(task_id=task_id, step="test", status=step)
            await record_session_step(task_id=task_id, step="test", repeat=True)

        pytest_exit_code, pytest_result, pytest_stderr = await run_pytests(
            target_path=target_path, session_id=session_id, environment=environment, full_suite=full_suite
        )
        if pytest_exit_code:
            print_message("Processing PYTEST errors", style="result")
            errors = await _extract_errors(
                raw_output=pytest_result,
                stderr=pytest_stderr,
                source="pytest",
                task_id=task_id,
                environment=environment,
            )
            print_message(errors, style="info")
            if task_id:
                await _mark_step(task_id=task_id, step="lint", status=step)
            return LintTestResult(has_errors=True, errors=errors, ran_pytest=True)

    if task_id:
        await _mark_step(task_id=task_id, step="lint", status=step)
    return LintTestResult(has_errors=False, errors=None, ran_pytest=ran_pytest)


async def _commit_and_push_ci_fixes(
    target_path: Path,
    *,
    branch_name: str,
    task_title: str,
    environment: SessionEnvironment | None,
    project_id: str,
) -> None:
    """Commit any staged CI fixes, including ruff formatting, and push them."""
    if await git_add_all(target_path=target_path, environment=environment, project_id=project_id):
        await git_commit(
            target_path=target_path,
            message=f"fix: resolve CI failures for {task_title}",
            environment=environment,
            project_id=project_id,
        )
    await git_force_push(
        target_path=target_path,
        branch_name=branch_name,
        environment=environment,
        project_id=project_id,
    )


async def run_ci_loop(
    target_path: Path,
    *,
    task_id: str,
    project_id: str,
    branch_name: str,
    task_title: str,
    session_id: str | None = None,
    environment: SessionEnvironment | None = None,
    step: str | None = None,
) -> bool:
    """Run lint and tests, feeding failures back to the build agent.

    Tickets and chats share the session step as their status, so a repair round
    marks the session ``build`` unless the caller pins a status of its own —
    the merge and rebase workflows report ``merge`` and ``rebase`` for their
    whole run. At most ``MAX_ATTEMPTS["ci"]`` repair rounds run, and the last
    repair is rechecked before the budget is declared exhausted. The whole
    pytest suite runs on every check, so a repair that breaks a previously
    passing test is caught instead of being hidden by last-failed mode. A failed
    check with no captured output is still a failure: the build agent gets a
    generic prompt instead of an empty task. Repairs run as the ``build-solo-agent``
    because a failing check can name any file, test files included, which the
    feature-only ``build-agent`` is not permitted to edit.

    Args:
        target_path: Directory to lint, test and repair.
        task_id: Task identifier used for session steps and history rows.
        project_id: Project id forwarded to the agent and the git helpers.
        branch_name: Branch that receives the committed fixes.
        task_title: Unique session title used for the agent invocation.
        session_id: Optional opencode session id to resume.
        environment: The resolved session environment.
        step: Optional session status to report instead of ``build``.

    Returns:
        bool: True when lint and tests pass, False when the budget is exhausted.
    """
    await _mark_step(task_id=task_id, step="build", status=step)

    for attempt in range(MAX_ATTEMPTS["ci"] + 1):
        result = await run_lint_and_test(
            target_path=target_path,
            session_id=session_id,
            task_id=task_id,
            environment=environment,
            full_suite=True,
            step=step,
        )
        if not result.has_errors:
            await _mark_step(task_id=task_id, step="build", status=step)
            await _commit_and_push_ci_fixes(
                target_path=target_path,
                branch_name=branch_name,
                task_title=task_title,
                environment=environment,
                project_id=project_id,
            )
            return True
        errors = result.errors
        if not errors:
            errors = "Lint or tests failed with no captured output; inspect the worktree and rerun the checks."
        if attempt == MAX_ATTEMPTS["ci"]:
            break

        await _mark_step(task_id=task_id, step="build", status=step)
        await record_session_step(task_id=task_id, step="build", repeat=True)

        print_message("Running BUILD agent", style="heading")
        invoked_at = int(time.time() * 1000)
        exit_code, stdout, stderr = await opencode_build_agent(
            target_path=target_path,
            task=f"{errors}{FEEDBACK_POLICY}",
            agent="build-solo-agent",
            session_id=session_id,
            task_title=task_title,
            project_id=project_id,
            environment=environment,
        )
        if exit_code != 0:
            raise agent_failure_error(
                agent="build-solo-agent",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                fallback=BuildError,
            )

        await capture_agent_session(
            task_id=task_id,
            step="build",
            target_path=target_path,
            task_title=task_title,
            session_id=session_id,
            environment=environment,
            invoked_at=invoked_at,
        )

        await _commit_and_push_ci_fixes(
            target_path=target_path,
            branch_name=branch_name,
            task_title=task_title,
            environment=environment,
            project_id=project_id,
        )

    await _mark_step(task_id=task_id, step="build", status=step)
    print_message(f"CI budget exhausted after {MAX_ATTEMPTS['ci']} repair attempts.", style="warning")
    return False
