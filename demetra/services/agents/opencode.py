import asyncio
import json
import logging
import re
from pathlib import Path
from typing import NoReturn, overload

from sqlalchemy.exc import SQLAlchemyError

from demetra.library.constants import AGENT_FAILURE_SIGNATURES, AGENT_FAILURE_TYPE_CODES, NETWORK_ERROR_MARKERS
from demetra.library.exceptions import DemetraError, OpenCodeCLIError
from demetra.library.models import (
    AgentFailure,
    SessionEnvironment,
    SessionExport,
    SessionHistory,
    TokenUsage,
    ToolUsage,
)
from demetra.services.llm.prompt import get_prompt
from demetra.services.persistence.database import record_agent_invocation
from demetra.services.pricing import get_price, price_to_dict, resolve_provider
from demetra.services.runtime.plan_file import plan_file_instruction
from demetra.services.runtime.subprocess import run_command, run_command_to_file
from demetra.services.runtime.tui import print_message
from demetra.services.runtime.utils import non_negative_int
from demetra.settings import (
    AGENT_NETWORK_BACKOFF_BASE,
    MAX_AGENT_FAILURE_ATTEMPTS,
    MAX_AGENT_NETWORK_ATTEMPTS,
    OPENCODE,
)


logger = logging.getLogger(__name__)

PLAN_HEADER_STRING = "## Implementation Plan"
PLAN_IS_READY_STRING = "Ready to proceed to build."
PLAN_HAS_QUESTIONS = "Please check my questions above."

RESEARCH_HEADER_STRING = "## Research Report"

TEST_PLAN_HEADER_STRING = "## Test Plan"

# Credential-bearing URLs and key identifiers echoed by providers must never
# reach a Linear comment, a template or a persisted failure message.
_SENSITIVE_URL_RE = re.compile(
    r"https?://[^\s\"'<>]*?(?:[?&](?:api[_-]?key|key|token|access_token|secret|password)=|/(?:keys?|api[_-]?keys?)/)[^\s\"'<>]*",
    re.IGNORECASE,
)
_KEY_IDENTIFIER_RE = re.compile(r"\b(?:sk-or-v1-|sk-|lsv2_(?:pt|sk|pk)_|ghp_|github_pat_)[A-Za-z0-9_\-]{6,}\b")
_URL_USERINFO_RE = re.compile(r"(\bhttps?://)[^/\s:@]+:[^/\s@]+@")
_CREDENTIAL_FIELD_RE = re.compile(
    r"(?i)([\"']?(?:authorization|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"token|secret|password|passwd|credential)[\"']?\s*[:=]\s*)([\"'])([^\"']*)([\"'])",
)
_AUTHORIZATION_RE = re.compile(r"(?i)\b(bearer|basic)\s+([^\s\"'<>,;]+)")

# opencode 2.x moved `export <id>` under `session export <id>` and removed
# `run --dir`; both are handled by version-aware command construction.
OPENCODE_V2_MAJOR = 2

_VERSION_PATTERN = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_CLI_ARGS_PATTERN = re.compile(r"--[a-z][a-z-]+")

_MAJOR_VERSION_CACHE: dict[str, int | None] = {}
_STANDALONE_SUPPORT_CACHE: dict[str, bool] = {}
_CLI_VERIFIED = False


def reset_opencode_cli_state() -> None:
    """Clear the cached CLI version, flag support and the once-per-process smoke-test flag."""
    global _CLI_VERIFIED
    _MAJOR_VERSION_CACHE.clear()
    _STANDALONE_SUPPORT_CACHE.clear()
    _CLI_VERIFIED = False


def _parse_major_version(text: str | None) -> int | None:
    """Extract the major version from ``opencode --version`` output."""
    if not text:
        return None
    match = _VERSION_PATTERN.search(text)
    if match is None:
        return None
    return int(match.group(1))


def _serialize_model(model: object) -> str | None:
    """Serialize an export ``info.model`` into the ``opencode run --model`` form.

    opencode 2.x exposes the model as a ``{providerID, id, variant}`` mapping;
    1.x exposes a string. A non-default variant is appended as ``#variant``.
    """
    if isinstance(model, str):
        return model or None
    if not isinstance(model, dict):
        return None
    provider_id = model.get("providerID")
    model_id = model.get("id")
    if not provider_id or not model_id:
        return None
    serialized = f"{provider_id}/{model_id}"
    variant = model.get("variant")
    if variant and variant != "default":
        serialized = f"{serialized}#{variant}"
    return serialized


def _message_role_and_tokens(message: dict) -> tuple[object, object]:
    """Return a message's role and token mapping across opencode shapes.

    1.x nests them under ``msg["info"]``; 2.x drops the wrapper and puts
    ``type``/``tokens`` on the message itself.
    """
    info = message.get("info")
    if isinstance(info, dict):
        return info.get("role"), info.get("tokens")
    return message.get("type"), message.get("tokens")


def _parse_token_usage(tokens: object) -> TokenUsage | None:
    """Build a cumulative :class:`TokenUsage` from an ``info.tokens`` mapping."""
    if not isinstance(tokens, dict):
        return None
    input_tokens = non_negative_int(tokens.get("input"))
    output_tokens = non_negative_int(tokens.get("output"))
    reasoning_tokens = non_negative_int(tokens.get("reasoning"))
    if input_tokens is None or output_tokens is None or reasoning_tokens is None:
        return None

    usage = TokenUsage(input=input_tokens, output=output_tokens, reasoning=reasoning_tokens)
    cache = tokens.get("cache")
    if isinstance(cache, dict):
        cache_read = non_negative_int(cache.get("read"))
        cache_write = non_negative_int(cache.get("write"))
        if cache_read is not None:
            usage.cache_read = cache_read
        if cache_write is not None:
            usage.cache_write = cache_write
    return usage


def _extract_context(messages: object) -> int | None:
    """Return the context window size from the last token-bearing assistant turn.

    The snapshot is the turn's ``input + cache.read``; it is consumed as a
    gauge (never as a delta). Non-assistant entries (``user``, ``idle``,
    ``system``, ``agent-switched``) are ignored.
    """
    if not isinstance(messages, list):
        return None

    latest_input: int | None = None
    latest_cache_read = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        role, tokens = _message_role_and_tokens(message)
        if role != "assistant":
            continue
        usage = _parse_token_usage(tokens)
        if usage is None:
            continue
        if usage.input > 0 or usage.output > 0:
            latest_input = usage.input
            latest_cache_read = usage.cache_read

    if latest_input is None:
        return None
    return latest_input + latest_cache_read


def _nested_tool_calls(state: object) -> list[dict]:
    """Return the tools a code-mode ``execute`` part invoked, if any.

    opencode does not expose MCP tools as top-level tools: the model calls the
    ``execute`` code-mode tool, which records each tool it ran under
    ``state.metadata.toolCalls`` in an export (the CLI event stream nests them
    one level deeper, under ``state.metadata.metadata.toolCalls``). Both shapes
    are read so a code-mode session still reports its MCP calls.

    Args:
        state: The ``state`` mapping of a tool part.

    Returns:
        list[dict]: The nested tool call records, empty when none are present.
    """
    if not isinstance(state, dict):
        return []
    metadata = state.get("metadata")
    if not isinstance(metadata, dict):
        return []
    calls = metadata.get("toolCalls")
    if not isinstance(calls, list):
        nested = metadata.get("metadata")
        calls = nested.get("toolCalls") if isinstance(nested, dict) else None
    if not isinstance(calls, list):
        return []
    return [call for call in calls if isinstance(call, dict)]


def _count_tool_call(
    usage: dict[str, ToolUsage],
    name: str,
    status: object,
    created: object = None,
    completed: object = None,
) -> None:
    """Add one call to the per-tool counters, with duration when timed."""
    tool = usage.setdefault(name, ToolUsage(name=name))
    tool.calls += 1
    if status == "completed":
        tool.succeeded += 1
    elif status == "error":
        tool.failed += 1
    if isinstance(created, int) and isinstance(completed, int):
        tool.duration_ms += max(0, completed - created)


def _extract_tool_usage(messages: object, invoked_at: int | None = None) -> dict[str, ToolUsage]:
    """Count tool calls per tool name, optionally restricted to one invocation.

    Reads both opencode export shapes: 2.x messages carry their parts under
    ``content`` with the tool name in ``name`` and timing in ``time``; 1.x
    messages carry them under ``parts`` with the name in ``tool`` and timing in
    ``state.time``. A part created before ``invoked_at`` (epoch ms) belongs to an
    earlier invocation: a build fork copies the plan session's messages, so this
    watermark is what keeps the inherited tool calls out of the build step's
    counts. ``invoked_at=None`` counts every part, which is correct for a
    session created by the run being captured.

    Tools invoked through the code-mode ``execute`` tool are counted under their
    own names in addition to ``execute`` itself: one ``execute`` part can run
    several tools (``WI.wiki_search``, ``Demetra.list_tables``, ...) and the
    part alone would hide them. Nested calls carry no timing of their own, so
    their duration is left at zero, and they follow their part's watermark.

    Args:
        messages: The ``messages`` list from an opencode session export.
        invoked_at: Epoch milliseconds captured before the agent invocation, or
            None to count every tool part in the export.

    Returns:
        dict[str, ToolUsage]: Per-tool call counts, keyed by tool name.
    """
    if not isinstance(messages, list):
        return {}

    usage: dict[str, ToolUsage] = {}
    for message in messages:
        if not isinstance(message, dict):
            continue
        parts = message.get("content")
        if not isinstance(parts, list):
            parts = message.get("parts")
        if not isinstance(parts, list):
            continue

        for part in parts:
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            name = part.get("name") or part.get("tool")
            if not isinstance(name, str) or not name:
                continue
            state = part.get("state")
            status = state.get("status") if isinstance(state, dict) else None
            timing = part.get("time")
            if not isinstance(timing, dict) and isinstance(state, dict):
                timing = state.get("time")
            if not isinstance(timing, dict):
                timing = {}
            created = timing.get("created")
            if not isinstance(created, int):
                created = timing.get("ran")
            if not isinstance(created, int):
                created = timing.get("start")
            completed = timing.get("completed")
            if not isinstance(completed, int):
                completed = timing.get("end")

            if invoked_at is not None and (not isinstance(created, int) or created < invoked_at):
                continue

            _count_tool_call(usage=usage, name=name, status=status, created=created, completed=completed)
            for call in _nested_tool_calls(state):
                nested_name = call.get("tool")
                if isinstance(nested_name, str) and nested_name:
                    _count_tool_call(usage=usage, name=nested_name, status=call.get("status"))

    return usage


def redact_provider_text(text: str) -> str:
    """Remove credentials from provider output before it reaches a human.

    Provider stderr can echo a billing or key-management URL containing an API
    key, an Authorization header with an arbitrary Bearer/Basic credential, a
    quoted credential field, URL user information or the key itself. Only
    rendered error text passes through here, so a successful agent answer is
    never altered.

    Args:
        text: Raw provider output destined for an error message or comment.

    Returns:
        str: The same text with sensitive URLs, credentials and keys replaced.
    """
    redacted = _SENSITIVE_URL_RE.sub("[redacted-url]", text or "")
    redacted = _URL_USERINFO_RE.sub(r"\1[redacted]@", redacted)
    redacted = _CREDENTIAL_FIELD_RE.sub(r"\1\2[redacted]\4", redacted)
    redacted = _AUTHORIZATION_RE.sub(r"\1 [redacted]", redacted)
    return _KEY_IDENTIFIER_RE.sub("[redacted-key]", redacted)


def _extract_error_event(stdout: str) -> dict | None:
    """Return the ``error`` mapping of the first ``--format json`` error event."""
    for line in (stdout or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(event, dict) or event.get("type") != "error":
            continue
        error = event.get("error")
        if isinstance(error, dict):
            return error
    return None


def _extract_ndjson_error(stdout: str) -> str | None:
    """Return the ``error.message`` from a ``--format json`` NDJSON stream.

    opencode 2.x moves agent errors from stderr to a structured stdout event
    under ``--format json``; this recovers a readable message from it.
    """
    error = _extract_error_event(stdout)
    if error is None or not error.get("message"):
        return None
    return str(error["message"])


def classify_agent_error(stdout: str, stderr: str) -> AgentFailure | None:
    """Map a failed run's output onto a typed agent failure.

    Only stderr and the structured ``--format json`` error event are scanned;
    raw stdout also carries the agent's own answer. Structured ``error.type``
    and ``error.metadata.limit_source`` win over text markers, and an in-flight
    budget rejection wins over plain credit exhaustion, so a specific signature
    is never swallowed by a broader one. ``UnknownError`` is a generic fallback:
    specific text evidence (a transient network code, for example) still wins.

    Args:
        stdout: The captured stdout of the run.
        stderr: The captured stderr of the run.

    Returns:
        AgentFailure | None: The matched class and retry decision, or None when
        the output does not match a known signature.
    """
    error = _extract_error_event(stdout) or {}
    text = redact_provider_text(f"{stderr or ''}\n{_extract_ndjson_error(stdout) or ''}")
    error_type = str(error.get("type") or "")
    metadata = error.get("metadata")
    limit_source = str(metadata.get("limit_source") or "") if isinstance(metadata, dict) else ""
    retry_after_ms = non_negative_int(error.get("retryAfterMs"))

    generic_unknown = error_type == "UnknownError"
    code: str | None = None
    if limit_source.casefold().replace("-", "_").replace(" ", "_") == "in_flight":
        code = "budget_retry"
    elif error_type and not generic_unknown:
        code = AGENT_FAILURE_TYPE_CODES.get(error_type)

    for name, markers, error_class, retryable in AGENT_FAILURE_SIGNATURES:
        if code == name or (code is None and any(marker in text for marker in markers)):
            return AgentFailure(code=name, error_class=error_class, retryable=retryable, retry_after_ms=retry_after_ms)
        if generic_unknown and name == "unknown_server_error":
            return AgentFailure(code=name, error_class=error_class, retryable=retryable, retry_after_ms=retry_after_ms)
    return None


@overload
def agent_failure_error(
    agent: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    *,
    fallback: type[DemetraError],
) -> DemetraError: ...


@overload
def agent_failure_error(
    agent: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    *,
    fallback: None = None,
) -> DemetraError | None: ...


def agent_failure_error(
    agent: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    *,
    fallback: type[DemetraError] | None = None,
) -> DemetraError | None:
    """Build a ready-to-raise error for a non-zero agent exit.

    A matched signature produces a redacted typed exception carrying its code
    and retry hint; an unmatched one falls back to the caller's flat error type
    with the same wording as before, so generic paths are unchanged. ``None`` is
    returned only when no fallback was supplied, for callers that retry on their
    own (the research step).

    Args:
        agent: Agent name, e.g. ``"plan-agent"``.
        exit_code: The non-zero exit code of the run.
        stdout: The captured stdout of the run.
        stderr: The captured stderr of the run.
        fallback: Flat error type for an unclassified exit, if any.

    Returns:
        DemetraError | None: The error to raise, or None when unclassified and
        no fallback was given.
    """
    classification = classify_agent_error(stdout=stdout, stderr=stderr)
    detail = redact_provider_text(
        (stderr or "").strip() or _extract_ndjson_error(stdout) or (stdout or "").strip() or "unknown error"
    )
    if classification is not None:
        return classification.error_class(
            agent=agent,
            stderr=detail,
            code=classification.code,
            retry_after_ms=classification.retry_after_ms,
        )
    if fallback is None:
        return None
    label = agent.removesuffix("-agent").capitalize() or "Agent"
    return fallback(f"{label} agent failed (exit {exit_code}): {detail}")


def _raise_exhausted_failure(agent: str, classification: AgentFailure, stdout: str, stderr: str) -> NoReturn:
    """Raise the terminal error for a retryable class whose budget is spent."""
    detail = redact_provider_text(stderr.strip() or _extract_ndjson_error(stdout) or "")
    raise classification.error_class(
        agent=agent,
        stderr=detail,
        code=classification.code,
        retry_after_ms=classification.retry_after_ms,
    )


def format_agent_error(exit_code: int, stdout: str, stderr: str) -> str:
    """Build a readable, redacted agent-failure message from a run's streams.

    Handles both the default format (error on stderr, empty stdout) and the json
    format (structured error event on stdout, empty stderr) so operators and
    Linear comments never receive a raw NDJSON blob, a bare "unknown error" or
    an embedded credential.
    """
    stderr_text = redact_provider_text((stderr or "").strip())
    if stderr_text:
        return stderr_text

    stdout_text = (stdout or "").strip()
    if stdout_text:
        return redact_provider_text(_extract_ndjson_error(stdout_text) or stdout_text)

    return f"opencode exited with code {exit_code} without output"


def is_network_error(stdout: str, stderr: str) -> bool:
    """Return whether a run's captured output shows a transient network failure.

    Only stderr and the structured ``--format json`` error event on stdout are
    scanned: stdout also carries the agent's own answer (echoed prompts, code
    snippets, test output), so scanning it raw would treat a mere mention of an
    error code as a dropped connection. The markers are the Node/undici error
    codes and messages opencode surfaces verbatim when the connection drops
    mid-request, matched case-sensitively.

    Args:
        stdout: The captured stdout of the run.
        stderr: The captured stderr of the run.

    Returns:
        bool: True when stderr or the stdout error event carries a marker.
    """
    candidates = (stderr or "", _extract_ndjson_error(stdout) or "")
    return any(marker in text for text in candidates for marker in NETWORK_ERROR_MARKERS)


async def opencode_plan_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    session_id: str | None = None,
    plan_file: Path | None = None,
) -> tuple[int, str, str]:
    """Run the opencode plan agent with plan-output formatting rules.

    Appends instructions to avoid markdown tables, to signal readiness or
    open questions with the terminal markers, and, when a target path is
    supplied, to save the implementation plan to that file.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.
        session_id: Optional stored plan session to continue instead of
            starting a fresh one.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    task += (
        "\nIMPORTANT:"
        "\n- Do NOT use markdown tables in the implementation plan. Use lists or paragraphs instead."
        f"\n- If you have some question about implementation, just print in the end `{PLAN_HAS_QUESTIONS}`"
        f"\n- If there are no questions, just print in the end `{PLAN_IS_READY_STRING}`"
    )
    if plan_file is not None:
        task += plan_file_instruction(path=plan_file, kind="plan")

    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        session_id=session_id,
        model=environment.opencode_plan_model if environment is not None else OPENCODE["plan_model"],
        agent="plan-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_test_plan_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    plan_file: Path | None = None,
) -> tuple[int, str, str]:
    """Run the opencode test-plan agent to design acceptance tests.

    Runs from a fresh session (no ``session_id``): the test plan is derived
    from the ticket, never from the build plan's context. When a plan path is
    supplied, the instruction to save the plan there is appended after the
    prompt's instructions, outside the task block the prompt treats as data.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.
        plan_file: Optional path the agent must write the test plan to.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    prompt = await get_prompt(name="test_plan_agent", task=task)
    if plan_file is not None:
        prompt = prompt.rstrip() + plan_file_instruction(path=plan_file, kind="test_plan")
    return await run_opencode_agent(
        target_path=target_path,
        task=prompt,
        task_title=task_title,
        model=environment.opencode_test_plan_model if environment is not None else OPENCODE["test_plan_model"],
        agent="test-plan-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_build_agent(
    target_path: Path,
    task: str,
    session_id: str | None = None,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    fork: bool = False,
    stage: bool = True,
    agent: str = "build-agent",
) -> tuple[int, str, str]:
    """Run the opencode build agent, forbidding commits and pushes.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        session_id: Optional session id to continue.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.
        fork: Whether to fork the continued session before running.
        stage: When False, the agent is told to leave its changes unstaged and
            to skip the test suite, because it runs concurrently with the tests
            agent in the same worktree. The orchestrator stages the combined
            changes once both agents finish.
        agent: The build agent definition to run; ``"build-solo-agent"`` when
            no test plan exists so the fallback agent also writes the tests.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    if stage:
        task += "\nDO NOT commit or push any changes, just stage them"
    else:
        task += (
            "\nDO NOT run `git add`, `git commit` or `git push`, and do not run the test suite or lint:"
            " the tests agent is editing this worktree concurrently. Leave all changes unstaged;"
            " the orchestrator stages them after both agents finish."
        )
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        session_id=session_id,
        task_title=task_title,
        model=environment.opencode_build_model if environment is not None else OPENCODE["build_model"],
        agent=agent,
        project_id=project_id,
        environment=environment,
        fork=fork,
        retry_on_classified_failure=True,
    )


FEEDBACK_POLICY = (
    "\n\nApply only the items listed above."
    "\nDo not re-read files you already read in this session, and do not run the full test suite or the linter:"
    " Demetra reruns both after you finish."
)

BUILD_FIX_POLICY = (
    "\n\nFix the feature code so the failing tests pass."
    "\nDo not re-read files you already read in this session, and do not run the full test suite:"
    " Demetra reruns it after you finish."
    "\nChange feature code only: the tests agent owns the test files and corrects a test that is itself wrong."
)

TESTS_FIX_POLICY = (
    "\n\nThe test suite is failing. Correct a failing test only when the test itself is wrong "
    "(a wrong assertion, a wrong expected value, or a behaviour the ticket never asked for)."
    "\nThe planned tests already exist from an earlier run: apply only the items that concern test files,"
    " or change nothing and say so. Do not re-implement the test plan."
    "\nWhen the feature is wrong, leave the test alone and say so; the feature agent fixes the feature."
    "\nNever weaken, skip or delete a test just to make the suite pass."
)

TESTS_FEEDBACK_POLICY = (
    f"{FEEDBACK_POLICY}"
    "\nThe planned tests already exist from an earlier run: apply only the feedback items that concern test files,"
    " or change nothing and say so. Do not re-implement the test plan."
)


async def opencode_build_fix_agent(
    target_path: Path,
    task: str,
    session_id: str | None = None,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the build agent to fix failing tests, with the feature-edit policy.

    Reuses the ``build-agent`` (feature code) so the fix pass keeps the feature
    agent's permissions and session. The policy confines the run to feature
    code: a test that is itself wrong is corrected by the tests fix agent.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt carrying the extracted test errors.
        session_id: Optional session id to continue.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    return await opencode_build_agent(
        target_path=target_path,
        task=f"{task}{BUILD_FIX_POLICY}",
        session_id=session_id,
        task_title=task_title,
        project_id=project_id,
        environment=environment,
    )


async def opencode_tests_fix_agent(
    target_path: Path,
    task: str,
    test_plan: str | None = None,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the tests agent to correct a test that is itself wrong.

    Uses the ``tests-agent`` so the run keeps the tests agent's test-only
    permission: it can correct a wrong assertion or expected value, but the
    policy forbids weakening, skipping or deleting a test to make the suite
    pass, and forbids touching feature code.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt carrying the extracted test errors.
        test_plan: Optional test plan the tests were written from.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    context = f"{test_plan}\n\nFailing tests:\n{task}" if test_plan else f"Failing tests:\n{task}"
    return await opencode_tests_agent(
        target_path=target_path,
        task=context,
        task_title=task_title,
        project_id=project_id,
        environment=environment,
        instructions=TESTS_FIX_POLICY,
    )


async def opencode_tests_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    stage: bool = True,
    instructions: str = "",
) -> tuple[int, str, str]:
    """Run the opencode tests agent, forbidding commits and pushes.

    The run always starts a fresh session (no ``session_id``) so the tests are
    written from the test plan independently of the feature agent's context.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent, carrying the test plan.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.
        stage: When False, the agent is told to leave its changes unstaged and
            to skip the test suite, because it runs concurrently with the build
            agent in the same worktree. The orchestrator stages the combined
            changes once both agents finish.
        instructions: Orchestrator policy appended after the rendered prompt,
            outside the task block the prompt treats as untrusted data.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    prompt = await get_prompt(name="tests_agent", task=task)
    prompt += instructions
    if stage:
        prompt += "\nDO NOT commit or push any changes, just stage them"
    else:
        prompt += (
            "\nDO NOT run `git add`, `git commit` or `git push`, and do not run the test suite or lint:"
            " the build agent is editing this worktree concurrently. Leave all changes unstaged;"
            " the orchestrator stages them after both agents finish."
        )
    return await run_opencode_agent(
        target_path=target_path,
        task=prompt,
        task_title=task_title,
        model=environment.opencode_tests_model if environment is not None else OPENCODE["tests_model"],
        agent="tests-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_review_agent(
    target_path: Path,
    model: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode review agent with the review prompt.

    Args:
        target_path: Directory to run the agent in.
        model: The model to use for the review.
        task_title: Optional unique session title so each review run's session
            can be attributed (one row per round and model).
        project_id: Optional project id used for OS env opt-in tokens.
        environment: The resolved session environment forwarded to the subprocess,
            including the derived LangSmith tracing vars.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    task = await get_prompt(name="review_agent")
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=model,
        agent="review-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_validate_agent(
    target_path: Path,
    build_plan: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode validate agent with the validate prompt and build plan.

    The entire build plan is appended to the validate prompt and delivered via
    stdin, so no plan step is dropped for length.

    Args:
        target_path: Directory to run the agent in.
        build_plan: The finalized build plan to check coverage against.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    task = await get_prompt(name="validate_agent")
    task += f"\n\nBuild Plan:\n{build_plan}"
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=environment.opencode_validate_model if environment is not None else OPENCODE["validate_model"],
        agent="validate-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_review_fixes_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode build-agent with the fix-review-findings skill.

    Feeds unresolved review threads via the task prompt and stages changes only
    (no commit/push), mirroring :func:`opencode_build_agent`.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt including unresolved review thread details.
        task_title: Optional unique session title used to attribute the run.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    task = f"Use the fix-review-findings skill to address all unresolved review findings.\n\n{task}"
    task += "\nDO NOT commit or push any changes, just stage them"
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=environment.opencode_build_model if environment is not None else OPENCODE["build_model"],
        agent="build-agent",
        project_id=project_id,
        environment=environment,
    )


async def opencode_merge_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode merge agent to resolve merge conflicts.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional unique session title used to attribute the run.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=environment.opencode_build_model if environment is not None else OPENCODE["build_model"],
        agent="merge-agent",
        project_id=project_id,
        environment=environment,
    )


async def opencode_rebase_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode rebase agent to resolve rebase conflicts.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional unique session title used to attribute the run.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=environment.opencode_build_model if environment is not None else OPENCODE["build_model"],
        agent="rebase-agent",
        project_id=project_id,
        environment=environment,
    )


async def opencode_resolve_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, str, str]:
    """Run the opencode resolve agent to answer open plan questions.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    return await run_opencode_agent(
        target_path=target_path,
        task=task,
        task_title=task_title,
        model=environment.opencode_resolve_model if environment is not None else OPENCODE["resolve_model"],
        agent="resolve-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_research_agent(
    target_path: Path,
    task: str,
    task_title: str | None = None,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    plan_file: Path | None = None,
) -> tuple[int, str, str]:
    """Run the opencode research agent to validate a ticket against wiki and web.

    Renders the task into the research prompt before delegating to the
    ``research-agent``. When a report path is supplied, the instruction to save
    the report there is appended after the prompt's instructions, outside the
    task block the prompt treats as untrusted data.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        task_title: Optional session title.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer overriding the model.
        plan_file: Optional path the agent must write the report to.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    prompt = await get_prompt(name="research_agent", task=task)
    if plan_file is not None:
        prompt = prompt.rstrip() + plan_file_instruction(path=plan_file, kind="research")
    return await run_opencode_agent(
        target_path=target_path,
        task=prompt,
        task_title=task_title,
        model=environment.opencode_research_model if environment is not None else OPENCODE["research_model"],
        agent="research-agent",
        project_id=project_id,
        environment=environment,
        retry_on_classified_failure=True,
    )


async def opencode_supports_standalone(target_path: Path, environment: SessionEnvironment | None = None) -> bool:
    """Return whether ``opencode run`` advertises the ``--standalone`` flag.

    Support is read from ``run --help`` rather than inferred from a version
    number, so it stays correct across releases. A successful probe is cached
    per CLI path; a failed probe (non-zero exit or an ``OSError`` starting the
    subprocess) is not cached and reports no support, so the flag is omitted
    instead of risking an unknown-option failure.

    Args:
        target_path: Directory to run the help probe in.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        bool: True when ``run --help`` lists ``--standalone``.
    """
    path = str(OPENCODE["path"])
    if path in _STANDALONE_SUPPORT_CACHE:
        return _STANDALONE_SUPPORT_CACHE[path]

    try:
        exit_code, stdout, stderr = await run_command(
            command=[path, "run", "--help"], target_path=target_path, disable_stdio=True, environment=environment
        )
    except OSError:
        logger.exception("Failed to probe opencode run --help for --standalone support")
        return False
    if exit_code != 0:
        return False

    supported = "--standalone" in set(_CLI_ARGS_PATTERN.findall(f"{stdout}\n{stderr}"))
    _STANDALONE_SUPPORT_CACHE[path] = supported
    return supported


async def run_opencode_agent(
    target_path: Path,
    task: str,
    model: str,
    agent: str,
    session_id: str | None = None,
    task_title: str | None = None,
    disable_stdio: bool = False,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
    fork: bool = False,
    retry_on_classified_failure: bool = False,
) -> tuple[int, str, str]:
    """Run an opencode agent with the given model, task and session options.

    The task prompt is delivered to the ``opencode run`` message slot via stdin,
    so arbitrarily long prompts (e.g. full build plans) reach the agent intact
    instead of being truncated to fit a command-line argument.

    ``--standalone`` is passed only when ``run --help`` lists it (see
    :func:`opencode_supports_standalone`), so older CLIs are not broken by an
    unknown option.

    The working directory is set through the subprocess ``cwd`` rather than
    ``--dir``: opencode 2.x removed the flag (the directory became a root
    positional), while the subprocess cwd is equivalent on both versions.

    Args:
        target_path: Directory to run the agent in.
        task: The task prompt for the agent.
        model: The model to use.
        agent: The agent name, e.g. ``"plan-agent"``.
        session_id: Optional session id to continue; an empty id is treated
            as absent, so no ``--session`` or ``--fork`` is passed.
        task_title: Optional session title.
        disable_stdio: Whether to suppress live subprocess output.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: Optional resolved env layer forwarding LangSmith tracing
            vars and the platform API key to the agent subprocess.
        fork: Whether to fork the continued session before running. Requires
            ``session_id``; used once for the build phase so later iterations
            resume the fork instead of re-forking the plan session.
        retry_on_classified_failure: Whether to retry a run whose output matches a
            retryable failure class (transient network errors, rate limits and
            in-flight budget rejections), backing off exponentially between
            attempts. Network retries and other classified retries have
            separate budgets. A retry resumes the session the failed attempt
            created (or forked), so partial work continues instead of being
            repeated in a fresh session.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.

    Raises:
        AgentFailureError: When a retryable failure class exhausts its budget.
    """
    session_id = session_id or None
    network_retries = 0
    failure_retries = 0
    resumed_session_id: str | None = None
    attempt = 0
    standalone = await opencode_supports_standalone(target_path=target_path, environment=environment)
    while True:
        continued_session_id = resumed_session_id if resumed_session_id is not None else session_id
        command = [str(OPENCODE["path"]), "run"]
        if standalone:
            command.append("--standalone")
        command.extend(["--model", model, "--agent", agent])
        if continued_session_id:
            command.extend(["--session", continued_session_id])
            if fork and attempt == 0:
                command.append("--fork")
        if task_title is not None and (attempt == 0 or continued_session_id is None):
            command.extend(["--title", task_title])

        exit_code, stdout, stderr = await run_command(
            command=command,
            target_path=target_path,
            disable_stdio=disable_stdio,
            environment=environment,
            input_text=task,
            project_id=project_id,
            forward_tracing=True,
        )
        classification = classify_agent_error(stdout=stdout, stderr=stderr) if exit_code != 0 else None
        if not retry_on_classified_failure or classification is None or not classification.retryable:
            return exit_code, stdout, stderr

        is_network = classification.code == "network_error"
        used_retries = network_retries if is_network else failure_retries
        max_retries = MAX_AGENT_NETWORK_ATTEMPTS if is_network else MAX_AGENT_FAILURE_ATTEMPTS
        if used_retries + 1 >= max_retries:
            _raise_exhausted_failure(agent=agent, classification=classification, stdout=stdout, stderr=stderr)

        if resumed_session_id is None and task_title is not None and (fork or session_id is None):
            try:
                resumed_session_id = await get_opencode_session_id(
                    target_path=target_path,
                    task_title=task_title,
                    environment=environment,
                    include_forks=fork,
                    forks_only=fork,
                )
            except (OSError, ValueError, KeyError):
                logger.exception("Failed to resolve the session to resume for %s", task_title)

        if fork and resumed_session_id is None:
            print_message(
                f"Agent {agent} could not locate its forked session; not retrying against the parent session",
                style="warning",
            )
            _raise_exhausted_failure(agent=agent, classification=classification, stdout=stdout, stderr=stderr)

        if is_network:
            network_retries += 1
        else:
            failure_retries += 1
        backoff = AGENT_NETWORK_BACKOFF_BASE * 2**used_retries
        provider_delay = classification.retry_after_ms / 1000 if classification.retry_after_ms is not None else 0.0
        delay = max(backoff, provider_delay)
        kind = "network error" if is_network else classification.code
        print_message(
            f"Agent {agent} hit a retryable {kind} (attempt {used_retries + 1}/{max_retries}); retrying in {delay:g}s",
            style="warning",
        )
        await asyncio.sleep(delay)
        attempt += 1


async def get_opencode_sessions(
    target_path: Path, environment: SessionEnvironment | None = None
) -> list[dict[str, str]]:
    """List opencode sessions as JSON records.

    Args:
        target_path: Directory to run the opencode CLI in.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        list[dict[str, str]]: The parsed session list, or an empty list when
            the CLI output is empty, malformed or not a list.
    """
    command = [str(OPENCODE["path"]), "session", "list", "--format", "json"]
    exit_code, result, stderr = await run_command(
        command=command, target_path=target_path, disable_stdio=True, environment=environment
    )
    try:
        sessions = json.loads(result)
    except (json.JSONDecodeError, ValueError):
        logger.error(
            "opencode session list returned malformed JSON (exit %s): %s",
            exit_code,
            format_agent_error(exit_code=exit_code, stdout=result, stderr=stderr),
        )
        return []
    if not isinstance(sessions, list):
        logger.error("opencode session list returned an unusable shape (exit %s)", exit_code)
        return []
    return sessions


async def get_opencode_session_id(
    target_path: Path,
    task_title: str,
    environment: SessionEnvironment | None = None,
    *,
    include_forks: bool = False,
    forks_only: bool = False,
) -> str | None:
    """Find the opencode session id for a task title, preferring matching directory.

    Sessions are matched by title; among matches the newest one for the same
    working directory wins, with the newest overall session as a fallback. When
    ``include_forks`` is set, sessions whose title carries the ``(fork #N)``
    suffix opencode appends on ``--fork`` also match the base title, which is the
    only way to locate a fork in default output format. When ``forks_only`` is
    set, the base session that was forked is never matched, so a retry can never
    resume the parent session it was meant to leave untouched.

    Args:
        target_path: Directory to run the opencode CLI in.
        task_title: The task title to match sessions on.
        environment: The resolved session environment forwarded to the subprocess.
        include_forks: Whether ``"<title> (fork #N)"`` sessions match too.
        forks_only: Whether only ``"<title> (fork #N)"`` sessions match.

    Returns:
        str | None: The session id, or None when no matching session exists.
    """
    sessions = await get_opencode_sessions(target_path=target_path, environment=environment)

    def matches_title(session: dict[str, str]) -> bool:
        title = session.get("title", "")
        is_fork = title.startswith(f"{task_title} (fork")
        if forks_only:
            return is_fork
        if title == task_title:
            return True
        return include_forks and is_fork

    filtered_sessions = [session for session in sessions if matches_title(session)]
    if not filtered_sessions:
        print_message("Session not found", style="info")

    fallback_session_id = None
    target_directory = str(target_path).rstrip("/")
    for session in sorted(filtered_sessions, key=lambda x: x["updated"], reverse=True):
        if not fallback_session_id:
            fallback_session_id = session["id"]

        session_directory = session.get("directory", "").rstrip("/")
        if session_directory == target_directory:
            return session["id"]

    if fallback_session_id:
        print_message("Worktree mistmatch, using fallback session id", style="error")
    return fallback_session_id


async def capture_agent_session(
    *,
    task_id: str | None,
    step: str,
    target_path: Path,
    task_title: str | None = None,
    session_id: str | None = None,
    forked: bool = False,
    is_primary: bool = False,
    environment: SessionEnvironment | None = None,
    invoked_at: int | None = None,
) -> SessionHistory | None:
    """Attribute one agent invocation's exact token and tool deltas to a step.

    Resolves the session id the run used or created (a continued session keeps
    its id; a fresh or forked run is located by its unique title), reads the
    session's cumulative usage through a file-backed export, and records the
    invocation delta plus per-tool call counts created since ``invoked_at``.
    Failures are logged and swallowed so usage accounting can never fail a
    workflow.

    Args:
        task_id: The Linear task identifier, or None to skip recording.
        step: The workflow step name.
        target_path: Directory the agent ran in.
        task_title: The unique session title used for the run.
        session_id: The continued session id, when one was passed to the run.
        forked: Whether the run forked ``session_id`` (so the session id changed).
        is_primary: Whether the resolved session becomes the task's primary.
        environment: The resolved session environment forwarded to the subprocess.
        invoked_at: Epoch milliseconds captured immediately before the agent
            invocation. Tool calls older than it (a fork's copied parent
            messages, or an earlier build iteration) are not attributed here.

    Returns:
        SessionHistory | None: The persisted invocation record, or None when
            no session could be attributed or persistence failed.
    """
    if not task_id:
        return None

    try:
        resolved = session_id
        if not resolved or forked:
            if not task_title:
                return None
            resolved = await get_opencode_session_id(
                target_path=target_path,
                task_title=task_title,
                environment=environment,
                include_forks=forked,
            )
        if not resolved:
            return None

        export = await get_opencode_session_export(
            target_path=target_path, session_id=resolved, environment=environment, invoked_at=invoked_at
        )
        model = export.model if export is not None else None
        cost = export.cost if export is not None else None
        price = None
        if export is not None and model is not None:
            provider = resolve_provider(model=model)
            if provider is not None and provider != "opencode":
                price = await get_price(model=model)
        history = await record_agent_invocation(
            task_id=task_id,
            step=step,
            session_id=resolved,
            usage=export.tokens if export is not None else None,
            agent=export.agent if export is not None else None,
            model=model,
            cost=cost,
            price=price_to_dict(price) if price is not None else None,
            rate_card=price,
            outcome=export.outcome if export is not None else None,
            fork_of=session_id if forked else None,
            is_primary=is_primary,
            tool_usage=export.tool_usage if export is not None else None,
        )
        if history is not None and history.tool_usage:
            summary = ", ".join(
                f"{usage.name}: {usage.calls}"
                for usage in sorted(history.tool_usage, key=lambda usage: (-usage.calls, usage.name))
            )
            print_message(f"{step} tool usage: {summary}", style="info")
        return history
    except (SQLAlchemyError, OSError, ValueError, KeyError):
        logger.exception("Failed to capture agent session for %s (%s)", task_id, step)
        return None


async def get_opencode_major_version(target_path: Path, environment: SessionEnvironment | None = None) -> int | None:
    """Return the major version of the configured opencode CLI, cached per path.

    Args:
        target_path: Directory to run the version probe in.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        int | None: The major version (e.g. ``1`` or ``2``), or None when the
            version cannot be determined.
    """
    path = str(OPENCODE["path"])
    if path in _MAJOR_VERSION_CACHE:
        return _MAJOR_VERSION_CACHE[path]

    exit_code, stdout, stderr = await run_command(
        command=[path, "--version"], target_path=target_path, disable_stdio=True, environment=environment
    )
    major = _parse_major_version(stdout) if exit_code == 0 else None
    if major is None:
        major = _parse_major_version(stderr)

    _MAJOR_VERSION_CACHE[path] = major
    return major


def _export_command(major: int, session_id: str) -> list[str]:
    """Build the version-appropriate ``export`` command for a session."""
    if major >= OPENCODE_V2_MAJOR:
        return [str(OPENCODE["path"]), "session", "export", session_id]
    return [str(OPENCODE["path"]), "export", session_id]


async def get_opencode_session_export(
    target_path: Path,
    session_id: str,
    environment: SessionEnvironment | None = None,
    invoked_at: int | None = None,
) -> SessionExport | None:
    """Read a session's cumulative usage and attribution via a file-backed export.

    The export is written to a temp file (never a pipe: ``session export``
    truncates to a 64KB multiple when stdout is a pipe) and parsed once. When
    the CLI major version is unknown both the 1.x and 2.x command forms are
    attempted so a failed version probe cannot silently disable accounting. A
    failed export is logged at error level so a broken CLI is distinguishable
    from a session with no tokens.

    Args:
        target_path: Directory to run the opencode CLI in.
        session_id: The opencode session id.
        environment: The resolved session environment forwarded to the subprocess.
        invoked_at: Epoch milliseconds captured before the agent invocation, used
            to exclude tool calls inherited from an earlier invocation.

    Returns:
        SessionExport | None: The cumulative usage, or None when the export
            fails or the JSON shape is unusable.
    """
    major = await get_opencode_major_version(target_path=target_path, environment=environment)
    attempts = (
        [_export_command(major, session_id)]
        if major is not None
        else [
            _export_command(OPENCODE_V2_MAJOR, session_id),
            _export_command(1, session_id),
        ]
    )

    for command in attempts:
        exit_code, result, stderr = await run_command_to_file(
            command=command, target_path=target_path, disable_stdio=True, environment=environment
        )
        if exit_code != 0:
            logger.error(
                "opencode export failed (exit %s) for session %s via %s: %s",
                exit_code,
                session_id,
                " ".join(command[1:]),
                format_agent_error(exit_code=exit_code, stdout=result, stderr=stderr),
            )
            continue

        try:
            data = json.loads(result)
        except (json.JSONDecodeError, ValueError):
            logger.error("opencode export returned malformed JSON for session %s", session_id)
            continue

        export = _build_session_export(data, invoked_at=invoked_at)
        if export is not None:
            return export
        logger.error("opencode export returned an unusable shape for session %s", session_id)

    return None


def _build_session_export(data: object, invoked_at: int | None = None) -> SessionExport | None:
    """Build a :class:`SessionExport` from a parsed opencode export payload."""
    if not isinstance(data, dict):
        return None

    info = data.get("info")
    if not isinstance(info, dict):
        return None

    usage = _parse_token_usage(info.get("tokens"))
    if usage is None:
        return None

    usage.context = _extract_context(data.get("messages"))

    cost = info.get("cost")
    outcome = info.get("outcome")
    agent = info.get("agent")
    return SessionExport(
        tokens=usage,
        agent=str(agent) if isinstance(agent, str) and agent else None,
        model=_serialize_model(info.get("model")),
        cost=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
        outcome=str(outcome) if isinstance(outcome, str) and outcome else None,
        tool_usage=_extract_tool_usage(data.get("messages"), invoked_at=invoked_at),
    )


async def get_opencode_session_tokens(
    target_path: Path, session_id: str, environment: SessionEnvironment | None = None
) -> TokenUsage | None:
    """Read the cumulative token usage of an opencode session via export.

    Args:
        target_path: Directory to run the opencode CLI in.
        session_id: The opencode session id.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        TokenUsage | None: The cumulative usage (with the context snapshot), or
            None when the export fails or the JSON is malformed.
    """
    export = await get_opencode_session_export(target_path=target_path, session_id=session_id, environment=environment)
    return export.tokens if export is not None else None


async def get_opencode_session_length(
    target_path: Path, session_id: str, environment: SessionEnvironment | None = None
) -> int | None:
    """Return the total token count used by an opencode session.

    Args:
        target_path: Directory to run the opencode CLI in.
        session_id: The opencode session id.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        int | None: The total token count, or None when unavailable.
    """
    usage = await get_opencode_session_tokens(target_path=target_path, session_id=session_id, environment=environment)
    return usage.total if usage is not None else None


async def opencode_supports_compaction(target_path: Path, environment: SessionEnvironment | None = None) -> bool:
    """Return whether the CLI exposes a command to compact a session.

    opencode 1.x runs slash commands through ``run --command``. opencode 2.x
    removed ``--command`` from ``run``, so there is no CLI compaction path and
    the fork-once build design becomes the only context bound.
    """
    major = await get_opencode_major_version(target_path=target_path, environment=environment)
    return major is None or major < OPENCODE_V2_MAJOR


async def opencode_compact_session(
    target_path: Path, session_id: str, environment: SessionEnvironment | None = None
) -> tuple[int, str, str]:
    """Compact an opencode session through ``run --command compact``.

    ``/compact`` must be invoked as a command, not as the message positional:
    passed as a message it is delivered to the agent as a prompt, which burns a
    full-context turn without shrinking anything. On opencode 2.x there is no
    ``run --command`` and this returns a non-zero exit arbitrarily so callers
    surface the unsupported path instead of a silent no-op.

    Args:
        target_path: Directory to run the opencode CLI in.
        session_id: The opencode session id to compact.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the run.
    """
    if not await opencode_supports_compaction(target_path=target_path, environment=environment):
        return (1, "", "compaction is not supported by this opencode version (no 'run --command')")

    command = [str(OPENCODE["path"]), "run", "--session", session_id, "--command", "compact"]
    return await run_command(command=command, target_path=target_path, disable_stdio=False, environment=environment)


async def verify_opencode_cli(target_path: Path, environment: SessionEnvironment | None = None) -> str:
    """Assert once per process that the opencode CLI matches Demetra's assumptions.

    Logs the resolved version and verifies that ``run`` still accepts every flag
    Demetra passes and that the export subcommand exists, so the next silent CLI
    break fails at deploy time rather than during token accounting.

    Args:
        target_path: Directory to run the CLI probes in.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        str: The version string reported by ``opencode --version``.

    Raises:
        OpenCodeCLIError: When ``--version``, ``run --help`` or the export
            subcommand is missing or malformed.
    """
    global _CLI_VERIFIED
    if _CLI_VERIFIED:
        return ""

    path = str(OPENCODE["path"])
    exit_code, stdout, stderr = await run_command(
        command=[path, "--version"], target_path=target_path, disable_stdio=True, environment=environment
    )
    version = (stdout or stderr).strip()
    if exit_code != 0 or not version:
        raise OpenCodeCLIError(f"opencode --version failed (exit {exit_code}): {stderr.strip() or 'no output'}")
    print_message(f"opencode version: {version}", style="info")

    major = _parse_major_version(version)
    run_exit, run_help, run_stderr = await run_command(
        command=[path, "run", "--help"], target_path=target_path, disable_stdio=True, environment=environment
    )
    if run_exit != 0:
        raise OpenCodeCLIError(f"opencode run --help failed (exit {run_exit}): {run_stderr.strip() or 'no output'}")

    supported_flags = set(_CLI_ARGS_PATTERN.findall(run_help))
    required_flags = {"--model", "--agent", "--session", "--fork", "--title"}
    missing = sorted(flag for flag in required_flags if flag not in supported_flags)
    if missing:
        raise OpenCodeCLIError(f"opencode run is missing flags Demetra passes: {', '.join(missing)}")

    if major is not None and major >= OPENCODE_V2_MAJOR:
        export_probe = [path, "session", "export", "--help"]
    else:
        export_probe = [path, "export", "--help"]
    export_exit, _, _ = await run_command(
        command=export_probe, target_path=target_path, disable_stdio=True, environment=environment
    )
    if export_exit != 0:
        raise OpenCodeCLIError(f"opencode export is unavailable (exit {export_exit})")

    _MAJOR_VERSION_CACHE[path] = major
    _CLI_VERIFIED = True
    return version
