import importlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from migrations.versions.b0c1d2e3f4a5_normalize_empty_session_ids import (
    upgrade as normalize_session_ids,
)
from migrations.versions.e5f6a7b8c9d0_seed_linear_defaults_into_user_environment import (
    _linear_default_rows,
    downgrade,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

SESSIONS_ACTIVE_STEPS_REVISION = "a5b6c7d8e9f0"


def _seed_table(connection) -> None:
    connection.execute(
        sa.text(
            "CREATE TABLE project_environment ("
            "id TEXT PRIMARY KEY, user_id TEXT, key TEXT, value TEXT, type TEXT, scope TEXT)"
        )
    )


def _insert(connection, row_id: str, user_id: str, key: str, value: str) -> None:
    connection.execute(
        sa.text(
            "INSERT INTO project_environment (id, user_id, key, value, type, scope) "
            "VALUES (:id, :user_id, :key, :value, 'text', 'user')"
        ),
        {"id": row_id, "user_id": user_id, "key": key, "value": value},
    )


def test_downgrade_deletes_only_seeded_linear_keys():
    seeded_keys = [key for key, _ in _linear_default_rows()]
    assert seeded_keys, "expected at least one seeded LINEAR key in the test environment"

    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        _seed_table(connection)
        _insert(connection, "seed-1", "u1", seeded_keys[0], "seeded")
        _insert(connection, "user-1", "u1", "LINEAR_FOO", "custom")

        ctx = MigrationContext.configure(connection)
        with Operations.context(ctx):
            downgrade()

        remaining = connection.execute(
            sa.text("SELECT key FROM project_environment WHERE scope = 'user' ORDER BY key")
        ).fetchall()

    assert [row[0] for row in remaining] == ["LINEAR_FOO"]


def test_downgrade_removes_every_seeded_key():
    seeded_keys = [key for key, _ in _linear_default_rows()]
    assert seeded_keys, "expected at least one seeded LINEAR key in the test environment"

    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        _seed_table(connection)
        for index, key in enumerate(seeded_keys):
            _insert(connection, f"seed-{index}", "u1", key, "seeded")

        ctx = MigrationContext.configure(connection)
        with Operations.context(ctx):
            downgrade()

        remaining = connection.execute(
            sa.text("SELECT key FROM project_environment WHERE scope = 'user' ORDER BY key")
        ).fetchall()

    assert remaining == []


class TestNormalizeEmptySessionIds:
    @staticmethod
    def _seed_sessions(connection) -> None:
        connection.execute(sa.text("CREATE TABLE sessions (task_id TEXT PRIMARY KEY, session_id TEXT)"))
        connection.execute(
            sa.text(
                "INSERT INTO sessions (task_id, session_id) VALUES ('empty', ''), ('real', 'ses_1'), ('null', NULL)"
            )
        )

    def test_upgrade_normalizes_only_empty_session_ids(self):
        engine = sa.create_engine("sqlite://")
        with engine.begin() as connection:
            self._seed_sessions(connection)

            ctx = MigrationContext.configure(connection)
            with Operations.context(ctx):
                normalize_session_ids()

            rows = connection.execute(sa.text("SELECT task_id, session_id FROM sessions ORDER BY task_id")).fetchall()

        assert [(row.task_id, row.session_id) for row in rows] == [
            ("empty", None),
            ("null", None),
            ("real", "ses_1"),
        ]


class TestSessionsLabelsMigration:
    """Covers the Alembic revision that ships ``sessions.labels``."""

    @staticmethod
    def _labels_migration():
        matches = sorted((REPOSITORY_ROOT / "migrations" / "versions").glob("*_add_sessions_labels_column.py"))
        assert len(matches) == 1, "expected exactly one add_sessions_labels_column migration"
        return importlib.import_module(f"migrations.versions.{matches[0].stem}")

    def test_the_revision_follows_the_active_steps_head(self):
        migration = self._labels_migration()

        assert migration.down_revision == SESSIONS_ACTIVE_STEPS_REVISION

    def test_the_script_directory_reports_a_single_head(self):
        migration = self._labels_migration()
        config = Config(str(REPOSITORY_ROOT / "alembic.ini"))

        script = ScriptDirectory.from_config(config)

        heads = script.get_heads()
        assert len(heads) == 1
        assert heads[0] == migration.revision

    def test_upgrade_adds_the_labels_column(self):
        migration = self._labels_migration()
        op = MagicMock()

        with patch.object(migration, "op", op):
            migration.upgrade()

        assert op.add_column.call_count == 1
        table_name, column = op.add_column.call_args.args
        assert table_name == "sessions"
        assert column.name == "labels"

    def test_downgrade_drops_the_labels_column(self):
        migration = self._labels_migration()
        op = MagicMock()

        with patch.object(migration, "op", op):
            migration.downgrade()

        op.drop_column.assert_called_once_with("sessions", "labels")
