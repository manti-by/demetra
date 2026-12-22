import os
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from demetra.services.runtime.project import bump_project_version, create_postgres_role_and_database


SAMPLE_PYPROJECT = """[project]
name = "demetra"
version = "1.14.1"
description = "Coding workflow orchestration tool"
requires-python = ">=3.13.9,<3.14.0"
dependencies = []
"""


class TestBumpProjectVersion:
    def test_major_bump(self, tmp_path: Path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(SAMPLE_PYPROJECT)

        result = bump_project_version(tmp_path, is_major=True)

        assert result == "2.14.1"
        content = pyproject.read_text()
        assert 'version = "2.14.1"' in content

    def test_minor_bump(self, tmp_path: Path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(SAMPLE_PYPROJECT)

        result = bump_project_version(tmp_path, is_minor=True)

        assert result == "1.15.1"
        content = pyproject.read_text()
        assert 'version = "1.15.1"' in content

    def test_preserves_other_fields(self, tmp_path: Path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(SAMPLE_PYPROJECT)

        _ = bump_project_version(tmp_path)
        content = pyproject.read_text()

        assert 'name = "demetra"' in content
        assert "requires-python" in content
        assert "dependencies" in content

    def test_missing_version_field_returns_none(self, tmp_path: Path):
        content = """[project]
name = "demetra"
"""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(content)

        result = bump_project_version(tmp_path)
        assert result is None

    def test_invalid_version_format_returns_none(self, tmp_path: Path):
        content = SAMPLE_PYPROJECT.replace('version = "1.14.1"', 'version = "abc"')
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(content)

        result = bump_project_version(tmp_path)
        assert result is None

    def test_default_patch_bump_leaves_only_pyproject(self, tmp_path: Path):
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        pyproject = project_dir / "pyproject.toml"
        pyproject.write_text(SAMPLE_PYPROJECT)

        result = bump_project_version(target_path=project_dir)

        assert result == "1.14.2"
        content = pyproject.read_text()
        assert 'version = "1.14.2"' in content
        assert 'name = "demetra"' in content
        assert "requires-python" in content
        assert "dependencies" in content
        assert [path.name for path in project_dir.iterdir()] == ["pyproject.toml"]


class TestBumpCargoVersion:
    def test_default_patch_bump(self, tmp_path: Path):
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        cargo = project_dir / "Cargo.toml"
        cargo.write_text(
            '[package]\nname = "demo"\nversion = "0.3.7"\nedition = "2021"\n\n[dependencies]\nserde = "1.0"\n'
        )

        result = bump_project_version(target_path=project_dir)

        assert result == "0.3.8"
        content = cargo.read_text(encoding="utf-8")
        assert 'version = "0.3.8"' in content
        assert tomllib.loads(content)["package"]["version"] == "0.3.8"
        assert [path.name for path in project_dir.iterdir()] == ["Cargo.toml"]

    @pytest.mark.parametrize(
        ("call_kwargs", "expected"),
        [
            ({}, "1.14.2"),
            ({"is_minor": True}, "1.15.1"),
            ({"is_major": True}, "2.14.1"),
        ],
    )
    def test_axis_parity_with_python(self, tmp_path: Path, call_kwargs: dict, expected: str):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text('[package]\nname = "demo"\nversion = "1.14.1"\nedition = "2021"\n')

        result = bump_project_version(target_path=tmp_path, **call_kwargs)

        assert result == expected
        content = cargo.read_text(encoding="utf-8")
        assert f'version = "{expected}"' in content
        assert tomllib.loads(content)["package"]["version"] == expected

    @pytest.mark.parametrize(
        ("version", "expected"),
        [
            ("1.2.3-alpha.1", "1.2.4-alpha.1"),
            ("1.2.3+build.5", "1.2.4+build.5"),
        ],
    )
    def test_prerelease_and_build_suffixes_survive(self, tmp_path: Path, version: str, expected: str):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(f'[package]\nname = "demo"\nversion = "{version}"\n')

        result = bump_project_version(target_path=tmp_path)

        assert result == expected
        content = cargo.read_text(encoding="utf-8")
        assert f'version = "{expected}"' in content

    def test_workspace_root_without_package(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(
            '[workspace]\nmembers = ["crates/*"]\n\n[workspace.package]\nversion = "2.0.0"\nedition = "2021"\n'
        )

        result = bump_project_version(target_path=tmp_path)

        assert result == "2.0.1"
        content = cargo.read_text(encoding="utf-8")
        assert tomllib.loads(content)["workspace"]["package"]["version"] == "2.0.1"
        assert 'version = "2.0.1"' in content

    def test_package_and_workspace_package_bumped_together(self, tmp_path: Path):
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        cargo = project_dir / "Cargo.toml"
        cargo.write_text(
            '[workspace]\nmembers = ["crates/*"]\n\n[workspace.package]\nversion = "1.0.0"\n\n'
            '[package]\nname = "root"\nversion = "1.0.0"\n'
        )

        result = bump_project_version(target_path=project_dir)

        content = cargo.read_text(encoding="utf-8")
        parsed = tomllib.loads(content)
        assert parsed["package"]["version"] == "1.0.1"
        assert parsed["workspace"]["package"]["version"] == "1.0.1"
        assert content.count('version = "1.0.1"') == 2
        assert result == "1.0.1"
        assert [path.name for path in project_dir.iterdir()] == ["Cargo.toml"]

    def test_root_package_inheriting_workspace_version(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(
            '[workspace.package]\nversion = "3.1.4"\n\n[package]\nname = "root"\nversion.workspace = true\n'
        )

        result = bump_project_version(target_path=tmp_path)

        assert result == "3.1.5"
        content = cargo.read_text(encoding="utf-8")
        assert tomllib.loads(content)["workspace"]["package"]["version"] == "3.1.5"
        assert "version.workspace = true" in content

    def test_only_owning_section_version_line_changes(self, tmp_path: Path):
        original = (
            '[package]\nname = "demo"\nversion = "1.2.3"\nedition = "2021"\n\n'
            '[dependencies]\nserde = { version = "1.0.1", features = ["derive"] }\n\n'
            '[dev-dependencies]\ntempfile = "3.5.0"\n\n'
            '[build-dependencies]\ncc = { version = "1.0.83" }\n\n'
            "[target.'cfg(unix)'.dependencies]\nlibc = \"0.2.150\"\n\n"
            '[workspace.dependencies]\nanyhow = { version = "1.0.75" }\n\n'
            '[package.metadata]\nversion = "9.9.9"\n'
        )
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        _ = bump_project_version(target_path=tmp_path)

        rewritten = cargo.read_text(encoding="utf-8")
        original_lines = original.splitlines()
        rewritten_lines = rewritten.splitlines()
        assert len(original_lines) == len(rewritten_lines)
        differing = [
            (old_line, new_line)
            for old_line, new_line in zip(original_lines, rewritten_lines, strict=True)
            if old_line != new_line
        ]
        assert differing == [('version = "1.2.3"', 'version = "1.2.4"')]
        assert '"1.0.1"' in rewritten
        assert '"9.9.9"' in rewritten

    def test_package_declared_after_dependencies(self, tmp_path: Path):
        original = '[dependencies]\nserde = "1.0"\n\n[package]\nname = "demo"\nversion = "4.5.6"\n'
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        result = bump_project_version(target_path=tmp_path)

        assert result == "4.5.7"
        rewritten = cargo.read_text(encoding="utf-8")
        original_lines = original.splitlines()
        rewritten_lines = rewritten.splitlines()
        assert len(original_lines) == len(rewritten_lines)
        differing = [
            (old_line, new_line)
            for old_line, new_line in zip(original_lines, rewritten_lines, strict=True)
            if old_line != new_line
        ]
        assert differing == [('version = "4.5.6"', 'version = "4.5.7"')]
        assert 'serde = "1.0"' in rewritten

    @pytest.mark.parametrize(
        ("version_line", "expected_line"),
        [
            ('version="1.2.3"', 'version="1.2.4"'),
            ("version = '1.2.3'", "version = '1.2.4'"),
            ('version = "1.2.3"  # crate version', 'version = "1.2.4"  # crate version'),
        ],
    )
    def test_version_line_formatting_preserved(self, tmp_path: Path, version_line: str, expected_line: str):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(f'[package]\nname = "demo"\n{version_line}\n')

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.2.4"
        content = cargo.read_text(encoding="utf-8")
        assert expected_line in content
        assert tomllib.loads(content)["package"]["version"] == "1.2.4"

    def test_only_the_manifest_and_the_lock_are_touched(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text('[package]\nname = "root"\nversion = "1.0.0"\n')
        lock = tmp_path / "Cargo.lock"
        lock.write_text('# lock file\n[[package]]\nname = "root"\nversion = "1.0.0"\n')
        readme = tmp_path / "README.md"
        readme.write_text("# Demo\n")
        member = tmp_path / "crates" / "member" / "Cargo.toml"
        member.parent.mkdir(parents=True)
        member.write_text('[package]\nname = "member"\nversion = "1.0.0"\n')
        files_before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*") if path.is_file())

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.0.1"
        assert lock.read_text() == '# lock file\n[[package]]\nname = "root"\nversion = "1.0.1"\n'
        assert readme.read_text() == "# Demo\n"
        assert member.read_text() == '[package]\nname = "member"\nversion = "1.0.0"\n'
        assert tomllib.loads(cargo.read_text(encoding="utf-8"))["package"]["version"] == "1.0.1"
        files_after = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*") if path.is_file())
        assert files_after == files_before

    def test_lock_refresh_matches_the_changed_package_identity(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text('[package]\nname = "demo"\nversion = "1.2.3"\n')
        lock = tmp_path / "Cargo.lock"
        lock.write_text(
            '# lock file\n[[package]]\nname = "demo"\nversion = "1.2.3"\n\n'
            '[[package]]\nname = "demo"\nversion = "0.9.0"\n\n'
            '[[package]]\nname = "consumer"\nversion = "0.1.0"\ndependencies = [\n "demo 1.2.3",\n]\n'
        )

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.2.4"
        content = lock.read_text(encoding="utf-8")
        assert 'name = "demo"\nversion = "1.2.4"' in content
        assert 'name = "demo"\nversion = "0.9.0"' in content
        assert '"demo 1.2.4"' in content

    def test_undecodable_cargo_toml_is_skipped(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        original = b'[package]\nname = "demo"\nversion = "1.0.0"\n# \xff\n'
        cargo.write_bytes(original)

        result = bump_project_version(target_path=tmp_path)

        assert result is None
        assert cargo.read_bytes() == original

    def test_escaped_version_value_is_decoded_before_comparing(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text('[package]\nname = "demo"\nversion = "1.2.\\u0033"\n')

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.2.4"
        assert 'version = "1.2.4"' in cargo.read_text(encoding="utf-8")

    def test_escaped_delimiter_in_multiline_basic_string(self, tmp_path: Path):
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(
            '[package]\nname = "demo"\ndescription = """\nAn escaped delimiter: \\"""\nStill description.\n"""\n'
            'version = "1.2.3"\n'
        )

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.2.4"
        assert 'version = "1.2.4"' in cargo.read_text(encoding="utf-8")

    def test_empty_directory_returns_none(self, tmp_path: Path):
        project_dir = tmp_path / "empty"
        project_dir.mkdir()
        result = bump_project_version(target_path=project_dir)

        assert result is None
        assert list(project_dir.iterdir()) == []

    def test_malformed_cargo_toml_returns_none_and_leaves_file(self, tmp_path: Path):
        original = "[package\nversion = 1\n"
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        result = bump_project_version(target_path=tmp_path)

        assert result is None
        assert cargo.read_text() == original

    def test_package_without_version_returns_none(self, tmp_path: Path):
        original = '[package]\nname = "demo"\nedition = "2021"\n'
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        result = bump_project_version(target_path=tmp_path)

        assert result is None
        assert cargo.read_text() == original

    @pytest.mark.parametrize("version", ["1.2", "abc", "1.2.3.4", "v1.2.3"])
    def test_non_semver_version_returns_none(self, tmp_path: Path, version: str):
        original = f'[package]\nname = "demo"\nversion = "{version}"\n'
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        result = bump_project_version(target_path=tmp_path)

        assert result is None
        assert cargo.read_text() == original

    def test_inherited_only_version_returns_none(self, tmp_path: Path):
        original = '[package]\nname = "member"\nversion.workspace = true\n'
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)

        result = bump_project_version(target_path=tmp_path)

        assert result is None
        assert cargo.read_text() == original

    def test_unreadable_cargo_toml_returns_none(self, tmp_path: Path):
        if os.geteuid() == 0:
            pytest.skip("root can read a 0o000 file")
        original = '[package]\nname = "demo"\nversion = "1.2.3"\n'
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text(original)
        cargo.chmod(0o000)
        try:
            result = bump_project_version(target_path=tmp_path)
        finally:
            cargo.chmod(0o644)

        assert result is None
        assert cargo.read_text() == original

    def test_mixed_python_and_rust_project_bumps_both(self, tmp_path: Path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(SAMPLE_PYPROJECT)
        cargo = tmp_path / "Cargo.toml"
        cargo.write_text('[package]\nname = "demo"\nversion = "0.3.7"\nedition = "2021"\n')

        result = bump_project_version(target_path=tmp_path)

        assert result == "1.14.2"
        assert tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"] == "1.14.2"
        assert tomllib.loads(cargo.read_text(encoding="utf-8"))["package"]["version"] == "0.3.8"


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConnection:
    def __init__(self, role_exists: bool):
        self.role_exists = role_exists
        self.statements: list[str] = []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.statements.append(sql)
        if "SELECT 1 FROM pg_roles" in sql:
            return _FakeResult((1,) if self.role_exists else None)
        if "SELECT 1 FROM pg_database" in sql:
            return _FakeResult((1,))
        return _FakeResult(None)

    async def commit(self):
        pass


def _connection_factory(fake_connection: _FakeConnection):
    @asynccontextmanager
    async def _get_connection(db_name: str | None = None):
        yield fake_connection

    return _get_connection


class TestCreatePostgresRoleAndDatabase:
    PROJECT = {"repository_name": "demo", "id": "11111111-1111-1111-1111-111111111111"}

    @pytest.mark.asyncio
    async def test_existing_role_password_is_rotated_to_match_return_value(self):
        fake_connection = _FakeConnection(role_exists=True)
        with patch("demetra.services.runtime.project.get_connection", _connection_factory(fake_connection)):
            _, _, password = await create_postgres_role_and_database(self.PROJECT)

        assert any("ALTER ROLE" in stmt and password in stmt for stmt in fake_connection.statements)

    @pytest.mark.asyncio
    async def test_password_differs_between_calls(self):
        fake_connection_1 = _FakeConnection(role_exists=False)
        with patch("demetra.services.runtime.project.get_connection", _connection_factory(fake_connection_1)):
            _, _, password_1 = await create_postgres_role_and_database(self.PROJECT)

        fake_connection_2 = _FakeConnection(role_exists=True)
        with patch("demetra.services.runtime.project.get_connection", _connection_factory(fake_connection_2)):
            _, _, password_2 = await create_postgres_role_and_database(self.PROJECT)

        assert password_1 != password_2
        assert password_1 != self.PROJECT["repository_name"]
