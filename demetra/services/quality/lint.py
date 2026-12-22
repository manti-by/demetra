from pathlib import Path

from demetra.library.models import SessionEnvironment
from demetra.services.runtime.subprocess import run_command
from demetra.settings import UV


async def run_ruff_format(target_path: Path, environment: SessionEnvironment | None = None) -> tuple[int, str, str]:
    """Auto-format a directory with ruff format.

    Args:
        target_path: Directory to format.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    return await run_command(
        command=[str(UV["path"]), "run", "--active", "ruff", "format", "--silent"],
        target_path=target_path,
        environment=environment,
    )


async def run_ruff_checks(target_path: Path, environment: SessionEnvironment | None = None) -> tuple[int, str, str]:
    """Run ruff lint checks over a directory.

    The concise format renders one ``path:line:col: CODE message`` line per
    violation instead of a multi-line snippet, so the whole violation set fits
    the error-extraction budget and matches the shape the extractor reads.

    Args:
        target_path: Directory to lint.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    return await run_command(
        command=[str(UV["path"]), "run", "--active", "ruff", "check", "--quiet", "--output-format=concise"],
        target_path=target_path,
        environment=environment,
    )


async def run_ty_check(target_path: Path, environment: SessionEnvironment | None = None) -> tuple[int, str, str]:
    """Run the ty type checker over a directory.

    The concise format renders one ``path:line:col: error[code]: message`` line
    per error, so the whole diagnostic set fits the error-extraction budget and
    matches the shape the extractor reads.

    Args:
        target_path: Directory to type-check.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    return await run_command(
        command=[str(UV["path"]), "run", "--active", "ty", "check", "--output-format=concise"],
        target_path=target_path,
        environment=environment,
    )


async def run_ruff_fix(target_path: Path, environment: SessionEnvironment | None = None) -> tuple[int, str, str]:
    """Run ruff lint with automatic fixes enabled.

    Args:
        target_path: Directory to lint and fix.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    return await run_command(
        command=[str(UV["path"]), "run", "--active", "ruff", "check", "--fix", "--quiet"],
        target_path=target_path,
        environment=environment,
    )


async def run_ruff_check_diff(target_path: Path, environment: SessionEnvironment | None = None) -> tuple[int, str, str]:
    """Compute the ruff diff that would be applied without modifying files.

    Args:
        target_path: Directory to analyze.
        environment: The resolved session environment forwarded to the subprocess.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    return await run_command(
        command=[
            str(UV["path"]),
            "run",
            "--active",
            "ruff",
            "check",
            "--diff",
            "--output-format=concise",
        ],
        target_path=target_path,
        environment=environment,
    )
