"""Read the app version from the manifest packaged next to the code."""

import tomllib
from collections.abc import Sequence
from pathlib import Path

from demetra.settings import BASE_PATH


UNKNOWN_VERSION = "unknown"

# The image copies the manifest to /opt/demetra/src next to the ``demetra/``
# package, so ``BASE_PATH`` (the package's parent) finds the version the running
# image was built from. The host checkout bind-mounted at /srv/demetra/src is
# deliberately not a candidate: it is pulled before a build and can hold a
# version the containers never ran.
VERSION_FILE_CANDIDATES: tuple[Path, ...] = (BASE_PATH / "pyproject.toml",)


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
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    version = project.get("version")
    return version if isinstance(version, str) and version else None


def read_app_version(paths: Sequence[Path] | None = None) -> str:
    """Return the version declared in ``pyproject.toml``, or ``"unknown"``.

    The candidates are tried in order and the first one that yields a version
    wins. A missing manifest must never break the API, so an unreadable,
    undecodable or malformed file is skipped instead of raised.

    Args:
        paths: Optional explicit manifest candidates, defaulting to the manifest
            packaged next to the installed package.

    Returns:
        str: The app version, or ``"unknown"`` when none is readable.
    """
    for path in paths if paths is not None else VERSION_FILE_CANDIDATES:
        if version := read_version_from_file(path=path):
            return version
    return UNKNOWN_VERSION
