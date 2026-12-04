from pathlib import Path

from demetra.services.runtime.version import UNKNOWN_VERSION, read_app_version, read_version_from_file


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class TestReadVersionFromFile:
    def test_reads_the_project_version(self, tmp_path: Path):
        manifest = tmp_path / "pyproject.toml"
        manifest.write_text('[project]\nname = "demetra"\nversion = "9.8.7"\n')

        assert read_version_from_file(path=manifest) == "9.8.7"

    def test_returns_none_for_a_missing_file(self, tmp_path: Path):
        assert read_version_from_file(path=tmp_path / "missing.toml") is None

    def test_returns_none_for_malformed_toml(self, tmp_path: Path):
        manifest = tmp_path / "pyproject.toml"
        manifest.write_text("[project\nversion = 1")

        assert read_version_from_file(path=manifest) is None

    def test_returns_none_for_a_manifest_that_is_not_utf8(self, tmp_path: Path):
        manifest = tmp_path / "pyproject.toml"
        manifest.write_bytes(b'[project]\nname = "\xff\xfe"\n')

        assert read_version_from_file(path=manifest) is None

    def test_returns_none_without_a_project_section(self, tmp_path: Path):
        manifest = tmp_path / "pyproject.toml"
        manifest.write_text("[tool.ruff]\nline-length = 120\n")

        assert read_version_from_file(path=manifest) is None

    def test_returns_none_without_a_version(self, tmp_path: Path):
        manifest = tmp_path / "pyproject.toml"
        manifest.write_text('[project]\nname = "demetra"\n')

        assert read_version_from_file(path=manifest) is None


class TestReadAppVersion:
    def test_returns_the_first_readable_version(self, tmp_path: Path):
        missing = tmp_path / "missing.toml"
        manifest = tmp_path / "pyproject.toml"
        manifest.write_text('[project]\nname = "demetra"\nversion = "1.2.3"\n')

        assert read_app_version(paths=[missing, manifest]) == "1.2.3"

    def test_returns_unknown_when_no_candidate_yields_a_version(self, tmp_path: Path):
        assert read_app_version(paths=[tmp_path / "missing.toml"]) == UNKNOWN_VERSION

    def test_reads_the_repository_manifest(self):
        version = read_app_version(paths=[REPOSITORY_ROOT / "pyproject.toml"])

        assert version != UNKNOWN_VERSION
        assert version == read_version_from_file(path=REPOSITORY_ROOT / "pyproject.toml")

    def test_reads_the_manifest_packaged_next_to_the_code_by_default(self):
        assert read_app_version() == read_version_from_file(path=REPOSITORY_ROOT / "pyproject.toml")
