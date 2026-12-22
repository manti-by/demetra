import asyncio
import logging
import time
from pathlib import Path

from demetra.library.exceptions import ReviewError
from demetra.library.models import SessionEnvironment
from demetra.library.types import CodeRabbitFinding
from demetra.services.agents.coderabbit import coderabbit_review_agent, format_findings_for_review
from demetra.services.agents.opencode import agent_failure_error, capture_agent_session, opencode_review_agent
from demetra.services.llm.openrouter import summarize_review
from demetra.services.persistence.database import update_session_active_steps
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import NO_ISSUE_TOKENS_CASE
from demetra.settings import CODERABBIT, FEATURES, OPENCODE


logger = logging.getLogger(__name__)


def filter_meaningful_reviews(findings: list[str]) -> list[str]:
    """Keep only review findings substantial enough to act on.

    Drops short strings and no-issue tokens.

    Args:
        findings: The review findings to filter.

    Returns:
        list[str]: The meaningful findings.
    """
    return [f for f in findings if len(f) >= 10 and f.casefold() not in NO_ISSUE_TOKENS_CASE]


async def summarize_findings(
    review_output: str,
    *,
    task_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> str | None:
    """Summarize raw review output into actionable, numbered findings.

    Shared by the review agents and the CodeRabbit comments workflow so both
    use the same LLM summarizer and meaningfulness filter.

    Args:
        review_output: The raw review text.
        task_id: Optional task id used to record the LLM call in session history.
        environment: The resolved session environment configuring the LLM.

    Returns:
        str | None: Numbered findings, or None when there are none.

    Raises:
        ReviewError: When the LLM summarization fails.
    """
    findings = await summarize_review(review_output=review_output, task_id=task_id, environment=environment)
    meaningful = filter_meaningful_reviews(findings)
    if not meaningful:
        print_message("No actionable comments found, continuing the workflow.", style="result")
        return None

    print_message("Review agents returned comments", style="result")
    findings_text = "\n".join(f"{i + 1}. {finding}" for i, finding in enumerate(meaningful))
    print_message(findings_text, style="result")
    return findings_text


def should_run_coderabbit(round_index: int, environment: SessionEnvironment | None = None) -> bool:
    """Decide whether the CodeRabbit reviewer runs in this review round.

    CodeRabbit requires the general feature flag and a resolved API key, and by
    default runs only on the first review round so its review latency and plan
    allowance are spent once per build loop rather than on every round. Every
    skip is logged at info level; none of them raises, so a project without
    CodeRabbit configured simply runs the OpenCode reviewers alone.

    Args:
        round_index: The 1-based build review round.
        environment: The resolved session environment, used to resolve the key.

    Returns:
        bool: True when the CodeRabbit reviewer should run this round.
    """
    if not FEATURES["is_coderabbit_enabled"]:
        logger.info("CodeRabbit review skipped: IS_CODERABBIT_ENABLED is false")
        return False

    api_key = environment.coderabbit_api_key if environment is not None else CODERABBIT["api_key"]
    if not api_key:
        logger.info("CodeRabbit review skipped: no API key configured")
        return False

    if round_index > 1 and not FEATURES["is_coderabbit_every_round_enabled"]:
        logger.info("CodeRabbit review skipped: not the first review round")
        return False

    return True


async def _run_coderabbit_review(
    target_path: Path, project_id: str | None, environment: SessionEnvironment | None
) -> tuple[int, list[CodeRabbitFinding], str]:
    """Run the CodeRabbit reviewer, degrading to no findings on an OS error.

    A missing or non-executable CLI raises ``OSError`` from the subprocess; that
    is a soft failure, so it is logged and reported as an empty, non-zero result
    instead of aborting the review round.

    Args:
        target_path: Directory to run the review in.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, list[CodeRabbitFinding], str]: Exit code, parsed findings and
            stderr of the review run.
    """
    try:
        return await coderabbit_review_agent(target_path=target_path, project_id=project_id, environment=environment)
    except OSError as e:
        logger.warning(f"CodeRabbit review could not run: {e}")
        return 1, [], str(e)


async def run_review_agents(
    target_path: Path,
    *,
    task_id: str | None = None,
    task_title: str | None = None,
    round_index: int = 0,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> str | None:
    """Run all configured review agents in parallel and summarize their output.

    Each OpenCode review agent runs in its own session with a title unique to
    the round and model, so every run is attributed as its own ``review``
    invocation row (one per round and model). Gathers the outputs, filters
    no-issue lines, summarizes them via the LLM and keeps only meaningful
    findings.

    The CodeRabbit CLI reviewer runs alongside the OpenCode reviewers when it is
    enabled and an API key resolves (see :func:`should_run_coderabbit`), and its
    NDJSON findings are formatted into the same raw review text, so the build
    agent receives them through the identical summarizer path as the OpenCode
    reviewers. Its failure is a soft warning that contributes no findings and
    never aborts the round: the task is coordinated separately, so a CodeRabbit
    error cannot cancel the OpenCode reviews still running. An OpenCode failure
    keeps its own propagation and cancels only the remaining OpenCode reviews
    (and the CodeRabbit one).

    An OpenCode reviewer that exits non-zero is skipped with a warning, so the
    findings of the reviewers that completed still reach the summarizer; the
    round fails only when every OpenCode reviewer exited non-zero.

    When a task id is supplied, the round advertises one review entry per
    concurrently running reviewer (CodeRabbit included) so the session diagram
    can draw every active agent; the set is cleared when the round ends.

    Args:
        target_path: Directory to run the reviews in.
        task_id: Optional task id used to record each review invocation.
        task_title: Optional session title base, suffixed per model.
        round_index: The 1-based build review round, used in the title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: The resolved session environment, forwarded to the review
            agents, used to resolve their models and to configure the LLM
            summarizer.

    Returns:
        str | None: The numbered review comments, or None when there are none.

    Raises:
        AgentFailureError: When every review agent exits non-zero and the first
            failure matches a known failure signature.
        ReviewError: When every review agent exits non-zero with an
            unclassified error, or the LLM review summarization fails.
    """
    print_message("Running REVIEW agents", style="heading")

    models = environment.review_models if environment is not None else OPENCODE["review_models"]
    base_title = task_title or "review"
    titles = [f"{base_title} - review r{round_index} {model}" for model in models]
    invoked_at = int(time.time() * 1000)
    review_agents = [
        opencode_review_agent(
            target_path=target_path,
            model=model,
            task_title=title,
            environment=environment,
            project_id=project_id,
        )
        for model, title in zip(models, titles, strict=True)
    ]
    runs_coderabbit = should_run_coderabbit(round_index=round_index, environment=environment)
    results: list[tuple[int, str, str]] = []
    coderabbit_findings: list[CodeRabbitFinding] = []
    failure: BaseException | None = None
    if task_id is not None:
        # Every reviewer runs at the same time, so the session advertises one
        # review entry per agent until the round ends: the diagram draws one
        # chip per concurrently active agent.
        await update_session_active_steps(
            task_id=task_id, active_steps=["review"] * (len(models) + (1 if runs_coderabbit else 0))
        )
    try:
        tasks = [asyncio.ensure_future(agent) for agent in review_agents]
        coderabbit_task = None
        if runs_coderabbit:
            coderabbit_task = asyncio.ensure_future(
                _run_coderabbit_review(target_path=target_path, project_id=project_id, environment=environment)
            )
        if tasks:
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            for task in tasks:
                if task.cancelled():
                    continue
                exception = task.exception()
                if exception is not None:
                    if failure is None:
                        failure = exception
                    continue
                results.append(task.result())

        if coderabbit_task is not None:
            if failure is not None:
                coderabbit_task.cancel()
                await asyncio.gather(coderabbit_task, return_exceptions=True)
            else:
                outcome = (await asyncio.gather(coderabbit_task, return_exceptions=True))[0]
                if isinstance(outcome, BaseException):
                    logger.warning(f"CodeRabbit review failed: {outcome}")
                else:
                    exit_code, findings, stderr = outcome
                    if exit_code != 0:
                        logger.warning(f"CodeRabbit review incomplete (exit code {exit_code}): {stderr.strip()[:500]}")
                    else:
                        coderabbit_findings = findings

        for title in titles:
            await capture_agent_session(
                task_id=task_id,
                step="review",
                target_path=target_path,
                task_title=title,
                environment=environment,
                invoked_at=invoked_at,
            )
    finally:
        if task_id is not None:
            await update_session_active_steps(task_id=task_id, active_steps=[])

    if failure is not None:
        raise failure

    completed = [result for result in results if result[0] == 0]
    for exit_code, stdout, stderr in results:
        if exit_code != 0:
            error = agent_failure_error(
                agent="review-agent", exit_code=exit_code, stdout=stdout, stderr=stderr, fallback=ReviewError
            )
            if not completed:
                raise error
            logger.warning(f"Skipping a failed review agent: {error}")

    parts = []
    for _, stdout, _ in completed:
        if not stdout:
            continue
        for line in stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.casefold() in NO_ISSUE_TOKENS_CASE:
                continue
            parts.append(stripped)

    if coderabbit_text := format_findings_for_review(findings=coderabbit_findings):
        parts.append(coderabbit_text)

    review_output = "\n\n".join(parts)

    return await summarize_findings(review_output=review_output, task_id=task_id, environment=environment)
