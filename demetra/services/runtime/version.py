"""Read the app version from ``pyproject.toml``."""

import tomllib
from collections.abc import Sequence
from pathlib import Path

from demetra.settings import BASE_PATH


UNKNOWN_VERSION = "unknown"

# The image ships only the ``demetra/`` package under /opt/demetra/src, so the
# manifest is not next to the package; ``BASE_PATH`` resolves to the repository
# root in a source checkout. The checkout is bind-mounted at /srv/demetra/src in
# the container and is the working directory in a dev checkout.
VERSION_FILE_CANDIDATES: tuple[Path, ...] = (
    Path("/srv/demetra/src/pyproject.toml"),
    Path.cwd() / "pyproject.toml",
    BASE_PATH / "pyproject.toml",
)


def read_version_from_file(path: Path) -> str | None:
    """Read the ``[project]`` version out of one manifest.

    Args:
        path: The ``pyproject.toml`` to read.

    Returns:
        str | None: The version string, or None when the file is missing,
            unreadable, malformed or declares no version.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    version = project.get("version")
    return version if isinstance(version, str) and version else None


def read_app_version(paths: Sequence[Path] | None = None) -> str:
    """Return the version declared in ``pyproject.toml``, or ``"unknown"``.

    The candidates are tried in order and the first one that yields a version
    wins. A missing manifest must never break the API, so an unreadable or
    malformed file is skipped instead of raised.

    Args:
        paths: Optional explicit manifest candidates, defaulting to the
            deployment and checkout locations.

    Returns:
        str: The app version, or ``"unknown"`` when none is readable.
    """
    for path in paths if paths is not None else VERSION_FILE_CANDIDATES:
        if version := read_version_from_file(path=path):
            return version
    return UNKNOWN_VERSION
