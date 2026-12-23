import re
from dataclasses import dataclass, field

from demetra.library.exceptions import LintError
from demetra.library.models import SessionEnvironment
from demetra.services.llm.openrouter import ERRORS_OUTPUT_MAX_CHARS, ErrorSource, extract_errors
from demetra.services.runtime.tui import print_message


MAX_ERROR_ENTRIES = 30
MAX_ERROR_DETAIL_CHARS = 300

# Ruff's concise format is one ``path:line:col: CODE message`` line per
# violation. The path may contain spaces and a syntax error is reported with
# the ``invalid-syntax`` code, so only the location and the message shape are
# required: a diagnostic whose code the report does not spell out is still a
# diagnostic the repair agent has to see.
RUFF_LINE_RE = re.compile(r"^\S.*?:\d+:\d+: \S.*$")
PYTEST_SUMMARY_RE = re.compile(r"^(FAILED|ERROR) (.+)$")
PYTEST_SUMMARY_HEADER_RE = re.compile(r"^=+ short test summary info =+$")
PYTEST_FAILURES_HEADER_RE = re.compile(r"^=+ FAILURES =+$")
PYTEST_ERRORS_HEADER_RE = re.compile(r"^=+ ERRORS =+$")
PYTEST_BLOCK_HEADER_RE = re.compile(r"^_{3,} (?:ERROR at (?:setup|teardown) of |(ERROR collecting) )?(.+?) _{3,}$")
PYTEST_LOCATION_RE = re.compile(r"^(\S+\.py):(\d+): ")
PYTEST_EXCEPTION_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Failure|Failed|Exit|Interrupt)\b")


@dataclass
class _PytestBlock:
    """One short-traceback block of a pytest report."""

    name: str
    is_collection: bool
    kind: str = "failed"
    files: list[str] = field(default_factory=list)
    location: str | None = None
    details: list[str] = field(default_factory=list)
    used: bool = False


def _limit_entries(entries: list[str]) -> list[str]:
    """Deduplicate entries in order and cap their count.

    Args:
        entries: The extracted entries.

    Returns:
        list[str]: The unique entries, with a trailing note when some were omitted.
    """
    unique = list(dict.fromkeys(entries))
    if len(unique) <= MAX_ERROR_ENTRIES:
        return unique
    omitted = len(unique) - MAX_ERROR_ENTRIES
    return [*unique[:MAX_ERROR_ENTRIES], f"{omitted} more errors omitted; fix these and rerun to see them."]


def parse_ruff_errors(output: str) -> list[str]:
    """Extract the violations from a ruff concise report without an LLM.

    Every diagnostic line is kept, including the forms a strict code pattern
    rejects (a path with spaces, the ``invalid-syntax`` code), so a report
    never loses a diagnostic to a partial parse.

    Args:
        output: The raw ``ruff check --output-format=concise`` output.

    Returns:
        list[str]: One ``path:line:col: CODE message`` entry per violation, or
            an empty list when the output holds no recognizable violation.
    """
    return _limit_entries(entries=[line.strip() for line in output.splitlines() if RUFF_LINE_RE.match(line.strip())])


def _pytest_blocks(lines: list[str]) -> list[_PytestBlock]:
    """Split a pytest short-traceback report into per-test blocks, in report order.

    Args:
        lines: The report lines.

    Returns:
        list[_PytestBlock]: One block per failing test or collection error.
    """
    blocks: list[_PytestBlock] = []
    current: _PytestBlock | None = None
    section = "failed"
    for line in lines:
        stripped = line.strip()
        if PYTEST_FAILURES_HEADER_RE.match(stripped):
            section = "failed"
            current = None
            continue
        if PYTEST_ERRORS_HEADER_RE.match(stripped):
            section = "error"
            current = None
            continue
        header = PYTEST_BLOCK_HEADER_RE.match(stripped)
        if header:
            is_error = bool(header.group(1)) or section == "error"
            current = _PytestBlock(
                name=header.group(2),
                is_collection=bool(header.group(1)),
                kind="error" if is_error else "failed",
            )
            blocks.append(current)
            continue
        if line.startswith("="):
            current = None
            continue
        if current is None:
            continue
        if line.startswith("E "):
            current.details.append(line[1:].strip())
        elif found := PYTEST_LOCATION_RE.match(line):
            current.files.append(found.group(1))
            current.location = f"{found.group(1)}:{found.group(2)}"
    return blocks


def _normalize_block_name(name: str) -> str:
    """Turn a block header name into node-id form, leaving parameter ids untouched.

    Pytest joins class and function with a dot in the header and with ``::`` in
    the node id; only the part before the first ``[`` is a dotted path.

    Args:
        name: The header name, e.g. ``TestA.test_b[1.5]``.

    Returns:
        str: The name with ``::`` separators, e.g. ``TestA::test_b[1.5]``.
    """
    head, bracket, tail = name.partition("[")
    return f"{head.replace('.', '::')}{bracket}{tail}"


def _match_block(blocks: list[_PytestBlock], test_id: str, kind: str) -> _PytestBlock | None:
    """Pick the unused block that belongs to a summary node id.

    Blocks sharing a function name across modules are told apart by the file of
    their first traceback frame, then by report order. A test whose assertion
    failed and whose teardown also errored has two blocks for the same node id,
    and the report prints the teardown one first: the kind of the summary line
    selects the block it is about.

    Args:
        blocks: The report's blocks.
        test_id: The node id from a ``FAILED``/``ERROR`` summary line.
        kind: The result the summary line reports, ``failed`` or ``error``.

    Returns:
        _PytestBlock | None: The matching block, marked used, or None.
    """
    path = test_id.split("::", 1)[0]
    candidates = []
    for block in blocks:
        if block.used:
            continue
        if block.is_collection:
            matches = test_id == block.name or test_id.endswith(f"/{block.name}")
        else:
            name = _normalize_block_name(name=block.name)
            matches = test_id == name or test_id.endswith(f"::{name}")
        if matches:
            candidates.append(block)
    if not candidates:
        return None
    chosen = (
        next((block for block in candidates if block.kind == kind and block.files and block.files[0] == path), None)
        or next((block for block in candidates if block.kind == kind), None)
        or next((block for block in candidates if block.files and block.files[0] == path), None)
        or candidates[0]
    )
    chosen.used = True
    return chosen


def _pytest_summary_lines(lines: list[str]) -> list[str]:
    """Return the report lines that hold the short test summary.

    Pytest prints the captured output of a test before the summary, so a
    captured line can look like a summary entry and its number can push the
    real failure out of the entry limit. A captured report can hold a
    summary header of its own, so the last header wins: the report's own
    summary is the last one it prints.

    Args:
        lines: The report lines.

    Returns:
        list[str]: The lines to read the summary entries from.
    """
    summary_start = None
    for index, line in enumerate(lines):
        if PYTEST_SUMMARY_HEADER_RE.match(line.strip()):
            summary_start = index + 1
    if summary_start is None:
        return lines
    return lines[summary_start:]


def _split_summary_entry(entry: str) -> tuple[str, str]:
    """Split a short-summary entry into its node id and its message.

    Pytest writes the node id and only then appends the message after a
    `` - `` separator. A parameter id may hold a `` - `` of its own, so the
    separator is read outside the parameter brackets only.

    Args:
        entry: The summary entry without its status.

    Returns:
        tuple[str, str]: The node id and the message, which is empty when the
            entry carries none.
    """
    depth = 0
    for index, char in enumerate(entry):
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        elif depth == 0 and entry.startswith(" - ", index):
            return entry[:index], entry[index + 3 :]
    return entry, ""


def _block_detail(details: list[str]) -> str:
    """Join a block's lines into one detail within the character budget.

    The exception message is the actionable part of the block: pytest prints
    it first for a test failure and last for a collection error, and the
    summary line of a collection error carries no message of its own. It is
    kept first, so a truncated detail still names the exception.

    Args:
        details: The block's lines.

    Returns:
        str: The detail, at most ``MAX_ERROR_DETAIL_CHARS`` characters.
    """
    index = next((i for i, line in enumerate(details) if PYTEST_EXCEPTION_RE.match(line)), None)
    if index is None:
        return " ".join(details)[:MAX_ERROR_DETAIL_CHARS]
    parts = [details[index], *details[:index], *details[index + 1 :]]
    return " ".join(parts)[:MAX_ERROR_DETAIL_CHARS]


def parse_pytest_errors(output: str) -> list[str]:
    """Extract the failing tests from a pytest report without an LLM.

    Reads the ``FAILED``/``ERROR`` short-summary lines for the test ids and, when
    the matching short-traceback block is present, adds its failing location and
    error detail, because the summary line is truncated to the terminal width.
    Only the short-summary section is read for the entries: the captured output
    a test printed before it can look like a failure line.

    Args:
        output: The raw pytest output of a run with ``--tb=short``.

    Returns:
        list[str]: One entry per failing test, or an empty list when the output
            holds no recognizable failure.
    """
    lines = output.splitlines()
    blocks = _pytest_blocks(lines=lines)
    entries: list[str] = []
    for line in _pytest_summary_lines(lines=lines):
        summary = PYTEST_SUMMARY_RE.match(line.strip())
        if not summary:
            continue
        status = summary.group(1)
        test_id, message = _split_summary_entry(entry=summary.group(2))
        block = _match_block(blocks=blocks, test_id=test_id, kind="error" if status == "ERROR" else "failed")
        location = block.location if block is not None else None
        detail = _block_detail(details=block.details) if block is not None and block.details else message
        entry = f"{test_id} - {detail[:MAX_ERROR_DETAIL_CHARS]}" if detail else test_id
        entries.append(f"{entry} (at {location})" if location else entry)
    return _limit_entries(entries=entries)


async def extract_build_errors(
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
