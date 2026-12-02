from pathlib import Path

import pytest

from demetra.library.exceptions import PlanError
from demetra.library.models import LinearTask, Project
from demetra.services.runtime import plan_file
from demetra.services.runtime.plan_file import (
    PLAN_FILE_PATH,
    plan_file_instruction,
    plan_file_path,
    read_plan_file,
    remove_plan_file,
    write_plan_file,
)


PLAN_HEADER = "## Implementation Plan"
RESEARCH_HEADER = "## Research Report"


class TestPlanFilePath:
    RUN_ID = "run-1"

    @staticmethod
    def _task(task_id: str = "task-1") -> LinearTask:
        return LinearTask(
            id=task_id,
            kind="linear",
            identifier="MNT-123",
            title="Add Auth",
            description="Implement auth",
            priority=1,
        )

    @staticmethod
    def _project(owner: str = "test", name: str = "demetra") -> Project:
        return Project(
            id="project-1",
            user_id=None,
            linear_project_id=None,
            name=name,
            state="active",
            repository_url=f"https://github.com/{owner}/{name}",
            repository_name=name,
            repository_owner=owner,
            local_path=Path("/tmp/repo"),
            created_at="2026-11-30T00:00:00",
            updated_at="2026-11-30T00:00:00",
        )

    def test_path_is_deterministic_from_project_task_and_run(self):
        project = self._project()
        task = self._task()

        expected = PLAN_FILE_PATH / "test" / "demetra" / "mnt-123-add-auth-task-1-run-1-plan.md"
        assert plan_file_path(project=project, task=task, kind="plan", run_id=self.RUN_ID) == expected
        assert plan_file_path(project=project, task=task, kind="plan", run_id=self.RUN_ID) == plan_file_path(
            project=project, task=task, kind="plan", run_id=self.RUN_ID
        )

    def test_path_is_namespaced_by_project(self):
        task = self._task()

        first = plan_file_path(
            project=self._project(owner="acme", name="one"), task=task, kind="plan", run_id=self.RUN_ID
        )
        second = plan_file_path(
            project=self._project(owner="acme", name="two"), task=task, kind="plan", run_id=self.RUN_ID
        )

        assert first != second
        assert first.parent != second.parent

    def test_path_is_unique_per_task(self):
        project = self._project()

        first = plan_file_path(project=project, task=self._task(task_id="task-1"), kind="plan", run_id=self.RUN_ID)
        second = plan_file_path(project=project, task=self._task(task_id="task-2"), kind="plan", run_id=self.RUN_ID)

        assert first != second

    def test_path_is_unique_per_run(self):
        project = self._project()
        task = self._task()

        first = plan_file_path(project=project, task=task, kind="plan", run_id="run-1")
        second = plan_file_path(project=project, task=task, kind="plan", run_id="run-2")

        assert first != second

    def test_path_creates_the_parent_directory(self, tmp_path, monkeypatch):
        monkeypatch.setattr(plan_file, "PLAN_FILE_PATH", tmp_path / "nested" / "demetra")
        project = self._project()
        task = self._task()

        path = plan_file_path(project=project, task=task, kind="plan", run_id=self.RUN_ID)

        assert path.parent.is_dir()
        assert path == (tmp_path / "nested" / "demetra" / "test" / "demetra" / "mnt-123-add-auth-task-1-run-1-plan.md")

    def test_path_distinguishes_plan_from_research(self):
        project = self._project()
        task = self._task()

        plan = plan_file_path(project=project, task=task, kind="plan", run_id=self.RUN_ID)
        research = plan_file_path(project=project, task=task, kind="research", run_id=self.RUN_ID)

        assert plan != research
        assert research == PLAN_FILE_PATH / "test" / "demetra" / "mnt-123-add-auth-task-1-run-1-research.md"

    def test_instruction_contains_exact_path_and_kind(self):
        path = Path("/tmp/demetra/mnt-123-add-auth-plan.md")

        instruction = plan_file_instruction(path=path, kind="plan")

        assert str(path) in instruction
        assert "implementation plan" in instruction
        research_instruction = plan_file_instruction(path=path, kind="research")
        assert "research report" in research_instruction
        assert "implementation plan" not in research_instruction


class TestPlanFileIO:
    @pytest.fixture
    def plan_file(self, tmp_path) -> Path:
        return tmp_path / "nested" / "plan.md"

    @pytest.mark.asyncio
    async def test_write_creates_parent_and_round_trips(self, plan_file):
        content = f"{PLAN_HEADER}\n1. Do the work.\n"

        await write_plan_file(path=plan_file, content=content)

        assert plan_file.parent.is_dir()
        assert await read_plan_file(plan_file, header=PLAN_HEADER) == content.strip()

    @pytest.mark.asyncio
    async def test_read_strips_surrounding_whitespace(self, plan_file):
        await write_plan_file(path=plan_file, content=f"  {PLAN_HEADER}\nSteps.  \n")

        assert await read_plan_file(plan_file, header=PLAN_HEADER) == f"{PLAN_HEADER}\nSteps."

    @pytest.mark.asyncio
    async def test_read_raises_for_missing_file(self, plan_file):
        with pytest.raises(PlanError, match="was not written"):
            await read_plan_file(plan_file, header=PLAN_HEADER)

    @pytest.mark.asyncio
    async def test_read_raises_for_empty_file(self, plan_file):
        await write_plan_file(path=plan_file, content="   \n")
        plan_file.write_text("", encoding="utf-8")

        with pytest.raises(PlanError, match="is empty"):
            await read_plan_file(plan_file, header=PLAN_HEADER)

    @pytest.mark.asyncio
    async def test_read_raises_for_missing_header(self, plan_file):
        await write_plan_file(path=plan_file, content="No header here.")

        with pytest.raises(PlanError, match="missing the"):
            await read_plan_file(plan_file, header=PLAN_HEADER)

    @pytest.mark.asyncio
    async def test_read_raises_for_invalid_utf8(self, plan_file):
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_bytes(b"\xff\xfe\x00\x00")

        with pytest.raises(PlanError, match="not valid UTF-8"):
            await read_plan_file(plan_file, header=PLAN_HEADER)

    def test_remove_deletes_file_and_is_idempotent(self, plan_file):
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text("content", encoding="utf-8")

        remove_plan_file(path=plan_file)

        assert not plan_file.exists()
        remove_plan_file(path=plan_file)
