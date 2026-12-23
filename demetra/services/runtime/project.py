import logging
import os
import re
import secrets
import shutil
import tempfile
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from slugify import slugify
from sqlalchemy import text

from demetra.library.models import Project
from demetra.services.persistence.database import get_connection
from demetra.services.runtime.constants import PG_RESERVED_WORDS
from demetra.services.runtime.subprocess import run_command
from demetra.settings import DATABASE, GIT, UV, WORKTREE_PATH


logger = logging.getLogger(__name__)


def quote_ident(ident: str) -> str:
    """Quote an identifier for use in PostgreSQL DDL statements.

    PostgreSQL does not support bind parameters for identifiers (DDL objects
    like roles, databases), so identifiers must be safely quoted inline.

    Args:
        ident: The identifier to quote.

    Returns:
        str: The double-quoted identifier with internal quotes escaped.
    """
    return '"' + ident.replace('"', '""') + '"'


def quote_literal(value: str) -> str:
    """Escape a string literal for inline use in PostgreSQL statements.

    Args:
        value: The string value to escape.

    Returns:
        str: The single-quoted literal with quotes doubled.
    """
    return "'" + value.replace("'", "''") + "'"


GITHUB_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
GITHUB_HOSTS = {"github.com", "www.github.com"}


def get_project_name(project: dict[str, Any]) -> str:
    """Generate a stable slug name for a project from its repository and id.

    Args:
        project: The project row as a dict.

    Returns:
        str: The slugified project name with underscores.
    """
    return slugify(f"{project['repository_name']}-{project['id'][:8]}").replace("-", "_")


def parse_github_url(url: str) -> tuple[str, str] | None:
    """Parse a GitHub repository URL into owner and repo names.

    Supports HTTPS, SSH and plain github.com path formats.

    Args:
        url: The repository URL to parse.

    Returns:
        tuple[str, str] | None: The owner and repository name, or None when
            the URL is not a recognized GitHub URL.

    Raises:
        ValueError: When a recognized GitHub URL has an unsafe segment.
    """
    patterns = [
        r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$",
        r"git@github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$",
    ]

    for pattern in patterns:
        match = re.match(pattern, url)
        if match:
            owner, repo = match.group(1), match.group(2).replace(".git", "")
            if not GITHUB_SEGMENT_PATTERN.match(owner):
                raise ValueError(f"Invalid GitHub owner segment: {owner}")
            if not GITHUB_SEGMENT_PATTERN.match(repo):
                raise ValueError(f"Invalid GitHub repository segment: {repo}")
            return owner, repo

    parsed = urlparse(url)
    if parsed.hostname in GITHUB_HOSTS:
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 2:
            owner, repo = parts[0], parts[1].replace(".git", "")
            if not GITHUB_SEGMENT_PATTERN.match(owner):
                raise ValueError(f"Invalid GitHub owner segment: {owner}")
            if not GITHUB_SEGMENT_PATTERN.match(repo):
                raise ValueError(f"Invalid GitHub repository segment: {repo}")
            return owner, repo

    return None


async def setup_project_directory(project: dict[str, Any]) -> Path:
    """Clone the project repository into the worktree directory if needed.

    Returns the existing path when the checkout already exists.

    Args:
        project: The project row as a dict.

    Returns:
        Path: The local checkout path.

    Raises:
        ValueError: When the resolved path escapes the worktree root.
    """
    project_name = get_project_name(project=project)
    project_path = WORKTREE_PATH / project["repository_owner"] / project_name

    resolved_base = WORKTREE_PATH.resolve()
    resolved_path = project_path.resolve()
    if not str(resolved_path).startswith(str(resolved_base) + "/"):
        raise ValueError(f"Path traversal detected: {project_path} is outside {WORKTREE_PATH}")

    project_path.parent.mkdir(parents=True, exist_ok=True)

    if project_path.exists():
        logger.info(f"Project directory already exists: {project_path}")
        return project_path

    logger.info(f"Cloning repository {project['repository_url']} to {project_path}")
    await run_command(
        command=[str(GIT["path"]), "clone", project["repository_url"], str(project_path)],
        target_path=project_path.parent,
        project_id=project["id"],
    )

    return project_path


async def setup_project_venv(project: Project) -> Path:
    """Bootstrap a per-project UV virtualenv inside the project checkout.

    Creates ``<local_path>/.venv`` with ``uv venv --seed`` on first use and
    reuses it on subsequent runs. The venv path is exposed to subprocesses by
    setting ``VIRTUAL_ENV`` and ``UV_PROJECT_ENVIRONMENT`` on the cached
    project environment, which the OS env allowlist forwards.

    Args:
        project: The project to set up the venv for.

    Returns:
        Path: The venv directory.

    Raises:
        RuntimeError: When the local path is missing or the venv bootstrap fails.
    """
    if not project.local_path:
        raise RuntimeError("Project local path is not set")

    local_path = Path(project.local_path)
    venv_path = local_path / ".venv"

    if not venv_path.exists():
        logger.info(f"Bootstrapping UV venv for {project.name} at {venv_path}")
        exit_code, _, stderr = await run_command(
            command=[str(UV["path"]), "venv", "--seed", str(venv_path)],
            target_path=local_path,
            project_id=project.id,
        )
        if exit_code != 0:
            # A failed bootstrap may leave a partial .venv behind; remove it so
            # the next run retries instead of treating the broken venv as valid.
            shutil.rmtree(venv_path, ignore_errors=True)
            raise RuntimeError(f"Failed to create UV venv at {venv_path}: {stderr.strip() or 'unknown error'}")

    env = dict(project.environment)
    env["VIRTUAL_ENV"] = str(venv_path)
    env["UV_PROJECT_ENVIRONMENT"] = str(venv_path)
    env["UV_PATH"] = str(UV["path"])
    # Prepend the venv bin directory to PATH so bare commands such as
    # ``python`` resolve executables from the project venv instead of the host.
    venv_bin = venv_path / "bin"
    current_path = env.get("PATH") or os.environ.get("PATH", "")
    env["PATH"] = f"{venv_bin}:{current_path}" if current_path else str(venv_bin)
    project.environment = env
    return venv_path


async def create_postgres_role_and_database(project: dict[str, Any]) -> tuple[str, str, str]:
    """Provision a PostgreSQL role and database for a project.

    Creates the role and database only when they do not already exist; the
    role is granted to the configured DB user.

    Args:
        project: The project row as a dict.

    Returns:
        tuple[str, str, str]: The database name, role name and password.

    Raises:
        ValueError: When the generated name conflicts with a reserved word or
            does not start with a letter.
    """
    project_name = get_project_name(project=project)
    if project_name.lower() in PG_RESERVED_WORDS:
        raise ValueError("Generated database name conflicts with PostgreSQL reserved word")
    if not project_name[0].isalpha():
        raise ValueError(f"Invalid generated database name: {project_name}")

    role_name = db_name = project_name
    password = secrets.token_urlsafe(24)
    q_role = quote_ident(ident=role_name)
    q_password = quote_literal(value=password)

    async with get_connection() as connection:
        result = await connection.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
            {"role_name": role_name},
        )
        if result.fetchone():
            await connection.execute(
                text(f"ALTER ROLE {q_role} WITH PASSWORD {q_password}"),
            )
        else:
            await connection.execute(
                text(f"CREATE ROLE {q_role} WITH LOGIN PASSWORD {q_password} CREATEDB"),
            )
            logger.info(f"Created role: {role_name}")
        await connection.commit()

    async with get_connection() as connection:
        result = await connection.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
            {"db_name": db_name},
        )
        if not result.fetchone():
            q_user = quote_ident(ident=DATABASE["user"])
            q_db = quote_ident(ident=db_name)
            await connection.execute(
                text(f"GRANT {q_role} TO {q_user}"),
            )
            await connection.execute(
                text(f"CREATE DATABASE {q_db} OWNER {q_role}"),
            )
            logger.info(f"Created database: {db_name}")
        await connection.commit()

    return db_name, role_name, password


async def setup_project(project: dict[str, Any]) -> dict:
    """Provision all resources needed for a project to run.

    Clones the repository and creates the PostgreSQL role and database.

    Args:
        project: The project row as a dict.

    Returns:
        dict: The local path and database credentials.
    """
    local_path = await setup_project_directory(project=project)
    db_name, db_user, db_password = await create_postgres_role_and_database(project=project)
    return {"local_path": str(local_path), "db_name": db_name, "db_user": db_user, "db_password": db_password}


async def cleanup_project_resources(project: dict[str, Any]) -> None:
    """Drop the project's database, role and local checkout.

    Failures are logged but do not propagate so cleanup can continue.

    Args:
        project: The project row as a dict.
    """
    project_name = get_project_name(project=project)
    role_name = db_name = project_name

    try:
        async with get_connection() as connection:
            result = await connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": db_name},
            )
            if result.fetchone():
                q_db = quote_ident(ident=db_name)
                await connection.execute(text(f"DROP DATABASE IF EXISTS {q_db}"))
                logger.info(f"Dropped database: {db_name}")
            await connection.commit()

        async with get_connection() as connection:
            result = await connection.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
                {"role_name": role_name},
            )
            if result.fetchone():
                q_role = quote_ident(ident=role_name)
                await connection.execute(text(f"DROP ROLE IF EXISTS {q_role}"))
                logger.info(f"Dropped role: {role_name}")
            await connection.commit()

    except Exception as e:
        logger.exception(f"Failed to cleanup PostgreSQL resources: {e}", e)

    try:
        project_path = WORKTREE_PATH / project["repository_owner"] / project_name
        resolved_base = WORKTREE_PATH.resolve()
        resolved_path = project_path.resolve()
        if str(resolved_path).startswith(str(resolved_base) + "/") and project_path.exists():
            shutil.rmtree(project_path)
            logger.info(f"Removed project directory: {project_path}")

    except Exception as e:
        logger.exception(f"Failed to cleanup project directory: {e}")


# Matches MAJOR.MINOR.PATCH with optional PEP 440 pre-release / build suffix.
PROJECT_VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)(.*)$")

# Cargo versions reject a trailing numeric component such as 1.2.3.4.
CARGO_VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)((?!\.\d).*)$")

MANIFEST_VERSION_SECTIONS: tuple[tuple[str, re.Pattern[str], tuple[tuple[str, ...], ...]], ...] = (
    ("pyproject.toml", PROJECT_VERSION_PATTERN, (("project",),)),
    ("Cargo.toml", CARGO_VERSION_PATTERN, (("package",), ("workspace", "package"))),
)

BumpRecord = tuple[tuple[str, ...], str, str]

_TOML_VERSION_ASSIGNMENT_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>"
    r'"(?:[^"\\\n]|\\.)*"|'
    r"'[^'\n]*'|"
    r"[A-Za-z0-9_-]+)"
    r"(?P<separator>[ \t]*=[ \t]*)(?P<quote>[\"'])(?P<value>[^\"'\n]*)(?P=quote)"
    r"(?P<rest>[^\r\n]*)(?P<newline>\r?\n?)$"
)


def bump_project_version(
    target_path: Path, is_major: bool = False, is_minor: bool = False, is_patch: bool = True
) -> str | None:
    """Bump the manifest version in pyproject.toml or Cargo.toml and write it back.

    A feature/bugfix workflow bumps the patch version by default; the major
    version is preserved and bumped manually only. ``pyproject.toml``
    ``[project]`` and ``Cargo.toml`` ``[package]`` and ``[workspace.package]``
    are each bumped from their own current version when present. Every
    manifest is rewritten atomically via a temp file; a missing, unreadable or
    versionless manifest is logged and skipped instead of raised. An existing
    ``Cargo.lock`` is refreshed when a ``Cargo.toml`` version is bumped.

    Args:
        target_path: Directory containing the manifest files.
        is_major: Bump the major component.
        is_minor: Bump the minor component.
        is_patch: Bump the patch component.

    Returns:
        str | None: The first new version string, or None when no manifest
            declared a bumpable version.
    """
    new_version: str | None = None
    for file_name, version_pattern, section_paths in MANIFEST_VERSION_SECTIONS:
        manifest_file = target_path / file_name
        if not manifest_file.is_file():
            continue
        bumped = _bump_manifest_versions(
            manifest_file=manifest_file,
            section_paths=section_paths,
            version_pattern=version_pattern,
            is_major=is_major,
            is_minor=is_minor,
            is_patch=is_patch,
        )
        for _section_path, _, bumped_version in bumped:
            logger.info(msg=f"Bumped {file_name} version to {bumped_version}")
            if new_version is None:
                new_version = bumped_version
        if file_name == "Cargo.toml" and bumped:
            _refresh_cargo_lock(cargo_file=manifest_file, bumps=bumped)
    if new_version is None:
        logger.warning(msg=f"No supported version manifest was bumped in {target_path}")
    return new_version


def _next_version(
    current_version: str,
    is_major: bool,
    is_minor: bool,
    is_patch: bool,
    pattern: re.Pattern[str] = PROJECT_VERSION_PATTERN,
) -> str | None:
    """Increment one version axis, preserving the components below it and any suffix.

    Args:
        current_version: The version declared in the manifest.
        is_major: Bump the major component.
        is_minor: Bump the minor component.
        is_patch: Bump the patch component.
        pattern: The version pattern accepted for the manifest format.

    Returns:
        str | None: The new version string, or None when the current version
            does not start with MAJOR.MINOR.PATCH.
    """
    match = pattern.match(current_version)
    if not match:
        logger.warning(msg=f"Invalid version format: {current_version!r}")
        return None

    major = int(match.group(1))
    if is_major:
        is_minor = is_patch = False
        major += 1

    minor = int(match.group(2))
    if is_minor:
        is_patch = False
        minor += 1

    patch = int(match.group(3))
    if is_patch:
        patch += 1

    suffix = match.group(4)
    return f"{major}.{minor}.{patch}{suffix}"


def _bump_manifest_versions(
    manifest_file: Path,
    section_paths: tuple[tuple[str, ...], ...],
    version_pattern: re.Pattern[str],
    is_major: bool,
    is_minor: bool,
    is_patch: bool,
) -> list[BumpRecord]:
    """Bump the version declared in each present section of one manifest.

    Args:
        manifest_file: The manifest to rewrite, e.g. ``pyproject.toml``.
        section_paths: TOML section paths that may declare the version, e.g.
            ``(("package",), ("workspace", "package"))``.
        version_pattern: The version pattern accepted for the manifest format.
        is_major: Bump the major component.
        is_minor: Bump the minor component.
        is_patch: Bump the patch component.

    Returns:
        list[BumpRecord]: The section path, previous version and new version
            for each bumped section; empty when the manifest could not be read
            or declared no bumpable version.
    """
    try:
        content = manifest_file.read_text(encoding="utf-8")
        data = tomllib.loads(content)
    except FileNotFoundError:
        logger.warning(msg=f"The configuration file was not found at {manifest_file.parent}")
        return []
    except PermissionError:
        logger.warning(msg=f"You do not have permission to read {manifest_file.name}")
        return []
    except tomllib.TOMLDecodeError as e:
        logger.warning(msg=f"Invalid TOML syntax in {manifest_file.name} - {e}")
        return []
    except UnicodeDecodeError as e:
        logger.warning(msg=f"Cannot decode {manifest_file.name} as UTF-8 - {e}")
        return []

    lines = content.splitlines(keepends=True)
    replacements: list[tuple[int, str]] = []
    bumps: list[BumpRecord] = []

    for section_path in section_paths:
        section: Any = data
        for key in section_path:
            section = section.get(key) if isinstance(section, dict) else None
        if not isinstance(section, dict):
            continue

        header = f"[{'.'.join(section_path)}]"
        current_version = section.get("version")
        if not isinstance(current_version, str):
            logger.warning(msg=f"Version not found in {header} section of {manifest_file.name}")
            continue

        new_version = _next_version(
            current_version=current_version,
            is_major=is_major,
            is_minor=is_minor,
            is_patch=is_patch,
            pattern=version_pattern,
        )
        if new_version is None:
            continue

        section_start = _find_section_start(lines=lines, target=section_path)
        if section_start is None:
            logger.warning(msg=f"{header} section not found in {manifest_file.name}")
            continue

        section_end = _find_next_section_start(lines=lines, start=section_start + 1)
        if section_end is None:
            section_end = len(lines)

        version_line = _find_version_assignment(lines=lines, start=section_start + 1, end=section_end)
        match = _match_version_assignment(lines[version_line]) if version_line is not None else None
        if version_line is None or match is None or _decode_assignment_value(match=match) != current_version:
            logger.warning(msg=f"Version field not found in {header} section of {manifest_file.name}")
            continue

        replacements.append((version_line, _replace_assignment_value(match=match, new_version=new_version)))
        bumps.append((section_path, current_version, new_version))

    if not bumps:
        return []

    for line_index, new_line in sorted(replacements, key=lambda item: item[0], reverse=True):
        lines[line_index] = new_line

    updated_content = "".join(lines)
    try:
        updated_data = tomllib.loads(updated_content)
    except tomllib.TOMLDecodeError as e:
        logger.warning(msg=f"Bumped manifest has invalid TOML in {manifest_file.name} - {e}")
        return []

    for section_path, _, new_version in bumps:
        section: Any = updated_data
        for key in section_path:
            section = section.get(key) if isinstance(section, dict) else None
        if not isinstance(section, dict) or section.get("version") != new_version:
            logger.warning(
                msg=f"Version field was not rewritten in [{'.'.join(section_path)}] section of {manifest_file.name}"
            )
            return []

    _atomic_write_text(path=manifest_file, content=updated_content)
    return bumps


def _refresh_cargo_lock(cargo_file: Path, bumps: list[BumpRecord]) -> None:
    """Refresh local package versions in an existing ``Cargo.lock``.

    Args:
        cargo_file: The bumped ``Cargo.toml`` path.
        bumps: The section bumps applied to the manifest.
    """
    lock_file = cargo_file.with_name("Cargo.lock")
    if not lock_file.is_file():
        return

    try:
        lock_content = lock_file.read_text(encoding="utf-8")
        tomllib.loads(lock_content)
        cargo_data = tomllib.loads(cargo_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        logger.warning(msg=f"Failed to prepare Cargo.lock refresh - {e}")
        return

    named_updates: dict[str, tuple[str, str]] = {}
    workspace_updates: list[tuple[str, str]] = []
    for section_path, old_version, new_version in bumps:
        if section_path == ("package",):
            package = cargo_data.get("package")
            name = package.get("name") if isinstance(package, dict) else None
            if isinstance(name, str):
                named_updates[name] = (old_version, new_version)
        elif section_path == ("workspace", "package"):
            workspace_updates.append((old_version, new_version))

    if not named_updates and not workspace_updates:
        return

    lines = lock_content.splitlines(keepends=True)
    replacements: list[tuple[int, str]] = []
    expected_versions: set[tuple[str, str]] = set()
    identity_updates: list[tuple[str, str, str]] = []
    headers = _iter_section_headers(lines=lines)
    for header_index, (line_index, (is_array, path)) in enumerate(headers):
        if not is_array or path != ("package",):
            continue
        block_end = headers[header_index + 1][0] if header_index + 1 < len(headers) else len(lines)
        try:
            block_data = tomllib.loads("".join(lines[line_index:block_end]))
        except tomllib.TOMLDecodeError:
            continue
        package_entries = block_data.get("package")
        if not isinstance(package_entries, list) or len(package_entries) != 1:
            continue
        package = package_entries[0]
        if not isinstance(package, dict) or "source" in package:
            continue
        name = package.get("name")
        current_version = package.get("version")
        if not isinstance(name, str) or not isinstance(current_version, str):
            continue
        candidates: set[str] = set()
        if name in named_updates and current_version == named_updates[name][0]:
            candidates.add(named_updates[name][1])
        candidates.update(candidate for old_version, candidate in workspace_updates if current_version == old_version)
        if len(candidates) != 1:
            continue
        new_version = candidates.pop()

        version_line = _find_version_assignment(lines=lines, start=line_index + 1, end=block_end)
        match = _match_version_assignment(lines[version_line]) if version_line is not None else None
        if version_line is None or match is None or _decode_assignment_value(match=match) != current_version:
            logger.warning(msg=f"Version field not found for Cargo.lock package {name}")
            return

        replacements.append((version_line, _replace_assignment_value(match=match, new_version=new_version)))
        expected_versions.add((name, new_version))
        identity_updates.append((name, current_version, new_version))

    if not replacements:
        return

    for line_index, new_line in sorted(replacements, key=lambda item: item[0], reverse=True):
        lines[line_index] = new_line

    updated_content = "".join(lines)
    for name, old_version, new_version in identity_updates:
        # Version-qualified dependency references, e.g. "demo 1.2.3" or
        # "demo 1.2.3 (registry+...)", must track the package they point at.
        updated_content = re.sub(
            pattern=rf'"{re.escape(name)} {re.escape(old_version)}(?=("| \())',
            repl=f'"{name} {new_version}',
            string=updated_content,
        )
    try:
        updated_data = tomllib.loads(updated_content)
    except tomllib.TOMLDecodeError as e:
        logger.warning(msg=f"Refreshed Cargo.lock has invalid TOML - {e}")
        return

    locked_versions = {
        (package.get("name"), package.get("version"))
        for package in updated_data.get("package", [])
        if isinstance(package, dict) and "source" not in package
    }
    for expected in expected_versions:
        if expected not in locked_versions:
            logger.warning(msg=f"Cargo.lock version was not rewritten for package {expected[0]}")
            return

    _atomic_write_text(path=lock_file, content=updated_content)


def _atomic_write_text(path: Path, content: str) -> None:
    """Write text to a file atomically via a temp file and rename.

    Args:
        path: The destination file.
        content: The full new file content.
    """
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        delete=False,
    ) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    os.replace(tmp_path, path)


def _match_version_assignment(line: str) -> re.Match[str] | None:
    """Match a simple TOML ``version`` assignment line, including quoted keys.

    Args:
        line: The TOML source line.

    Returns:
        re.Match[str] | None: The match, or None when the line does not assign
            the simple key ``version``.
    """
    match = _TOML_VERSION_ASSIGNMENT_PATTERN.match(line)
    if match is None:
        return None
    if _decode_toml_key_token(match.group("key")) != "version":
        return None
    return match


def _decode_assignment_value(match: re.Match[str]) -> str:
    """Return the TOML-decoded value of a matched assignment line.

    The raw capture keeps the source escapes (e.g. ``1.2.\\u0033``), while the
    parsed manifest exposes the decoded value (``1.2.3``); comparing them
    directly would skip a valid bump.

    Args:
        match: The assignment line match.

    Returns:
        str: The decoded value, or the raw capture when it is not a valid
            basic string.
    """
    raw_value = match.group("value")
    if match.group("quote") == "'":
        return raw_value
    try:
        return tomllib.loads(f'value = "{raw_value}"')["value"]
    except tomllib.TOMLDecodeError:
        return raw_value


def _replace_assignment_value(match: re.Match[str], new_version: str) -> str:
    """Rewrite the quoted value of a matched version assignment line.

    Args:
        match: The assignment line match.
        new_version: The version string to insert.

    Returns:
        str: The rewritten line with all formatting preserved.
    """
    return (
        f"{match.group('indent')}{match.group('key')}{match.group('separator')}"
        f"{match.group('quote')}{new_version}{match.group('quote')}"
        f"{match.group('rest')}{match.group('newline')}"
    )


def _find_version_assignment(lines: list[str], start: int, end: int) -> int | None:
    """Return the index of the ``version`` assignment line in a TOML section.

    Lines inside multiline strings and comments are skipped.

    Args:
        lines: The file lines.
        start: The line index to begin searching from.
        end: The exclusive line index to stop searching at.

    Returns:
        int | None: The index of the matching assignment line, or None.
    """
    state: str | None = None
    for i in range(start, end):
        line = lines[i]
        if state is None and _match_version_assignment(line) is not None:
            return i
        state = _advance_multiline_state(line=line, state=state)
    return None


def _advance_multiline_state(line: str, state: str | None) -> str | None:
    """Track TOML multiline string state across a line.

    Args:
        line: The TOML source line.
        state: The open multiline string delimiter, or None.

    Returns:
        str | None: The open multiline string delimiter after this line.
    """
    i = 0
    while i < len(line):
        if state is not None:
            if state == '"' and line[i] == "\\":
                # A backslash escape in a multiline basic string can hide a
                # quote, so the escaped pair is consumed before checking for
                # the closing delimiter.
                i += 2
            elif line.startswith(state * 3, i):
                state = None
                i += 3
            else:
                i += 1
            continue
        ch = line[i]
        if ch == "#":
            break
        if line.startswith('"""', i):
            state = '"'
            i += 3
        elif line.startswith("'''", i):
            state = "'"
            i += 3
        elif ch == '"':
            i += 1
            while i < len(line):
                if line[i] == "\\":
                    i += 2
                elif line[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
        elif ch == "'":
            i += 1
            while i < len(line) and line[i] != "'":
                i += 1
            if i < len(line):
                i += 1
        else:
            i += 1
    return state


def _iter_section_headers(lines: list[str]) -> list[tuple[int, tuple[bool, tuple[str, ...]]]]:
    """Return table header locations and their parsed paths.

    Args:
        lines: The TOML file lines.

    Returns:
        list[tuple[int, tuple[bool, tuple[str, ...]]]]: Each header line index
            paired with whether it is an array table and its key path.
    """
    headers: list[tuple[int, tuple[bool, tuple[str, ...]]]] = []
    state: str | None = None
    for i, line in enumerate(lines):
        if state is None:
            parsed = _parse_toml_header(line)
            if parsed is not None:
                headers.append((i, parsed))
        state = _advance_multiline_state(line=line, state=state)
    return headers


def _parse_toml_header(line: str) -> tuple[bool, tuple[str, ...]] | None:
    """Parse a TOML table or array-of-tables header line.

    Args:
        line: The TOML source line.

    Returns:
        tuple[bool, tuple[str, ...]] | None: Whether the header is an array
            table and its key path, or None when the line is not a header.
    """
    stripped = line.lstrip()
    if not stripped.startswith("["):
        return None
    is_array = stripped.startswith("[[")
    open_len = 2 if is_array else 1
    quote: str | None = None
    escaped = False
    close_index: int | None = None
    i = open_len
    while i < len(stripped):
        ch = stripped[i]
        if quote is not None:
            if quote == '"' and escaped:
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif is_array and stripped.startswith("]]", i):
            close_index = i
            break
        elif not is_array and ch == "]":
            close_index = i
            break
        i += 1
    if close_index is None:
        return None
    tail = stripped[close_index + (2 if is_array else 1) :].strip()
    if tail and not tail.startswith("#"):
        return None
    path = _parse_toml_key_path(stripped[open_len:close_index])
    if path is None:
        return None
    return is_array, path


def _parse_toml_key_path(raw: str) -> tuple[str, ...] | None:
    """Parse a dotted TOML key path with optional quoted keys and whitespace.

    Args:
        raw: The raw key path text.

    Returns:
        tuple[str, ...] | None: The decoded key parts, or None when invalid.
    """
    raw = raw.strip()
    if not raw:
        return None
    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in raw:
        if quote is not None:
            current.append(ch)
            if quote == '"' and escaped:
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            current.append(ch)
        elif ch == ".":
            tokens.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if quote is not None:
        return None
    tokens.append("".join(current).strip())
    decoded: list[str] = []
    for token in tokens:
        key = _decode_toml_key_token(token)
        if key is None:
            return None
        decoded.append(key)
    return tuple(decoded)


def _decode_toml_key_token(token: str) -> str | None:
    """Decode one TOML key token, quoted or bare.

    Args:
        token: The key token without surrounding whitespace.

    Returns:
        str | None: The decoded key, or None when the token is invalid.
    """
    if not token:
        return None
    if token.startswith("'") and token.endswith("'") and len(token) >= 2:
        inner = token[1:-1]
        if "'" in inner:
            return None
        return inner
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        try:
            parsed = tomllib.loads(f"{token} = 1")
        except tomllib.TOMLDecodeError:
            return None
        if len(parsed) != 1:
            return None
        return str(next(iter(parsed)))
    if re.fullmatch(r"[A-Za-z0-9_-]+", token):
        return token
    return None


def _find_section_start(lines: list[str], target: tuple[str, ...]) -> int | None:
    """Return the index of the line containing a TOML section header.

    Args:
        lines: The file lines.
        target: The section path to find, e.g. ``("project",)``.

    Returns:
        int | None: The index of the matching header, or None.
    """
    for line_index, (is_array, path) in _iter_section_headers(lines=lines):
        if not is_array and path == target:
            return line_index
    return None


def _find_next_section_start(lines: list[str], start: int) -> int | None:
    """Return the index of the next TOML section header at or after a line.

    Args:
        lines: The file lines.
        start: The line index to begin searching from.

    Returns:
        int | None: The index of the next header, or None.
    """
    state: str | None = None
    for i in range(start, len(lines)):
        if state is None and _parse_toml_header(lines[i]) is not None:
            return i
        state = _advance_multiline_state(line=lines[i], state=state)
    return None
