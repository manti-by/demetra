import json
import logging
from pathlib import Path

from demetra.library.models import SessionEnvironment, resolve_environment
from demetra.library.types import CodeRabbitFinding
from demetra.services.runtime.subprocess import run_command
from demetra.settings import CODERABBIT


logger = logging.getLogger(name=__name__)


def parse_agent_output(stdout: str) -> list[CodeRabbitFinding]:
    """Parse the NDJSON stream emitted by ``coderabbit review --agent``.

    Each stdout line is one JSON event; only ``type == "finding"`` events are
    collected. A line that is not valid JSON is skipped rather than raising, so
    one malformed event never discards the findings around it. Findings are not
    filtered by severity: every finding is returned and the shared review
    summarizer decides what to act on.

    Args:
        stdout: The raw agent-mode output.

    Returns:
        list[CodeRabbitFinding]: The parsed findings, in stream order.
    """
    findings: list[CodeRabbitFinding] = []
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") != "finding":
            continue

        start_line = event.get("startLine")
        end_line = event.get("endLine")
        findings.append(
            CodeRabbitFinding(
                severity=str(event.get("severity") or ""),
                file_name=str(event.get("fileName") or ""),
                start_line=start_line if isinstance(start_line, int) else None,
                end_line=end_line if isinstance(end_line, int) else None,
                title=str(event.get("title") or ""),
                instructions=str(event.get("codegenInstructions") or event.get("comment") or ""),
            )
        )
    return findings


def format_findings_for_review(findings: list[CodeRabbitFinding]) -> str:
    """Render CodeRabbit findings as raw review text for the shared summarizer.

    Mirrors the block shape the comments workflow hands to the same LLM
    summarizer: a location header followed by the indented finding body.

    Args:
        findings: The parsed CodeRabbit findings.

    Returns:
        str: The formatted findings, or an empty string when there are none.
    """
    lines: list[str] = []
    for index, finding in enumerate(findings, 1):
        header = f"Finding {index}"
        if file_name := finding["file_name"]:
            header += f" — {file_name}"
            if start_line := finding["start_line"]:
                header += f":{start_line}"
        if severity := finding["severity"]:
            header += f" [{severity}]"
        lines.append(header)
        if title := finding["title"]:
            lines.append(f"  {title}")
        if instructions := finding["instructions"]:
            lines.append(f"  {instructions}")
    return "\n".join(lines).strip()


async def coderabbit_review_agent(
    target_path: Path,
    project_id: str | None = None,
    environment: SessionEnvironment | None = None,
) -> tuple[int, list[CodeRabbitFinding], str]:
    """Run a CodeRabbit review over the uncommitted changes in a directory.

    Args:
        target_path: Directory to run the review in.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, list[CodeRabbitFinding], str]: Exit code, parsed findings and
            stderr of the review run.
    """
    return await run_coderabbit_agent(target_path=target_path, project_id=project_id, environment=environment)


async def run_coderabbit_review(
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
        logger.warning(msg=f"CodeRabbit review could not run: {e}")
        return 1, [], str(e)


async def run_coderabbit_agent(
    target_path: Path, project_id: str | None = None, environment: SessionEnvironment | None = None
) -> tuple[int, list[CodeRabbitFinding], str]:
    """Invoke the CodeRabbit CLI in agent mode and parse its NDJSON findings.

    Authenticates with the inline ``--api-key`` flag when a key resolves through
    the environment layers, so no credential is written to the CLI's on-disk
    storage. The key is only ever an argv element and is never logged.

    Args:
        target_path: Directory to run the review in.
        project_id: Optional project id used for OS env opt-in tokens.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, list[CodeRabbitFinding], str]: Exit code, parsed findings and
            stderr of the review run.
    """
    command = [str(CODERABBIT["path"]), "review", "--agent", "--uncommitted", "--include-untracked"]
    resolved = resolve_environment(environment=environment)
    api_key = resolved.coderabbit_api_key
    if api_key:
        command.extend(["--api-key", api_key])
        region = resolved.coderabbit_region
        if region == "eu":
            command.extend(["--region", region])

    exit_code, stdout, stderr = await run_command(
        command=command,
        target_path=target_path,
        environment=environment,
        project_id=project_id,
    )
    return exit_code, parse_agent_output(stdout), stderr
