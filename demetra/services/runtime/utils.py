import asyncio
import ipaddress
import logging
import math
import os
import re
import sys
from collections.abc import AsyncIterator, Callable
from logging import Formatter, LogRecord
from pathlib import Path
from typing import TYPE_CHECKING, overload
from urllib.parse import urlsplit

from demetra.library.exceptions import SettingsError, StreamLineLimitError
from demetra.library.types import CockieSamesite


if TYPE_CHECKING:
    from demetra.library.models import SessionEnvironment

EnvGetter = Callable[[str], str | None]

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")

STREAM_READ_CHUNK = 64 * 1024


def ansi_strip(text: str) -> str:
    """Remove ANSI escape sequences from a string.

    Args:
        text: The text to clean.

    Returns:
        str: The text without ANSI escape codes.
    """
    return ANSI_ESCAPE_RE.sub("", text)


class AnsiStrippingFilter(logging.Filter):
    def filter(self, record: LogRecord) -> bool:
        """Strip ANSI escape codes from log records before they are emitted.

        Args:
            record: The log record to filter.

        Returns:
            bool: Always True; the record is always allowed through.
        """
        record.msg = ansi_strip(record.msg)
        return True


stream_logger = logging.getLogger("demetra.services.subprocess_stream")
stream_logger.propagate = False

logger = logging.getLogger(__name__)


NO_ISSUE_TOKENS = {
    "silent",
    "no output",
    "(no output)",
    "no issues found.",
    "no issues found",
    "no clear, high-severity issues found.",
    "no output - no critical or error-level issues found.",
    "no critical or error-level issues found.",
    "lgtm",
    "looks good.",
    "looks good",
    "all good.",
    "all good",
    "nothing to report.",
    "nothing to report",
    "no_findings",
    "no findings",
    "plan fully covered",
    "plan_fully_covered",
    "none",
    "none.",
    "no errors found",
    "no errors found.",
    "all tests pass",
    "all tests pass.",
    "all tests passed",
    "all tests passed.",
    "ready to proceed",
    "ready to proceed.",
    "ready to proceed to build",
    "ready to proceed to build.",
}

NO_ISSUE_TOKENS_CASE = {t.casefold() for t in NO_ISSUE_TOKENS}


async def iter_stream_lines(
    stream: asyncio.StreamReader, chunk_size: int = STREAM_READ_CHUNK, line_limit: int | None = None
) -> AsyncIterator[bytes]:
    """Yield the newline-terminated lines of a stream within a pending-line budget.

    ``StreamReader.readline()`` raises ``ValueError`` once a single line grows
    past the reader's buffer limit, which drops the whole payload of a caller
    that reads one oversized line (e.g. a large GitHub notifications array
    emitted as one compact JSON line). Reading fixed-size chunks and splitting
    on newlines removes that ceiling: a line of any length is buffered and
    yielded whole, as long as it stays within ``line_limit``. Each yielded line
    keeps its trailing newline, and a final line without one is still yielded,
    matching ``readline``'s behaviour.

    The budget is separate from ``chunk_size`` on purpose: the chunk size only
    bounds each read, while the budget bounds the bytes buffered between two
    newlines. A child that writes without ever emitting a newline is stopped by
    the budget instead of growing the supervising process's memory until its
    timeout.

    Args:
        stream: The stream reader to consume.
        chunk_size: The number of bytes requested per read; bounds each read,
            not the length of a line.
        line_limit: The most bytes a single line may buffer before the stream
            is abandoned; defaults to ``SUBPROCESS_LINE_LIMIT``.

    Yields:
        bytes: The next line, including its trailing newline when present.

    Raises:
        StreamLineLimitError: When one line buffers past ``line_limit``.
    """
    from demetra.settings import SUBPROCESS_LINE_LIMIT

    limit = SUBPROCESS_LINE_LIMIT if line_limit is None else line_limit
    fragments: list[bytes] = []
    buffered = 0
    while chunk := await stream.read(chunk_size):
        start = 0
        while (index := chunk.find(b"\n", start)) != -1:
            fragments.append(chunk[start : index + 1])
            yield b"".join(fragments)
            fragments.clear()
            buffered = 0
            start = index + 1
        if start < len(chunk):
            buffered += len(chunk) - start
            if buffered > limit:
                raise StreamLineLimitError(f"Stream line exceeded the {limit} byte budget")
            fragments.append(chunk[start:])
    if fragments:
        yield b"".join(fragments)


async def live_stream(
    stream: asyncio.StreamReader,
    result: list[str] | None = None,
    disable_stdio: bool = False,
    line_limit: int | None = None,
) -> None:
    """Stream lines from a subprocess stream until EOF.

    Lines are ANSI-stripped, optionally collected and optionally echoed to
    stdout and the stream logger.

    Args:
        stream: The stream reader to consume.
        result: Optional list to append decoded lines to.
        disable_stdio: Whether to suppress live output to stdout.
        line_limit: The most bytes a single line may buffer before the stream
            is abandoned; defaults to ``SUBPROCESS_LINE_LIMIT``.
    """
    async for line in iter_stream_lines(stream=stream, line_limit=line_limit):
        decoded = ansi_strip(line.decode())
        if result is not None:
            result.append(decoded)

        if not disable_stdio:
            sys.stdout.write(decoded)
            sys.stdout.flush()
            stream_logger.info(decoded.rstrip())


async def log_stream(stream: asyncio.StreamReader, logger_callable: Callable, line_limit: int | None = None) -> None:
    """Forward lines from a subprocess stream to a logging callable.

    Args:
        stream: The stream reader to consume.
        logger_callable: The callable invoked with each decoded line.
        line_limit: The most bytes a single line may buffer before the stream
            is abandoned; defaults to ``SUBPROCESS_LINE_LIMIT``.
    """
    async for line in iter_stream_lines(stream=stream, line_limit=line_limit):
        logger_callable(line.decode())


async def is_package_installed(
    target_path: Path, package_name: str, environment: SessionEnvironment | None = None
) -> bool:
    """Check whether a package is installed in the project's environment.

    Args:
        target_path: Directory of the project whose environment to query.
        package_name: The package name to look for.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        bool: True when the package appears in the dependency tree.
    """
    from demetra.services.runtime.subprocess import run_command
    from demetra.settings import UV

    _, result, _ = await run_command(
        command=[str(UV["path"]), "tree", "--quiet", "--package", package_name],
        target_path=target_path,
        disable_stdio=True,
        environment=environment,
    )
    return result != ""


async def setup_session_logging(task_id: str) -> None:
    """Route logging for a workflow session into its own log file.

    Installs a file handler for the session's log path on the root and stream
    loggers, replacing the previous root file handler to avoid duplication.

    Args:
        task_id: The task identifier used to name the session log file.
    """
    from demetra.settings import LOG_DIR, LOGGING

    session_dir = LOG_DIR if LOG_DIR.name == "sessions" else LOG_DIR / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    session_log_path = session_dir / f"{task_id}.log"

    root_logger = logging.getLogger()
    file_config = LOGGING["handlers"]["file"]
    root_file_handler = next((h for h in root_logger.handlers if isinstance(h, logging.FileHandler)), None)

    if Path(file_config["filename"]).resolve() == session_log_path.resolve():
        # Root already writes to the session log — adding another handler would
        # duplicate every propagated record. Reuse it for the stream logger.
        if root_file_handler is not None:
            stream_logger.addHandler(root_file_handler)
        return

    formatter_config = LOGGING["formatters"][file_config["formatter"]]
    file_handler = logging.FileHandler(session_log_path)
    file_handler.setLevel(file_config["level"])
    file_handler.setFormatter(Formatter(fmt=formatter_config["format"], datefmt=formatter_config["datefmt"]))
    file_handler.addFilter(AnsiStrippingFilter())

    if root_file_handler is not None:
        root_file_handler.close()
        root_logger.removeHandler(root_file_handler)
    root_logger.addHandler(file_handler)
    stream_logger.addHandler(file_handler)
    file_config["filename"] = str(session_log_path)


def non_negative_int(value: object) -> int | None:
    """Coerce a value to a non-negative int, or None when unsuitable.

    Rejects booleans, non-ints and negative values.

    Args:
        value: The value to coerce.

    Returns:
        int | None: The non-negative int, or None.
    """
    if isinstance(value, bool):
        return None
    if not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def get_cookie_samesite(is_cockie_secure: bool) -> CockieSamesite:
    """Resolve the cookie SameSite value from the environment.

    Validates the ``COOKIE_SAMESITE`` setting and enforces that ``none``
    requires secure cookies.

    Returns:
        CockieSamesite: ``"lax"``, ``"strict"`` or ``"none"``, defaulting to
            ``"lax"`` for unknown values.

    Raises:
        SettingsError: When ``none`` is requested without secure cookies.
    """
    value = os.environ.get("COOKIE_SAMESITE", "lax").lower()
    if value not in {"lax", "strict", "none"}:
        return "lax"
    if value == "none" and not is_cockie_secure:
        raise SettingsError("COOKIE_SAMESITE=none requires COOKIE_SECURE=true")
    return value


def env_get_int(name: str, default: int) -> int:
    """Read a nonnegative integer from the environment, falling back on invalid values.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset, not an int,
            or negative.

    Returns:
        int: The parsed value, or the default.

    Raises:
        ValueError: When the default is negative.
    """
    if default < 0:
        raise ValueError(f"{name} default must be nonnegative")
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value >= 0 else default


def env_get_float(name: str, default: float) -> float:
    """Read a nonnegative float from the environment, falling back on invalid values.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset, not a float,
            negative, or non-finite.

    Returns:
        float: The parsed value, or the default.

    Raises:
        ValueError: When the default is negative.
    """
    if default < 0:
        raise ValueError(f"{name} default must be nonnegative")
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def env_get_bool_from(getter: EnvGetter, name: str, default: bool) -> bool:
    """Read a boolean through an arbitrary getter, falling back on invalid values.

    Accepts ``true``/``false``, ``1``/``0``, ``yes``/``no`` and ``on``/``off``
    (case-insensitive, surrounding whitespace ignored). An empty value counts as
    unset, which keeps layer resolvers — where an empty string means "not
    configured" — from warning on every read.

    Args:
        getter: Callable resolving a variable name to its raw value or None.
        name: The environment variable name.
        default: The fallback value when the variable is unset or invalid.

    Returns:
        bool: The parsed value, or the default.
    """
    BOOL_TRUE_VALUES: frozenset[str] = frozenset({"true", "1", "yes", "on"})
    BOOL_FALSE_VALUES: frozenset[str] = frozenset({"false", "0", "no", "off"})

    value = getter(name)
    if value is None or not value.strip():
        return default

    normalized = value.strip().lower()
    if normalized in BOOL_TRUE_VALUES:
        return True

    if normalized in BOOL_FALSE_VALUES:
        return False

    logger.warning(
        "env_get_bool(%s) ignoring invalid value %r, falling back to %s",
        name,
        value,
        default,
    )
    return default


def env_get_bool(name: str, default: bool) -> bool:
    """Read a string boolean from the environment, falling back on invalid values.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset or invalid.

    Returns:
        bool: The parsed value, or the default.
    """
    return env_get_bool_from(getter=os.environ.get, name=name, default=default)


def env_get_list(name: str, default: list) -> list:
    """Read a string and split into list, falling back on invalid values.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset.

    Returns:
        list: The parsed value, or the default.
    """
    value = os.environ.get(name)
    if value is None:
        return default
    list_value = value.split(",")
    return [x.strip() for x in list_value if x.strip()]


@overload
def env_get_str(name: str, default: str) -> str: ...


@overload
def env_get_str(name: str, default: None) -> str | None: ...


@overload
def env_get_str_from(getter: EnvGetter, name: str, default: str) -> str: ...


@overload
def env_get_str_from(getter: EnvGetter, name: str, default: None) -> str | None: ...


def env_get_str_from(getter: EnvGetter, name: str, default: str | None) -> str | None:
    """Read a string through an arbitrary getter, falling back on the default.

    Args:
        getter: Callable resolving a variable name to its raw value or None.
        name: The environment variable name.
        default: The fallback value when the variable is unset.

    Returns:
        str | None: The value, or the default.
    """
    value = getter(name)
    if value is None:
        return default
    return value


def env_get_str(name: str, default: str | None) -> str | None:
    """Read a string from the environment, falling back on the default.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset.

    Returns:
        str | None: The value, or the default.
    """
    return env_get_str_from(getter=os.environ.get, name=name, default=default)


@overload
def env_get_path(name: str, default: Path) -> Path: ...


@overload
def env_get_path(name: str, default: None) -> Path | None: ...


def env_get_path(name: str, default: Path | None) -> Path | None:
    """Read a path from the environment, falling back on the default.

    Args:
        name: The environment variable name.
        default: The fallback value when the variable is unset.

    Returns:
        Path | None: The value, or the default.
    """
    value = os.environ.get(name)
    if not value or value.strip() == "":
        return default
    return Path(value).resolve()


OS_ENV_OPTIN_PATTERN = re.compile(r"(?P<project_id>[^=]+)=(?P<keys>[^;]*)")


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_host(hostname: str) -> bool:
    """Check whether a hostname points at a loopback address.

    Covers localhost, the canonical IPv4/IPv6 loopback addresses and the
    whole 127.0.0.0/8 range.

    Args:
        hostname: The hostname to check.

    Returns:
        bool: True when the hostname is loopback.
    """
    if hostname in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def validate_llm_base_url(url: str | None) -> str:
    """Validate an LLM base URL before it is used to construct a client.

    The URL is sent together with the API key on every request, so it must
    be a well-formed HTTP(S) endpoint without embedded credentials. Remote
    endpoints must use HTTPS; HTTP is only allowed for loopback endpoints.

    Args:
        url: The base URL to validate.

    Returns:
        str: The trimmed URL when valid.

    Raises:
        SettingsError: When the URL is blank, malformed, carries embedded
            credentials, or uses HTTP for a non-loopback endpoint.
    """
    if not url or not url.strip():
        raise SettingsError("OPENROUTER_BASE_URL must not be blank")
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise SettingsError("OPENROUTER_BASE_URL must be an http(s) URL")
    if not parsed.hostname:
        raise SettingsError("OPENROUTER_BASE_URL must include a hostname")
    if parsed.username or parsed.password:
        raise SettingsError("OPENROUTER_BASE_URL must not contain credentials")
    if parsed.scheme == "http" and not is_loopback_host(parsed.hostname):
        raise SettingsError("OPENROUTER_BASE_URL with http scheme is only allowed for loopback endpoints")
    return url.strip()


def parse_os_env_project_optins(raw: str | None) -> dict[str, list[str]]:
    """Parse the ``OS_ENV_PROJECT_OPTINS`` env var into a project opt-in registry.

    The value is a semicolon-separated list of ``PROJECT_ID=KEY1,KEY2`` pairs,
    e.g. ``project-a=GITHUB_TOKEN,GITHUB_ACTIONS;project-b=AWS_PROFILE``.

    Args:
        raw: The raw env var value, or None.

    Returns:
        dict[str, list[str]]: Mapping of project id to the list of extra OS
            env keys that may be forwarded for that project.
    """
    if not raw:
        return {}
    optins: dict[str, list[str]] = {}
    for part in raw.split(";"):
        match = OS_ENV_OPTIN_PATTERN.fullmatch(part.strip())
        if not match:
            continue
        project_id = match.group("project_id").strip()
        keys = [key.strip() for key in match.group("keys").split(",") if key.strip()]
        if project_id and keys:
            optins[project_id] = keys
    return optins
