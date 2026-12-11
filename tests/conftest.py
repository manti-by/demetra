import asyncio
import logging
import logging.config
import os
import socket
from collections.abc import AsyncGenerator
from contextlib import ExitStack, contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import bcrypt
import pytest
import pytest_asyncio
from faker import Faker
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from demetra.app import app
from demetra.library.models import LinearTask, UserResponse
from demetra.library.tables import metadata
from demetra.services.auth import create_jwt_token
from demetra.services.linear import states as linear_states
from demetra.services.persistence import database as _database_module
from demetra.services.persistence.database import (
    _engine_cache,
    create_user,
    get_async_engine,
    get_async_session_maker,
    get_user_by_id,
    upsert_pending_session,
)
from demetra.services.persistence.database import (
    get_connection as _get_connection,
)
from demetra.settings import DATABASE


fake = Faker()

_test_db_engine = None


def _select_test_db_host() -> None:
    """Point the test database at the compose service when localhost is empty.

    CI publishes Postgres on ``localhost`` and local development usually runs
    it there too, so the configured host is kept whenever it accepts
    connections. Inside the Docker compose network the database is only
    reachable as ``postgres``, so fall back to that name instead of failing
    every test during fixture setup.
    """
    if os.environ.get("DB_HOST"):
        if os.environ["DB_HOST"] == "postgres" and not DATABASE["password"]:
            DATABASE["password"] = "demetra"
        return
    try:
        port = int(os.environ.get("DB_PORT", "5432"))
    except ValueError:
        return
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return
    except OSError:
        pass
    try:
        socket.getaddrinfo("postgres", port, type=socket.SOCK_STREAM)
    except OSError:
        return
    DATABASE["host"] = "postgres"
    if not DATABASE["password"]:
        # The compose service defaults to demetra:demetra (docker-compose.yaml).
        DATABASE["password"] = "demetra"


_select_test_db_host()


@pytest.fixture(autouse=True)
def isolate_wiki(tmp_path, monkeypatch):
    """Redirect all wiki I/O to a per-test temp dir so tests can never create
    or patch pages in the real ``wiki/`` directory."""
    from demetra.services import wiki as wiki_service

    wiki_root = tmp_path / "wiki"
    pages_dir = wiki_root / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(wiki_service, "WIKI_ROOT", wiki_root)
    monkeypatch.setattr(wiki_service, "PAGES_ROOT", pages_dir)
    monkeypatch.setattr(wiki_service, "INDEX_PATH", wiki_root / "INDEX.md")
    monkeypatch.setattr(wiki_service, "QUESTIONS_PATH", wiki_root / "QUESTIONS.md")
    monkeypatch.setattr(wiki_service, "AGENTS_PATH", wiki_root / "AGENTS.md")


@pytest.fixture(autouse=True)
def patch_agent_session_capture():
    """Stub the opencode invocation-capture glue in every workflow module.

    ``capture_agent_session`` resolves a session through the opencode CLI and
    reads a file-backed export before persisting a delta. Workflow tests exercise
    control flow with the agent wrappers mocked, so this glue is stubbed here and
    covered directly by the opencode/DB tests.
    """
    targets = [
        "demetra.workflows.build.capture_agent_session",
        "demetra.workflows.plan.capture_agent_session",
        "demetra.workflows.validate.capture_agent_session",
        "demetra.workflows.review.capture_agent_session",
        "demetra.workflows.research.capture_agent_session",
        "demetra.workflows.resolve.capture_agent_session",
        "demetra.workflows.review_fixes.capture_agent_session",
        "demetra.services.vcs.merge.capture_agent_session",
        "demetra.services.vcs.rebase.capture_agent_session",
        "demetra.workflows.build.opencode_supports_compaction",
    ]
    with ExitStack() as stack:
        mocks = [stack.enter_context(patch(target, new_callable=AsyncMock)) for target in targets]
        for mock in mocks:
            mock.return_value = None
        mocks[-1].return_value = True
        yield


@pytest.fixture(autouse=True)
def stub_linear_team_states(monkeypatch):
    """Keep the suite off the Linear API when resolving workflow columns.

    ``notify_status`` and the watcher resolve a workflow state id from the
    team's columns, one query per team per cache window. The stub reports no
    columns, so every resolution falls back to the configured state id; the
    tests that exercise the resolution itself patch the fetch locally.
    """
    monkeypatch.setattr(linear_states, "_TEAM_STATES", {})
    with patch(
        "demetra.services.linear.states.fetch_team_states", new_callable=AsyncMock, return_value=[]
    ) as fetch_team_states:
        yield fetch_team_states


@pytest.fixture(autouse=True)
def stub_pricing_fetch():
    """Keep the suite off the live OpenRouter price endpoint by default.

    Tests that exercise the rate-card fetch patch the module helper locally;
    every other call sees an empty rate card and leaves cost/price unset.
    """
    from demetra.services import pricing

    pricing._openrouter_cache.clear()
    with patch.object(pricing, "_fetch_openrouter_prices", new_callable=AsyncMock, return_value={}):
        yield
    pricing._openrouter_cache.clear()


@pytest.fixture(scope="session", autouse=True)
def fast_bcrypt():
    original_gensalt = bcrypt.gensalt
    with patch.object(bcrypt, "gensalt", new=lambda: original_gensalt(rounds=4)):
        yield


@pytest.fixture(scope="session", autouse=True)
def console_only_logging():
    """Keep test logs on the console and out of production/session log files.

    ``demetra.services.runtime.tui`` and the CLI entrypoints (``main.py``,
    ``demetra.watcher``, ``demetra.worker``, ``demetra.mcp_server``, ...)
    call ``logging.config.dictConfig(LOGGING)`` at import time, which installs
    a ``FileHandler`` on the root logger pointed at the production log (e.g.
    ``/var/log/demetra/demetra.log``). ``main``/``watcher`` are imported
    lazily from inside tests, so ``dictConfig`` can run mid-session. Wrap it
    to drop the ``file`` handler and strip any already-installed file handler
    so the suite never writes into the app log or session log files.
    """
    import copy

    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if isinstance(handler, logging.FileHandler):
            root_logger.removeHandler(handler)
            handler.close()

    original_dict_config = logging.config.dictConfig

    def _console_only_dict_config(config: Any) -> None:
        cfg: dict[str, Any] = copy.deepcopy(config)
        cfg["handlers"].pop("file", None)
        for logger_config in cfg["loggers"].values():
            if "handlers" in logger_config:
                logger_config["handlers"] = [h for h in logger_config["handlers"] if h != "file"]
        return original_dict_config(cfg)

    with patch.object(logging.config, "dictConfig", _console_only_dict_config):
        yield


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="session")
def test_db_name() -> str:
    """Return the name of the database owned by this test session.

    The session drops and recreates its database, so a fixed name would make two
    runs on the same host (an agent's build and a validation pass) drop each
    other's database mid-suite. A per-session name keeps them apart.

    Returns:
        str: The database name to create for this session.
    """
    return f"test_demetra_{uuid4().hex[:8]}"


@pytest.fixture(scope="session")
def test_db_engine(test_db_name: str):
    global _test_db_engine
    if _test_db_engine is None:
        _test_db_engine = get_async_engine(db_name=test_db_name)
    return _test_db_engine


@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_test_db(test_db_engine, test_db_name: str):
    _engine_cache.clear()
    admin_engine = get_async_engine(db_name="postgres")
    async with AsyncSession(admin_engine) as connection:
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{test_db_name}"'))
        await connection.execute(text(f'CREATE DATABASE "{test_db_name}"'))
    await admin_engine.dispose()

    sync_url = (
        f"postgresql+psycopg://{DATABASE['user']}:{DATABASE['password']}"
        f"@{DATABASE['host']}:{DATABASE['port']}/{test_db_name}"
    )
    sync_engine = create_engine(sync_url)
    metadata.create_all(sync_engine)
    sync_engine.dispose()

    _original_db_name = _database_module.DATABASE["name"]
    _database_module.DATABASE["name"] = test_db_name

    yield

    _database_module.DATABASE["name"] = _original_db_name
    if _test_db_engine is not None:
        await _test_db_engine.dispose()
    _engine_cache.clear()
    admin_engine = get_async_engine(db_name="postgres")
    async with AsyncSession(admin_engine) as connection:
        await connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": test_db_name},
        )
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{test_db_name}"'))
    await admin_engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def dispose_cached_engines():
    """Dispose per-event-loop engines and return their connections after each test.

    Async tests run on fresh event loops (pytest-asyncio 1.x), so every
    DB-touching test registers a new engine keyed by loop id in
    ``_engine_cache``. Disposing all cached engines here closes their pooled
    Postgres connections and prevents connection exhaustion across the suite.
    """
    yield
    for engine in _engine_cache.values():
        await engine.dispose()
    _engine_cache.clear()


@pytest_asyncio.fixture(scope="function")
async def db_connection(test_db_engine, setup_test_db):
    async_session_maker = get_async_session_maker(test_db_engine)

    async with async_session_maker() as session:
        async with session.begin():
            yield session
            await session.rollback()


@pytest.fixture
def faker():
    return fake


@pytest.fixture
def allowlist_seeded(monkeypatch):
    """Enable the allowlist gate for a single test.

    ``demetra.services.auth.allowlist.is_email_allowed`` /
    ``is_github_login_allowed`` read the module-level ``IS_ALLOWLIST_ENABLED``
    constant, so patching it here is enough to turn enforcement on. The gate is
    on by default (``settings.IS_ALLOWLIST_ENABLED`` defaults to ``True``); this
    fixture makes that explicit and robust to a ``False`` env override.
    """
    monkeypatch.setattr("demetra.services.auth.allowlist.IS_ALLOWLIST_ENABLED", True)
    yield


@pytest.fixture
def allowlist_disabled(monkeypatch):
    """Disable the allowlist gate for a single test.

    Opt-in by requesting this fixture in tests that exercise auth flows without
    an allowlist entry and expect signup/login/authenticate to succeed.
    """
    monkeypatch.setattr("demetra.services.auth.allowlist.IS_ALLOWLIST_ENABLED", False)
    yield


@pytest.fixture
def linear_team_id() -> str:
    return f"team-{uuid4().hex[:8]}"


@pytest.fixture
def linear_state_id() -> str:
    return f"state-{uuid4().hex[:8]}"


@pytest.fixture
def linear_issue_id() -> str:
    return f"issue-{uuid4().hex[:8]}"


@pytest.fixture
def linear_identifier() -> str:
    return f"MNT-{fake.random_int(min=1, max=999)}"


@pytest.fixture
def linear_graphql_response_success(linear_issue_id: str, linear_identifier: str) -> dict:
    return {
        "data": {
            "issueCreate": {
                "success": True,
                "issue": {
                    "id": linear_issue_id,
                    "identifier": linear_identifier,
                    "title": fake.sentence(nb_words=4),
                },
            }
        }
    }


@pytest.fixture
def llm_processed_data() -> dict:
    return {
        "title": fake.sentence(nb_words=4),
        "description": fake.paragraph(nb_sentences=3),
        "technical_requirements": fake.paragraph(nb_sentences=2),
        "acceptance_criteria": fake.paragraph(nb_sentences=2),
        "project_name": "demetra",
    }


@pytest.fixture
def linear_ticket_data(linear_issue_id: str, linear_identifier: str) -> dict:
    return {
        "ticket_id": linear_issue_id,
        "identifier": linear_identifier,
        "title": fake.sentence(nb_words=4),
    }


@pytest.fixture
def create_test_user():
    async def _create(github_username="testuser", role="admin"):
        user_id = await create_user(
            github_id=f"git-{uuid4().hex[:8]}",
            github_username=github_username,
            email=f"{github_username}@example.com",
        )
        async with _get_connection() as conn:
            await conn.execute(text("UPDATE users SET role = :role WHERE id = :id"), {"role": role, "id": user_id})
            await conn.commit()
        user_data = await get_user_by_id(user_id)
        assert user_data is not None, f"User {user_id} not found after creation"
        return UserResponse(
            id=user_data["id"],
            github_username=user_data["github_username"],
            email=user_data["email"],
            role=user_data["role"],
        )

    return _create


@pytest.fixture
def create_test_session():
    async def _create(task_id="task-123", user_id=None, step="initial"):
        await upsert_pending_session(
            task_id=task_id, session_id=f"sess-{uuid4().hex[:8]}", user_id=user_id, name="Test Session"
        )
        if step != "initial":
            async with _get_connection() as conn:
                await conn.execute(
                    text("UPDATE sessions SET step = :step WHERE task_id = :task_id"),
                    {"step": step, "task_id": task_id},
                )
                await conn.commit()

    return _create


@pytest.fixture
async def mock_graphql_request(
    linear_graphql_response_success: dict,
) -> AsyncGenerator[AsyncMock]:
    with patch(
        "demetra.services.linear.graphql_request",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = linear_graphql_response_success
        yield mock


@pytest.fixture
async def mock_openrouter(llm_processed_data: dict) -> AsyncGenerator[AsyncMock]:
    with patch(
        "demetra.services.llm.openrouter.process_text_with_openrouter",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = llm_processed_data
        yield mock


@pytest.fixture
async def mock_create_linear_ticket(
    linear_ticket_data: dict,
) -> AsyncGenerator[AsyncMock]:
    with patch(
        "demetra.services.linear.create_linear_ticket",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = linear_ticket_data
        yield mock


@pytest.fixture
def linear_settings(linear_team_id: str, linear_state_id: str):
    return {
        "team_id": linear_team_id,
        "states": {
            "todo": linear_state_id,
        },
    }


@pytest.fixture
async def mock_linear_settings(linear_settings: dict):
    with patch("demetra.services.linear.LINEAR", linear_settings):
        yield


@pytest.fixture
def linear_task_data() -> dict:
    identifier = f"MNT-{fake.random_int(min=1, max=999)}"
    return {
        "id": f"issue-{uuid4().hex[:8]}",
        "identifier": identifier,
        "url": f"https://linear.app/manti-by/issue/{identifier}",
        "title": fake.sentence(nb_words=4),
        "description": fake.paragraph(nb_sentences=2),
        "priority": fake.random_int(min=1, max=4),
        "createdAt": fake.date_time().isoformat(),
        "branchName": f"feature/{fake.slug()}",
        "project": {"id": f"project-{uuid4().hex[:8]}", "name": fake.word()},
        "state": {"name": "todo"},
        "comments": {"nodes": []},
        "labels": {"nodes": []},
    }


@pytest.fixture
def linear_task_data_with_labels(linear_task_data_demetra: dict) -> dict:
    linear_task_data_demetra.update(
        {
            "labels": {
                "nodes": [
                    {"id": "label-1", "name": "bug"},
                    {"id": "label-2", "name": "frontend"},
                ]
            }
        }
    )
    return linear_task_data_demetra


@pytest.fixture
def linear_task_data_demetra(linear_task_data: dict) -> dict:
    linear_task_data.update({"project": {"id": "linear-proj-demetra", "name": "demetra"}})
    return linear_task_data


@pytest.fixture
def linear_task_data_with_comments(linear_task_data_demetra: dict) -> dict:
    linear_task_data_demetra.update(
        {
            "comments": {
                "nodes": [
                    {
                        "id": "comment-1",
                        "body": "First question from the team?",
                        "resolvedAt": None,
                        "createdAt": "2026-01-01T00:00:00Z",
                        "user": {"name": "Test User"},
                        "children": {
                            "edges": [
                                {
                                    "node": {
                                        "id": "reply-1",
                                        "body": "Answer to first question",
                                        "createdAt": "2026-01-01T01:00:00Z",
                                        "user": {"name": "Another User"},
                                    }
                                }
                            ]
                        },
                    },
                    {
                        "id": "comment-2",
                        "body": "Second question about the implementation?",
                        "resolvedAt": None,
                        "createdAt": "2026-01-02T00:00:00Z",
                        "user": {"name": "Test User"},
                        "children": {"edges": []},
                    },
                ]
            }
        }
    )
    return linear_task_data_demetra


@pytest.fixture
def graphql_todo_issues_response_with_comments(linear_task_data_with_comments: dict) -> dict:
    return {"data": {"issues": {"nodes": [linear_task_data_with_comments]}}}


@pytest.fixture
def graphql_todo_issues_response_with_labels(linear_task_data_with_labels: dict) -> dict:
    return {"data": {"issues": {"nodes": [linear_task_data_with_labels]}}}


@pytest.fixture
def linear_task(linear_task_data: dict):
    return LinearTask(
        id=linear_task_data["id"],
        identifier=linear_task_data["identifier"],
        title=linear_task_data["title"],
        description=linear_task_data["description"],
        priority=linear_task_data["priority"],
        created_at=linear_task_data["createdAt"],
        project_name=linear_task_data["project"]["name"],
        linear_project_id=linear_task_data["project"].get("id"),
        tags=[n["name"] for n in linear_task_data.get("labels", {}).get("nodes", []) if n.get("name")],
        url=linear_task_data["url"],
    )


@pytest.fixture
def graphql_todo_issues_response(linear_task_data: dict) -> dict:
    return {"data": {"issues": {"nodes": [linear_task_data]}}}


@pytest.fixture
def graphql_todo_issues_response_demetra(linear_task_data_demetra: dict) -> dict:
    return {"data": {"issues": {"nodes": [linear_task_data_demetra]}}}


@pytest.fixture
def graphql_todo_issues_multiple_response() -> dict:
    tasks = []
    for _ in range(2):
        tasks.append(
            {
                "id": f"issue-{uuid4().hex[:8]}",
                "identifier": f"MNT-{fake.random_int(min=1, max=999)}",
                "title": fake.sentence(nb_words=4),
                "description": fake.paragraph(nb_sentences=2),
                "priority": fake.random_int(min=1, max=4),
                "createdAt": fake.date_time().isoformat(),
                "branchName": f"feature/{fake.slug()}",
                "project": {"name": fake.word()},
                "state": {"name": "todo"},
                "comments": {"nodes": []},
                "labels": {"nodes": []},
            }
        )
    return {"data": {"issues": {"nodes": tasks}}}


@pytest.fixture
def graphql_todo_issues_multiple_response_demetra() -> dict:
    tasks = []
    for _ in range(2):
        tasks.append(
            {
                "id": f"issue-{uuid4().hex[:8]}",
                "identifier": f"MNT-{fake.random_int(min=1, max=999)}",
                "title": fake.sentence(nb_words=4),
                "description": fake.paragraph(nb_sentences=2),
                "priority": fake.random_int(min=1, max=4),
                "createdAt": fake.date_time().isoformat(),
                "branchName": f"feature/{fake.slug()}",
                "project": {"name": "demetra"},
                "state": {"name": "todo"},
                "comments": {"nodes": []},
                "labels": {"nodes": []},
            }
        )
    return {"data": {"issues": {"nodes": tasks}}}


@pytest.fixture
def graphql_empty_response() -> dict:
    return {"data": {"issues": {"nodes": []}}}


@pytest.fixture
def graphql_update_success_response() -> dict:
    return {
        "data": {
            "issueUpdate": {
                "success": True,
                "issue": {
                    "id": f"issue-{uuid4().hex[:8]}",
                    "state": {"id": f"state-{uuid4().hex[:8]}", "name": fake.word()},
                },
            }
        }
    }


@pytest.fixture
def linear_full_settings(linear_team_id: str, linear_state_id: str) -> dict:
    return {
        "team_id": linear_team_id,
        "default_state": linear_state_id,
        "default_project": "project-123",
        "feature_label_id": "label-123",
        "backend_label_id": "label-backend",
        "frontend_label_id": "label-frontend",
        "states": {"todo": linear_state_id, "in_review": "state-review"},
        "projects": {},
        "api_url": "",
        "client_id": None,
        "client_secret": None,
        "oauth_scope": "",
        "oauth_token_url": "",
        "service_name": "",
    }


@pytest.fixture
def mock_linked_projects():
    return {"demetra": (str(uuid4()), str(uuid4()))}


@pytest.fixture
def graphql_comment_success_response() -> dict:
    return {
        "data": {
            "commentCreate": {
                "success": True,
                "comment": {
                    "id": f"comment-{uuid4().hex[:8]}",
                    "body": fake.sentence(),
                },
            }
        }
    }


@pytest.fixture
def graphql_comment_failure_response() -> dict:
    return {
        "data": {
            "commentCreate": {
                "success": False,
            }
        }
    }


@pytest.fixture
def graphql_create_ticket_success_response(linear_issue_id: str, linear_identifier: str) -> dict:
    return {
        "data": {
            "issueCreate": {
                "success": True,
                "issue": {
                    "id": linear_issue_id,
                    "identifier": linear_identifier,
                    "title": "Test ticket",
                },
            }
        }
    }


@pytest.fixture
def graphql_create_ticket_failure_response() -> dict:
    return {
        "data": {
            "issueCreate": {
                "success": False,
            }
        }
    }


@pytest.fixture
def graphql_create_ticket_no_issue_response() -> dict:
    return {
        "data": {
            "issueCreate": {
                "success": True,
            }
        }
    }


@pytest.fixture
def graphql_get_issue_by_id_response_with_comments(linear_task_data_with_comments: dict) -> dict:
    return {"data": {"issue": linear_task_data_with_comments}}


@pytest.fixture
def graphql_get_issue_by_id_not_found_response() -> dict:
    return {"data": {"issue": None}}


@pytest.fixture
def db_task_id() -> str:
    return f"TASK-{fake.random_int(min=100, max=999)}"


@pytest.fixture
def db_session_id() -> str:
    return f"session-{uuid4().hex[:8]}"


@pytest.fixture
def db_build_plan() -> str:
    return fake.text(max_nb_chars=100)


@pytest.fixture
def jwt_settings() -> dict:
    return {
        "secret_key": "test_secret_key",
        "algorithm": "HS256",
        "expiration_days": 14,
    }


@pytest.fixture
def github_oauth_settings() -> dict:
    return {
        "client_id": "test_client_id",
        "client_secret": "test_client_secret",
        "redirect_uri": "https://example.com/callback",
        "oauth_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "user_url": "https://api.github.com/user",
    }


@pytest.fixture
def github_settings(github_oauth_settings: dict) -> dict:
    return {
        "path": "/usr/bin/gh",
        "oauth": github_oauth_settings,
        "webhook": {"secret": None},
        "token": None,
    }


@pytest.fixture
def mock_jwt_settings(jwt_settings: dict):
    with patch("demetra.services.auth.JWT", jwt_settings):
        yield


@pytest.fixture
def mock_github_oauth_settings(github_settings: dict):
    with patch("demetra.services.auth.GITHUB", github_settings):
        yield


@pytest.fixture
def mock_user() -> UserResponse:
    return UserResponse(
        id="test_user_id",
        github_username="testuser",
        email="test@example.com",
        role="admin",
    )


@pytest.fixture
def auth_cookie() -> dict:
    with patch(
        "demetra.services.auth.JWT",
        {
            "secret_key": "test_secret_key",
            "algorithm": "HS256",
            "expiration_days": 14,
        },
    ):
        with patch(
            "demetra.services.auth.get_jwt_token",
            new_callable=AsyncMock,
            return_value={
                "token": "test_token",
                "user_id": "test_user_id",
                "expires_at": "2099-01-01T00:00:00+00:00",
            },
        ):
            token, _ = create_jwt_token("test_user_id")
            return {"auth_token": token}


@contextmanager
def patch_get_current_user(user: UserResponse):
    with ExitStack() as stack:
        patches = [
            patch("demetra.services.auth.get_current_user", new_callable=AsyncMock),
            patch("demetra.api.watcher.get_current_user", new_callable=AsyncMock),
        ]
        for p in patches:
            mock = stack.enter_context(p)
            mock.return_value = user
        yield


@pytest.fixture
def authenticated_client(mock_user: UserResponse, auth_cookie: dict):
    with patch_get_current_user(mock_user):
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies = auth_cookie
        yield client


@pytest.fixture
def cross_user_client(mock_user: UserResponse, auth_cookie: dict):
    other_user = UserResponse(
        id="other_user_id",
        github_username="otheruser",
        email="other@example.com",
        role="user",
    )
    with patch_get_current_user(other_user):
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies = auth_cookie
        yield client


@pytest.fixture
def authenticated_client_no_exception(mock_user: UserResponse, auth_cookie: dict):
    with patch_get_current_user(mock_user):
        client = TestClient(app, raise_server_exceptions=True)
        client.cookies = auth_cookie
        yield client
