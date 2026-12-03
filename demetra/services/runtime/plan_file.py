import logging
from pathlib import Path
from typing import Literal

import aiofiles

from demetra.library.exceptions import PlanError
from demetra.library.models import Project, Task
from demetra.settings import PLAN_FILE_PATH


logger = logging.getLogger(__name__)

PlanFileKind = Literal["plan", "research", "test_plan"]


def plan_file_path(*, project: Project, task: Task, kind: PlanFileKind, run_id: str) -> Path:
    """Return the artifact path for a task, artifact kind and workflow run.

    The path is scoped by the project's repository owner and name — the same
    scoping as the git worktree — and then named by the task slug, the task id
    and the run id. The slug keeps the artifact readable, the task id makes it
    unique per task (projects that share a repository never read or delete each
    other's artifact, even when their tickets carry the same identifier and
    title), and the run id makes it unique per workflow run, so a cleanup only
    removes the artifacts its own run wrote and a concurrent run for the same
    task keeps the files it still needs. The directory is created here because
    the agent writes the artifact with a shell redirect, which does not create
    it; a failure is logged so the missing file surfaces as a ``PlanError`` from
    :func:`read_plan_file` instead of an uncaught error.

    Args:
        project: The project owning the workflow.
        task: The task whose slug and id identify the artifact.
        kind: ``"plan"`` for an implementation plan, ``"research"`` for a
            research report, ``"test_plan"`` for a test plan.
        run_id: The workflow run identifier from the context.

    Returns:
        Path: The absolute path of the Markdown artifact.
    """
    directory = PLAN_FILE_PATH / project.repository_owner / project.repository_name
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.exception("Failed to create the plan file directory %s", directory)
    return directory / f"{task.slug}-{task.id}-{run_id}-{kind}.md"


def plan_file_instruction(path: Path, kind: PlanFileKind) -> str:
    """Return the prompt line telling an agent where to save its artifact.

    Args:
        path: The exact absolute path the agent must write.
        kind: ``"plan"`` for an implementation plan, ``"research"`` for a
            research report, ``"test_plan"`` for a test plan.

    Returns:
        str: A single instruction line appended to the agent's task text.
    """
    labels = {"plan": "implementation plan", "research": "research report", "test_plan": "test plan"}
    label = labels[kind]
    return f"\n- Save your complete {label} to the file `{path}`; this file is your deliverable."


async def read_plan_file(path: Path, *, header: str) -> str:
    """Read an agent-authored plan artifact and validate its header.

    Args:
        path: The artifact path.
        header: The section header the artifact must contain.

    Returns:
        str: The stripped file contents.

    Raises:
        PlanError: When the file is missing, empty, unreadable, or does not
            contain the required header.
    """
    try:
        async with aiofiles.open(path, encoding="utf-8") as file:
            content = (await file.read()).strip()
    except FileNotFoundError as e:
        raise PlanError(f"Plan file was not written: {path}") from e
    except UnicodeDecodeError as e:
        raise PlanError(f"Plan file is not valid UTF-8: {path}") from e
    except OSError as e:
        raise PlanError(f"Failed to read plan file {path}: {e}") from e

    if not content:
        raise PlanError(f"Plan file is empty: {path}")
    if header not in content:
        raise PlanError(f"Plan file is missing the '{header}' section: {path}")
    return content


async def write_plan_file(path: Path, content: str) -> None:
    """Write a plan artifact, creating its parent directory when needed.

    Args:
        path: The artifact path.
        content: The Markdown contents to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiofiles.open(path, "w", encoding="utf-8") as file:
        await file.write(content)


def remove_plan_file(path: Path) -> None:
    """Best-effort deletion of a plan artifact.

    A missing file is not an error; any filesystem failure is logged so a
    stale artifact can never fail the workflow cleanup.

    Args:
        path: The artifact path.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.exception("Failed to remove plan file %s", path)
