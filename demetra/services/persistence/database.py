import asyncio
import json
import logging
import re
import threading
from collections.abc import AsyncGenerator, Collection, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Column, Insert, and_, case, create_engine, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from demetra.library.constants import FASTTRACK_LABEL, FULLFLOW_LABEL
from demetra.library.models import (
    Chat,
    ChatMessage,
    ChatMessageKind,
    LinearTask,
    Message,
    MessageSource,
    ModelPrice,
    Project,
    Session,
    SessionHistory,
    SessionResumeState,
    SessionState,
    Task,
    TaskKind,
    TokenUsage,
    ToolUsage,
    WaitlistEntryUpdate,
    empty_feedback_loops,
)
from demetra.library.tables import (
    agent_sessions,
    allowlist_entries,
    chats,
    jwt_tokens,
    linear_tasks,
    messages,
    oauth_tokens,
    project_environments,
    projects,
    session_history,
    session_tool_usage,
    sessions,
    tasks,
    users,
    waitlist_entries,
)
from demetra.library.types import FeedbackLoops
from demetra.services.persistence.status_bus import deleted_session_state, publish_session_status
from demetra.services.pricing import calculate_cost
from demetra.settings import DATABASE


logger = logging.getLogger(__name__)


_engine_cache: dict[tuple[int, str], AsyncEngine] = {}
_cache_lock = threading.Lock()

SAFE_TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def get_async_engine(db_name: str | None = None, echo: bool = False) -> AsyncEngine:
    """Create an async SQLAlchemy engine for the given database.

    Uses asyncpg over PostgreSQL with autocommit isolation and connection
    pinging.

    Args:
        db_name: Optional database name; defaults to the configured
            ``DATABASE["name"]``.
        echo: Whether to log SQL statements.

    Returns:
        AsyncEngine: The configured async engine.
    """
    database = db_name if db_name else DATABASE["name"]
    url = f"postgresql+asyncpg://{DATABASE['user']}:{DATABASE['password']}@{DATABASE['host']}:{DATABASE['port']}/{database}"
    return create_async_engine(
        url,
        echo=echo,
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,
    )


def get_async_session_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session maker bound to the given engine.

    Args:
        engine: The async engine to bind.

    Returns:
        async_sessionmaker[AsyncSession]: A factory for AsyncSession objects.
    """
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def get_db_session(
    engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession]:
    """Yield a database session as an async context manager.

    Args:
        engine: The async engine to create the session from.

    Yields:
        AsyncSession: An open async session.
    """
    async_session_maker = get_async_session_maker(engine)
    async with async_session_maker() as session:
        yield session


def get_sync_engine(db_name: str | None = None, echo: bool = False):
    """Create a synchronous SQLAlchemy engine for the given database.

    Uses psycopg over PostgreSQL.

    Args:
        db_name: Optional database name; defaults to the configured
            ``DATABASE["name"]``.
        echo: Whether to log SQL statements.

    Returns:
        Engine: The configured sync engine.
    """
    database = db_name if db_name else DATABASE["name"]
    url = f"postgresql+psycopg://{DATABASE['user']}:{DATABASE['password']}@{DATABASE['host']}:{DATABASE['port']}/{database}"
    return create_engine(url, echo=echo)


async def get_cached_engine(db_name: str | None = None) -> AsyncEngine:
    """Return a per-event-loop cached async engine, creating it on first use.

    Engines are cached keyed by the running event loop and database name.

    Args:
        db_name: Optional database name; defaults to the configured
            ``DATABASE["name"]``.

    Returns:
        AsyncEngine: The cached async engine.
    """
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, db_name or "default")
    if key not in _engine_cache:
        with _cache_lock:
            if key not in _engine_cache:
                _engine_cache[key] = get_async_engine(db_name=db_name)
    return _engine_cache[key]


@asynccontextmanager
async def get_connection(db_name: str | None = None) -> AsyncGenerator[AsyncSession]:
    """Yield a session from the cached engine as an async context manager.

    Args:
        db_name: Optional database name; defaults to the configured
            ``DATABASE["name"]``.

    Yields:
        AsyncSession: An open async session.
    """
    engine = await get_cached_engine(db_name)
    async_session_maker = get_async_session_maker(engine)
    async with async_session_maker() as session:
        yield session


@asynccontextmanager
async def get_transaction(db_name: str | None = None) -> AsyncGenerator[AsyncSession]:
    """Yield a session running inside an explicitly opened transaction.

    The application engine runs at ``AUTOCOMMIT`` isolation, where
    ``session.begin()`` is a no-op and every statement commits immediately.
    This manager issues the transaction control itself (``BEGIN`` /
    ``COMMIT`` / ``ROLLBACK``), so the yielded block runs atomically.

    Args:
        db_name: Optional database name; defaults to the configured
            ``DATABASE["name"]``.

    Yields:
        AsyncSession: A session inside an open transaction.
    """
    async with get_connection(db_name=db_name) as connection:
        await connection.execute(text("BEGIN"))
        try:
            yield connection
        except BaseException:
            await connection.execute(text("ROLLBACK"))
            raise
        else:
            await connection.execute(text("COMMIT"))


async def init_db() -> None:
    """Verify database connectivity with a trivial query."""
    async with get_connection() as connection:
        await connection.execute(text("SELECT 1"))


def _task_from_row(row) -> Task:
    """Convert a ``tasks`` row into a Task dataclass.

    Args:
        row: A SQLAlchemy row carrying the ``tasks`` columns.

    Returns:
        Task: The mapped task record.
    """
    return Task(
        id=row.id,
        kind=row.kind,
        identifier=row.identifier,
        title=row.title,
        description=row.description or "",
        priority=row.priority or 0,
        state=row.state,
        url=row.url,
        tags=list(row.tags or []),
        project_id=row.project_id,
        project_name=getattr(row, "project_name", None),
        user_id=row.user_id,
        created_at=row.created_at.isoformat() if row.created_at else None,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
    )


def _message_from_row(row) -> Message:
    """Convert a ``messages`` row into a Message dataclass.

    Args:
        row: A SQLAlchemy row carrying the ``messages`` columns.

    Returns:
        Message: The mapped message record.
    """
    return Message(
        id=row.id,
        task_id=row.task_id,
        parent_id=row.parent_id,
        related_id=row.related_id,
        source=row.source or "chat",
        external_id=row.external_id,
        author_id=row.author_id,
        author_name=row.author_name,
        is_system=bool(row.is_system),
        is_added_to_context=bool(row.is_added_to_context),
        kind=row.kind or "message",
        body=row.body,
        created_at=row.created_at.isoformat(),
    )


async def ensure_task(
    *,
    task_id: str,
    kind: TaskKind,
    identifier: str | None = None,
    title: str | None = None,
    description: str | None = None,
    priority: int = 0,
    state: str | None = None,
    url: str | None = None,
    tags: list[str] | None = None,
    project_id: str | None = None,
    user_id: str | None = None,
) -> None:
    """Create a task row when it does not exist yet.

    The row is left untouched when the task is already known, so callers can
    use this to guarantee the presence of a task before referencing it.

    Args:
        task_id: The task id, e.g. a Linear issue uuid or ``CH-<id>``.
        kind: The task kind, ``"linear"`` or ``"chat"``.
        identifier: Optional human-readable identifier.
        title: Optional task title.
        description: Optional task description.
        priority: Optional task priority.
        state: Optional task state.
        url: Optional external url.
        tags: Optional task tags.
        project_id: Optional owning project id.
        user_id: Optional owning user id.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            text(
                """
                INSERT INTO tasks (id, kind, identifier, title, description, priority, state, url, tags, project_id, user_id, created_at, updated_at)
                VALUES (
                    :id,
                    :kind,
                    :identifier,
                    :title,
                    :description,
                    :priority,
                    :state,
                    :url,
                    CAST(:tags AS jsonb),
                    (SELECT p.id FROM projects p WHERE p.id = :project_id),
                    :user_id,
                    :created_at,
                    :updated_at
                )
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": task_id,
                "kind": kind,
                "identifier": identifier or task_id,
                "title": title or "",
                "description": description or "",
                "priority": priority,
                "state": state,
                "url": url,
                "tags": json.dumps(list(tags or [])),
                "project_id": project_id,
                "user_id": user_id,
                "created_at": now,
                "updated_at": now,
            },
        )
        await connection.commit()


def _task_upsert_statement(values: dict, now: datetime) -> Insert:
    """Build the upsert statement of a generic task row.

    Args:
        values: The task columns to write, including the ``id`` key.
        now: The timestamp of this write.

    Returns:
        Insert: The upsert statement.
    """
    task_id = values["id"]
    payload = {
        "id": task_id,
        "kind": values.get("kind", "linear"),
        "identifier": values.get("identifier", task_id),
        "title": values.get("title", ""),
        "description": values.get("description", ""),
        "priority": values.get("priority", 0),
        "state": values.get("state"),
        "url": values.get("url"),
        "tags": values.get("tags", []),
        "project_id": select(projects.c.id).where(projects.c.id == values.get("project_id")).scalar_subquery(),
        "user_id": values.get("user_id"),
        "created_at": now,
        "updated_at": now,
    }
    statement = pg_insert(tasks).values(**payload)
    updatable = {key: getattr(statement.excluded, key) for key in values if key not in ("id", "created_at")}
    updatable["updated_at"] = statement.excluded.updated_at
    return statement.on_conflict_do_update(index_elements=[tasks.c.id], set_=updatable)


async def upsert_task(values: dict) -> Task:
    """Insert or update a generic task row and return the stored record.

    Only the supplied columns are written on conflict, so partial updates keep
    the values they do not mention. Columns the table requires are filled with
    a default on insert. The project id is resolved against the ``projects``
    table, so a project that no longer exists is stored as NULL instead of
    violating the foreign key. The modification time is refreshed on every
    write, while the creation time is preserved.

    Args:
        values: The task columns to write, including the ``id`` key.

    Returns:
        Task: The stored task record.
    """
    statement = _task_upsert_statement(values=values, now=datetime.now(UTC))
    async with get_connection() as connection:
        result = await connection.execute(statement.returning(tasks))
        row = result.fetchone()
        await connection.commit()
    return _task_from_row(row)


async def upsert_task_with_linear(values: dict, linear_values: dict) -> Task:
    """Insert or update a task and its Linear subtype in a single transaction.

    Both rows are written inside one transaction, so a failure in either write
    rolls the other one back and never leaves a task without its Linear
    subtype.

    Args:
        values: The task columns to write, including the ``id`` key.
        linear_values: The ``linear_tasks`` columns to write.

    Returns:
        Task: The stored task record.
    """
    statement = _task_upsert_statement(values=values, now=datetime.now(UTC))
    linear_statement = _linear_task_upsert_statement(values=linear_values)
    async with get_transaction() as connection:
        result = await connection.execute(statement.returning(tasks))
        row = result.fetchone()
        await connection.execute(linear_statement)
    return _task_from_row(row)


async def list_linked_linear_projects() -> list[dict[str, str]]:
    """Return the projects linked to Linear by their Linear project id.

    The identity of every project comes with its Linear project id, so the
    issues of a Linear project are stored under the project that owns the link
    instead of a project that happens to share its name.

    Returns:
        list[dict[str, str]]: One entry per project with its
            ``linear_project_id``, ``id`` and ``user_id``.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(projects.c.linear_project_id, projects.c.id, projects.c.user_id).where(
                projects.c.linear_project_id.is_not(None)
            )
        )
        rows = result.fetchall()
    return [
        {"linear_project_id": row.linear_project_id, "id": row.id, "user_id": row.user_id}
        for row in rows
        if row.linear_project_id
    ]


async def list_name_only_linear_projects() -> list[dict[str, str]]:
    """Return the projects linked to Linear by name only.

    A Demetra project can be linked to a Linear project by name only. The
    backfill resolves the missing Linear id of those projects through the
    Linear API and needs their identity to store their issues.

    Returns:
        list[dict[str, str]]: One entry per project with its ``name``, ``id``
            and ``user_id``.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(projects.c.name, projects.c.id, projects.c.user_id).where(projects.c.linear_project_id.is_(None))
        )
        rows = result.fetchall()
    return [{"name": row.name, "id": row.id, "user_id": row.user_id} for row in rows]


async def get_task(task_id: str) -> Task | None:
    """Return a task by its id.

    Args:
        task_id: The task id.

    Returns:
        Task | None: The task record, or None when it does not exist.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(tasks).where(tasks.c.id == task_id))
        row = result.fetchone()
    return _task_from_row(row) if row else None


def _linear_task_upsert_statement(values: dict) -> Insert:
    """Build the upsert statement of a Linear-specific task row.

    Args:
        values: The ``linear_tasks`` columns to write, including ``task_id``.

    Returns:
        Insert: The upsert statement.
    """
    statement = pg_insert(linear_tasks).values(**values)
    updatable = {key: getattr(statement.excluded, key) for key in values if key != "task_id"}
    return statement.on_conflict_do_update(index_elements=[linear_tasks.c.task_id], set_=updatable)


async def upsert_linear_task(values: dict) -> None:
    """Insert or update the Linear-specific columns of a task.

    Args:
        values: The ``linear_tasks`` columns to write, including ``task_id``.
    """
    statement = _linear_task_upsert_statement(values)
    async with get_connection() as connection:
        await connection.execute(statement)
        await connection.commit()


async def get_linear_task(task_id: str) -> LinearTask | None:
    """Return a Linear-backed task by its id.

    Args:
        task_id: The task id, which is the Linear issue uuid.

    Returns:
        LinearTask | None: The task record, or None when it is not a Linear
            task or does not exist.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(tasks, linear_tasks)
            .join(linear_tasks, linear_tasks.c.task_id == tasks.c.id)
            .where(tasks.c.id == task_id)
        )
        row = result.fetchone()
    if row is None:
        return None
    task = _task_from_row(row)
    return LinearTask(
        id=task.id,
        identifier=task.identifier,
        title=task.title,
        description=task.description,
        priority=task.priority,
        state=task.state,
        url=task.url,
        tags=task.tags,
        project_id=task.project_id,
        project_name=task.project_name,
        user_id=task.user_id,
        created_at=task.created_at,
        updated_at=task.updated_at,
        linear_issue_id=row.linear_issue_id,
        linear_identifier=row.linear_identifier,
        linear_state_id=row.linear_state_id,
        linear_state_name=row.linear_state_name,
        linear_project_id=row.linear_project_id,
        branch_name=row.branch_name,
    )


async def _insert_message(
    connection: AsyncSession,
    *,
    task_id: str,
    body: str,
    kind: ChatMessageKind,
    source: MessageSource,
    author_id: str | None = None,
    author_name: str | None = None,
    is_system: bool = False,
    parent_id: str | None = None,
    related_id: str | None = None,
    external_id: str | None = None,
) -> Message:
    """Insert a message row on an open connection.

    The task is not created here: a caller that appends to an existing task
    must fail on the foreign key when the task is gone instead of recreating
    it.

    Args:
        connection: The open database session.
        task_id: The task the message belongs to.
        body: The message body.
        kind: The message kind.
        source: The message source, ``"chat"`` or ``"linear"``.
        author_id: Optional Demetra user id of the author.
        author_name: Optional display name of the author.
        is_system: Whether the message was produced by the system.
        parent_id: Optional parent message id for threaded replies.
        related_id: Optional id of the question an answer replies to.
        external_id: Optional external identifier, e.g. a Linear comment id.

    Returns:
        Message: The stored message record.
    """
    message_id = str(uuid4())
    now = datetime.now(UTC)
    await connection.execute(
        insert(messages).values(
            id=message_id,
            task_id=task_id,
            parent_id=parent_id,
            related_id=related_id,
            source=source,
            external_id=external_id,
            author_id=author_id,
            author_name=author_name,
            is_system=is_system,
            kind=kind,
            body=body,
            created_at=now,
        )
    )
    return Message(
        id=message_id,
        task_id=task_id,
        parent_id=parent_id,
        related_id=related_id,
        source=source,
        external_id=external_id,
        author_id=author_id,
        author_name=author_name,
        is_system=is_system,
        kind=kind,
        body=body,
        created_at=now.isoformat(),
    )


async def post_message(
    *,
    task_id: str,
    body: str,
    kind: ChatMessageKind = "message",
    source: MessageSource = "chat",
    author_id: str | None = None,
    author_name: str | None = None,
    is_system: bool = False,
    parent_id: str | None = None,
    related_id: str | None = None,
    external_id: str | None = None,
    create_task: bool = True,
) -> Message:
    """Append a message to a task's conversation.

    Args:
        task_id: The task the message belongs to.
        body: The message body.
        kind: The message kind.
        source: The message source, ``"chat"`` or ``"linear"``.
        author_id: Optional Demetra user id of the author.
        author_name: Optional display name of the author.
        is_system: Whether the message was produced by the system.
        parent_id: Optional parent message id for threaded replies.
        related_id: Optional id of the question an answer replies to.
        external_id: Optional external identifier, e.g. a Linear comment id.
        create_task: Whether a missing task is created before the message is
            stored. Callers that append to an existing task pass False, so a
            deleted task is not recreated by the append.

    Returns:
        Message: The stored message record.
    """
    if create_task:
        await ensure_task(task_id=task_id, kind="linear" if source == "linear" else "chat")
    async with get_connection() as connection:
        message = await _insert_message(
            connection,
            task_id=task_id,
            body=body,
            kind=kind,
            source=source,
            author_id=author_id,
            author_name=author_name,
            is_system=is_system,
            parent_id=parent_id,
            related_id=related_id,
            external_id=external_id,
        )
        await connection.commit()
    return message


async def upsert_message(
    *,
    task_id: str,
    body: str,
    external_id: str,
    kind: ChatMessageKind = "comment",
    source: MessageSource = "linear",
    author_id: str | None = None,
    author_name: str | None = None,
    parent_id: str | None = None,
    created_at: datetime | None = None,
) -> Message:
    """Insert or update a mirrored message keyed by its external id.

    Args:
        task_id: The task the message belongs to.
        body: The message body.
        external_id: The external identifier, e.g. a Linear comment id.
        kind: The message kind.
        source: The message source.
        author_id: Optional Demetra user id of the author.
        author_name: Optional display name of the author.
        parent_id: Optional parent message id for threaded replies.
        created_at: Optional creation timestamp of the external message.

    Returns:
        Message: The stored message record.
    """
    now = datetime.now(UTC)
    await ensure_task(task_id=task_id, kind="linear" if source == "linear" else "chat")
    statement = pg_insert(messages).values(
        id=str(uuid4()),
        task_id=task_id,
        parent_id=parent_id,
        source=source,
        external_id=external_id,
        author_id=author_id,
        author_name=author_name,
        is_system=False,
        kind=kind,
        body=body,
        created_at=created_at or now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[messages.c.external_id],
        index_where=text("external_id IS NOT NULL"),
        set_={
            "task_id": statement.excluded.task_id,
            "parent_id": statement.excluded.parent_id,
            "author_name": statement.excluded.author_name,
            "body": statement.excluded.body,
        },
    )
    async with get_connection() as connection:
        result = await connection.execute(statement.returning(messages))
        row = result.fetchone()
        await connection.commit()
    return _message_from_row(row)


async def list_messages(task_id: str, *, source: MessageSource | None = None) -> list[Message]:
    """Return a task's messages in recording order.

    Args:
        task_id: The task id.
        source: Optional source filter, ``"chat"`` or ``"linear"``.

    Returns:
        list[Message]: The task messages, oldest first.
    """
    query = select(messages).where(messages.c.task_id == task_id)
    if source is not None:
        query = query.where(messages.c.source == source)
    async with get_connection() as connection:
        result = await connection.execute(query.order_by(messages.c.created_at, messages.c.id))
        rows = result.fetchall()
    return [_message_from_row(row) for row in rows]


def split_task_name(name: str) -> tuple[str, str]:
    """Split a session display name into its identifier and title.

    Args:
        name: The display name, e.g. ``"MNT-312: Add auth"``.

    Returns:
        tuple[str, str]: The identifier and the title.
    """
    identifier, separator, title = name.partition(": ")
    if not separator:
        stripped = name.strip()
        return stripped, stripped
    return identifier.strip(), title.strip()


async def upsert_pending_session(
    task_id: str,
    session_id: str | None,
    project_id: str | None = None,
    user_id: str | None = None,
    name: str | None = None,
    linear_link: str | None = None,
    kind: TaskKind = "linear",
) -> Session:
    """Create or update a pending session row for a task.

    Inserts a session in the ``initial`` step or, on conflict, refreshes the
    mutable fields while preserving the existing step. The referenced task row
    is created first so the session always points at a known task.

    The session status is broadcast after the commit, so a watcher that was
    opened before the row existed receives the ``initial`` status instead of
    waiting for the first step transition.

    Args:
        task_id: The task identifier.
        session_id: The opencode session id; a falsy id is stored as NULL.
        project_id: Optional project id the session belongs to.
        user_id: Optional user id the session belongs to.
        name: Optional display name for the session.
        linear_link: Optional link to the Linear issue.
        kind: The task kind, ``"linear"`` or ``"chat"``.

    Returns:
        Session: The created or updated session record.

    Raises:
        BaseException: When the database returns no row.
    """
    now = datetime.now(UTC)
    identifier, title = split_task_name(name or "")
    await ensure_task(
        task_id=task_id,
        kind=kind,
        identifier=identifier or task_id,
        title=title,
        project_id=project_id,
        user_id=user_id,
        url=linear_link,
    )
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                INSERT INTO sessions (task_id, name, session_id, build_plan, posted_to_linear, step, project_id, user_id, run_attempts, listener_attempts, pr_link, linear_link, created_at, updated_at)
                VALUES (:task_id, :name, :session_id, :build_plan, :posted_to_linear, :step, :project_id, :user_id, :run_attempts, :listener_attempts, :pr_link, :linear_link, :created_at, :updated_at)
                ON CONFLICT (task_id) DO UPDATE SET
                    name = COALESCE(NULLIF(EXCLUDED.name, ''), sessions.name),
                    session_id = COALESCE(NULLIF(EXCLUDED.session_id, ''), sessions.session_id),
                    step = sessions.step,
                    active_steps = '[]'::jsonb,
                    project_id = COALESCE(EXCLUDED.project_id, sessions.project_id),
                    user_id = COALESCE(EXCLUDED.user_id, sessions.user_id),
                    linear_link = COALESCE(EXCLUDED.linear_link, sessions.linear_link),
                    updated_at = EXCLUDED.updated_at
                RETURNING task_id, name, session_id, build_plan, posted_to_linear, step, is_research, project_id, user_id, run_attempts, listener_attempts, review_attempts, pr_link, linear_link, research_report, test_plan, test_plan_posted, labels, created_at, updated_at
                """
            ),
            {
                "task_id": task_id,
                "name": name if name else "",
                "session_id": session_id or None,
                "build_plan": "",
                "posted_to_linear": False,
                "step": "initial",
                "project_id": project_id,
                "user_id": user_id,
                "run_attempts": 0,
                "listener_attempts": 0,
                "pr_link": None,
                "linear_link": linear_link,
                "created_at": now,
                "updated_at": now,
            },
        )
        row = result.fetchone()
        await connection.commit()

    if row is None:
        raise BaseException

    await _broadcast_session_state(task_id=task_id)

    return Session(
        task_id=row.task_id,
        name=row.name,
        session_id=row.session_id,
        build_plan=row.build_plan,
        posted_to_linear=bool(row.posted_to_linear),
        step=row.step or "initial",
        is_research=bool(row.is_research),
        project_id=row.project_id,
        user_id=row.user_id,
        run_attempts=row.run_attempts,
        listener_attempts=row.listener_attempts,
        review_attempts=row.review_attempts,
        pr_link=row.pr_link,
        linear_link=row.linear_link,
        research_report=row.research_report,
        test_plan=row.test_plan,
        test_plan_posted=bool(row.test_plan_posted),
        labels=[label for label in (row.labels or []) if isinstance(label, str)],
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


async def increment_run_attempts(task_id: str) -> int:
    """Increment the run attempt counter for a session.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The updated run attempt count, or 0 when the session is missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET run_attempts = run_attempts + 1, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING run_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.run_attempts if row else 0


async def mark_attempts_exhausted(task_id: str) -> None:
    """Record that a session's exhaustion transition completed successfully.

    Called only after the ticket was moved to Awaiting Input (or the chat status
    recorded), never when that update failed, so the marker distinguishes a
    completed transition from a stuck counter.

    Args:
        task_id: The Linear task identifier.
    """
    async with get_connection() as connection:
        await connection.execute(
            sessions.update()
            .where(sessions.c.task_id == task_id)
            .values(attempts_exhausted=True, updated_at=datetime.now(UTC))
        )
        await connection.commit()


async def reset_run_attempts(task_id: str) -> int:
    """Reset the run attempt counter for a session to zero and clear the exhaustion marker.

    Called when an exhausted task is moved back to ``TODO`` so a fresh attempt
    budget is granted instead of bouncing it straight back to Awaiting Input.
    The marker is cleared in the same statement so a later exhaustion has to be
    recorded again. The durable review-round counter is reset alongside, since
    a fresh lifecycle also grants a fresh review budget.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The reset run attempt count, or 0 when the session is missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET run_attempts = 0, attempts_exhausted = false, review_attempts = 0, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING run_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.run_attempts if row else 0


async def increment_review_attempts(task_id: str) -> int:
    """Increment the durable review-round counter for a session.

    Counts the review rounds whose comments were applied as the next build
    task, so the budget survives a workflow restart: a re-run resumes the
    stored count instead of starting from zero.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The updated review-round count, or 0 when the session is missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET review_attempts = review_attempts + 1, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING review_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.review_attempts if row else 0


async def reset_review_attempts(task_id: str) -> int:
    """Reset the durable review-round counter for a session to zero.

    Called when a review round's comments were deliberately skipped (manual
    mode) or a fresh lifecycle granted a new budget, renewing the review
    budget the same way the in-memory counter was renewed before.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The reset review-round count, or 0 when the session is missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET review_attempts = 0, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING review_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.review_attempts if row else 0


async def reset_listener_attempts(task_id: str) -> int:
    """Reset the listener attempt counter for a session to zero.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The reset listener attempt count, or 0 when the session is missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET listener_attempts = 0, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING listener_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.listener_attempts if row else 0


async def increment_listener_attempts(task_id: str) -> int:
    """Increment the listener attempt counter for a session.

    Args:
        task_id: The Linear task identifier.

    Returns:
        int: The updated listener attempt count, or 0 when the session is
            missing.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET listener_attempts = listener_attempts + 1, updated_at = :updated_at
                WHERE task_id = :task_id
                RETURNING listener_attempts
                """
            ),
            {
                "task_id": task_id,
                "updated_at": datetime.now(UTC),
            },
        )
        await connection.commit()
        row = result.fetchone()
    return row.listener_attempts if row else 0


async def create_session(task_id: str, session_id: str) -> Session:
    """Create a pending session row linking a task to an opencode session.

    Args:
        task_id: The Linear task identifier.
        session_id: The opencode session id.

    Returns:
        Session: The created session record.
    """
    return await upsert_pending_session(task_id=task_id, session_id=session_id)


async def get_session(task_id: str) -> Session | None:
    """Fetch the session record for a task, if it exists.

    Args:
        task_id: The Linear task identifier.

    Returns:
        Session | None: The session record, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(sessions).where(sessions.c.task_id == task_id))
        row = result.fetchone()

    if not row:
        return None

    return Session(
        task_id=row.task_id,
        name=row.name,
        session_id=row.session_id,
        build_plan=row.build_plan,
        posted_to_linear=bool(row.posted_to_linear),
        step=row.step or "initial",
        is_research=bool(row.is_research),
        project_id=row.project_id,
        user_id=row.user_id,
        run_attempts=row.run_attempts,
        listener_attempts=row.listener_attempts,
        review_attempts=row.review_attempts,
        pr_link=row.pr_link,
        linear_link=row.linear_link,
        research_report=row.research_report,
        test_plan=row.test_plan,
        test_plan_posted=bool(row.test_plan_posted),
        labels=[label for label in (row.labels or []) if isinstance(label, str)],
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


async def get_session_by_pr_link(pr_link: str) -> Session | None:
    """Fetch the session record associated with a pull request link.

    Args:
        pr_link: The PR link to look up.

    Returns:
        Session | None: The session record, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(sessions).where(sessions.c.pr_link == pr_link))
        row = result.fetchone()

    if not row:
        return None

    return Session(
        task_id=row.task_id,
        name=row.name,
        session_id=row.session_id,
        build_plan=row.build_plan,
        posted_to_linear=bool(row.posted_to_linear),
        step=row.step or "initial",
        is_research=bool(row.is_research),
        project_id=row.project_id,
        user_id=row.user_id,
        run_attempts=row.run_attempts,
        listener_attempts=row.listener_attempts,
        review_attempts=row.review_attempts,
        pr_link=row.pr_link,
        linear_link=row.linear_link,
        research_report=row.research_report,
        test_plan=row.test_plan,
        test_plan_posted=bool(row.test_plan_posted),
        labels=[label for label in (row.labels or []) if isinstance(label, str)],
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


async def save_session(
    task_id: str,
    build_plan: str,
    name: str | None = None,
    session_id: str | None = None,
    linear_link: str | None = None,
    kind: TaskKind = "linear",
) -> Session:
    """Persist a session with its build plan, advancing the step to ``plan``.

    Upserts the session row by task id and returns the resulting record. The
    referenced task row is created first so the session always points at a
    known task.

    Args:
        task_id: The task identifier.
        build_plan: The build plan markdown to store.
        name: Optional display name for the session.
        session_id: Optional opencode session id; an empty id is stored as NULL.
        linear_link: Optional link to the Linear issue.
        kind: The task kind, ``"linear"`` or ``"chat"``.

    Returns:
        Session: The saved session record.
    """
    now = datetime.now(UTC)
    identifier, title = split_task_name(name or "")
    await ensure_task(
        task_id=task_id,
        kind=kind,
        identifier=identifier or task_id,
        title=title,
        url=linear_link,
    )
    async with get_connection() as connection:
        await connection.execute(
            text(
                """
                INSERT INTO sessions (task_id, name, session_id, build_plan, posted_to_linear, step, project_id, user_id, run_attempts, listener_attempts, pr_link, linear_link, created_at, updated_at)
                VALUES (:task_id, :name, :session_id, :build_plan, :posted_to_linear, :step, :project_id, :user_id, :run_attempts, :listener_attempts, :pr_link, :linear_link, :created_at, :updated_at)
                ON CONFLICT (task_id) DO UPDATE SET
                    name = COALESCE(NULLIF(EXCLUDED.name, ''), sessions.name),
                    session_id = COALESCE(NULLIF(EXCLUDED.session_id, ''), sessions.session_id),
                    build_plan = EXCLUDED.build_plan,
                    step = EXCLUDED.step,
                    active_steps = '[]'::jsonb,
                    project_id = COALESCE(EXCLUDED.project_id, sessions.project_id),
                    user_id = COALESCE(EXCLUDED.user_id, sessions.user_id),
                    linear_link = COALESCE(EXCLUDED.linear_link, sessions.linear_link),
                    updated_at = EXCLUDED.updated_at
                """
            ),
            {
                "task_id": task_id,
                "name": name if name else "",
                "session_id": session_id or None,
                "build_plan": build_plan,
                "posted_to_linear": False,
                "step": "plan",
                "project_id": None,
                "user_id": None,
                "run_attempts": 0,
                "listener_attempts": 0,
                "pr_link": None,
                "linear_link": linear_link,
                "created_at": now,
                "updated_at": now,
            },
        )
        await connection.commit()

        result = await connection.execute(select(sessions).where(sessions.c.task_id == task_id))
        row = result.fetchone()

    await _broadcast_session_state(task_id=task_id)

    if row:
        return Session(
            task_id=row.task_id,
            name=row.name,
            session_id=row.session_id,
            build_plan=row.build_plan,
            posted_to_linear=bool(row.posted_to_linear),
            step=row.step or "initial",
            is_research=bool(row.is_research),
            project_id=row.project_id,
            user_id=row.user_id,
            run_attempts=row.run_attempts,
            listener_attempts=row.listener_attempts,
            review_attempts=row.review_attempts,
            pr_link=row.pr_link,
            linear_link=row.linear_link,
            research_report=row.research_report,
            test_plan=row.test_plan,
            test_plan_posted=bool(row.test_plan_posted),
            labels=[label for label in (row.labels or []) if isinstance(label, str)],
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )

    return Session(
        task_id=task_id,
        name=name,
        session_id=session_id,
        build_plan=build_plan,
        posted_to_linear=False,
        step="plan",
        is_research=False,
        project_id=None,
        user_id=None,
        run_attempts=0,
        listener_attempts=0,
        review_attempts=0,
        pr_link=None,
        linear_link=linear_link,
        research_report=None,
        created_at=now.isoformat(),
        updated_at=now.isoformat(),
    )


async def mark_session_posted(task_id: str) -> None:
    """Mark a session's build plan as posted to Linear.

    Args:
        task_id: The Linear task identifier.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            sessions.update().where(sessions.c.task_id == task_id).values(posted_to_linear=True, updated_at=now)
        )
        await connection.commit()


async def clear_session_build_plan(task_id: str) -> None:
    """Discard a session's saved build plan.

    Used when a plan must not be reused: a run that could not park the ticket
    leaves the plan persisted, and a later run would skip the plan step and
    build from questions that were never answered.

    Args:
        task_id: The task identifier.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            sessions.update().where(sessions.c.task_id == task_id).values(build_plan="", updated_at=now)
        )
        await connection.commit()


async def update_session_pr_link(task_id: str, pr_link: str) -> None:
    """Record the pull request link on a session.

    Args:
        task_id: The Linear task identifier.
        pr_link: The PR link to store.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            text(
                """
                UPDATE sessions
                SET pr_link = :pr_link, updated_at = :updated_at
                WHERE task_id = :task_id
                """
            ),
            {
                "task_id": task_id,
                "pr_link": pr_link,
                "updated_at": now,
            },
        )
        await connection.commit()


async def update_session_linear_link(task_id: str, linear_link: str) -> None:
    """Record the Linear issue link on a session.

    Args:
        task_id: The Linear task identifier.
        linear_link: The Linear issue link to store.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            text(
                """
                UPDATE sessions
                SET linear_link = :linear_link, updated_at = :updated_at
                WHERE task_id = :task_id
                """
            ),
            {
                "task_id": task_id,
                "linear_link": linear_link,
                "updated_at": now,
            },
        )
        await connection.commit()


async def update_session_research_report(task_id: str, research_report: str) -> bool:
    """Record the research report on a session.

    Args:
        task_id: The Linear task identifier.
        research_report: The research report markdown to store.

    Returns:
        bool: True when a row was updated, False when no session matched.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE sessions
                SET research_report = :research_report, updated_at = :updated_at
                WHERE task_id = :task_id
                """
            ),
            {
                "task_id": task_id,
                "research_report": research_report,
                "updated_at": now,
            },
        )
        await connection.commit()
        return getattr(result, "rowcount", 0) > 0


async def update_session_test_plan(task_id: str, test_plan: str | None) -> bool:
    """Store or clear a session's test plan.

    Clearing the plan also resets ``test_plan_posted``, so the next generated
    plan is posted to the ticket instead of being skipped as already posted.

    Args:
        task_id: The task identifier.
        test_plan: The test plan markdown to store, or None to clear the plan
            so the build does not read a plan from an earlier run.

    Returns:
        bool: True when a session row was updated, False when no session matched.
    """
    now = datetime.now(UTC)
    values: dict[str, object] = {"test_plan": test_plan, "updated_at": now}
    if test_plan is None:
        values["test_plan_posted"] = False
    async with get_connection() as connection:
        result = await connection.execute(sessions.update().where(sessions.c.task_id == task_id).values(**values))
        await connection.commit()
        return getattr(result, "rowcount", 0) > 0


async def mark_session_test_plan_posted(task_id: str) -> None:
    """Mark a session's test plan as posted to the ticket.

    Args:
        task_id: The task identifier.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            sessions.update().where(sessions.c.task_id == task_id).values(test_plan_posted=True, updated_at=now)
        )
        await connection.commit()


_FEEDBACK_LOOP_STEPS = ("build", "review", "lint", "test")


async def _get_feedback_loops(*, task_ids: list[str]) -> dict[str, FeedbackLoops]:
    """Count the review and test feedback loops recorded in a task's history.

    Loops are read from the recorded step order: a ``build`` row that directly
    follows a ``review`` row is one review loop, and a ``build`` row that
    follows a ``lint`` or ``test`` row is one test loop. Only ``kind='step'``
    and ``kind='invocation'`` rows carry workflow steps; ``kind='llm_call'``
    rows use prompt names and are ignored. Filtering to the loop steps means
    repeated review invocations or build retries in one round still collapse
    to a single transition.

    Args:
        task_ids: The task ids to count loops for.

    Returns:
        dict[str, FeedbackLoops]: Per-task ``{"review": n, "test": n}`` counts;
            tasks without a recorded loop are absent.
    """
    if not task_ids:
        return {}
    previous_step = func.lag(session_history.c.step).over(
        partition_by=session_history.c.task_id,
        order_by=[session_history.c.created_at, session_history.c.id],
    )
    step_rows = (
        select(
            session_history.c.task_id,
            session_history.c.step,
            previous_step.label("previous_step"),
        )
        .where(
            session_history.c.task_id.in_(task_ids),
            session_history.c.kind.in_(("invocation", "step")),
            session_history.c.step.in_(_FEEDBACK_LOOP_STEPS),
        )
        .subquery()
    )
    query = select(
        step_rows.c.task_id,
        func.count()
        .filter(and_(step_rows.c.step == "build", step_rows.c.previous_step == "review"))
        .label("review_loops"),
        func.count()
        .filter(and_(step_rows.c.step == "build", step_rows.c.previous_step.in_(("lint", "test"))))
        .label("test_loops"),
    ).group_by(step_rows.c.task_id)
    async with get_connection() as connection:
        result = await connection.execute(query)
        rows = result.fetchall()
    return {row.task_id: {"review": row.review_loops, "test": row.test_loops} for row in rows}


async def get_sessions(user_id: str, step: str | None = None, tag: str | None = None) -> list[dict]:
    """List sessions for a user, optionally filtered by step or chat tag.

    Sessions are returned newest first. Each row carries a ``has_history`` flag
    derived from ``session_history`` (resolved by ``task_id``) so the UI can
    offer the history view without depending on the display-only
    ``sessions.session_id`` pointer. Every session carries the generic task
    ``kind`` (``linear`` or ``chat``) and ``tags``; chat-mode sessions also
    expose their chat id under ``chat_id`` (None for Linear sessions). The
    owning project's name is returned under ``project_name``, and the feedback
    loops taken during the run are returned under ``feedback_loops``. The whole
    session row is selected, so the agent steps running at the same time travel
    under ``active_steps`` and the UI can draw them without a second request.

    Args:
        user_id: The user id to scope the query to.
        step: Optional step name to filter on.
        tag: Optional chat tag; only chat sessions carrying it are returned.

    Returns:
        list[dict]: The matching session rows, each with a ``has_history`` flag.
    """
    has_history = (
        select(session_history.c.id)
        .where(session_history.c.task_id == sessions.c.task_id)
        .exists()
        .label("has_history")
    )
    query = (
        select(
            sessions,
            has_history,
            tasks.c.kind.label("kind"),
            tasks.c.title.label("task_title"),
            tasks.c.tags.label("tags"),
            chats.c.id.label("chat_id"),
            projects.c.name.label("project_name"),
        )
        .join(tasks, tasks.c.id == sessions.c.task_id)
        .outerjoin(chats, chats.c.task_id == sessions.c.task_id)
        .outerjoin(projects, projects.c.id == sessions.c.project_id)
        .where(sessions.c.user_id == user_id)
    )
    if step is not None:
        query = query.where(sessions.c.step == step)
    if tag is not None:
        query = query.where((tasks.c.tags.contains([tag])) & (tasks.c.kind == "chat"))

    query = query.order_by(sessions.c.created_at.desc())

    async with get_connection() as connection:
        result = await connection.execute(query)
        rows = result.fetchall()

    session_rows = [dict(row._mapping) for row in rows]
    loops = await _get_feedback_loops(task_ids=[row["task_id"] for row in session_rows])
    for row in session_rows:
        row["feedback_loops"] = loops.get(row["task_id"], empty_feedback_loops())
    return session_rows


async def save_oauth_token(service: str, access_token: str, refresh_token: str | None, expires_in: int) -> None:
    """Store or refresh an OAuth access token for a service.

    Args:
        service: The service identifier, e.g. ``"linear"``.
        access_token: The access token to store.
        refresh_token: Optional refresh token for the service.
        expires_in: Token lifetime in seconds from now.
    """
    expires_at = datetime.fromtimestamp(datetime.now(UTC).timestamp() + expires_in, tz=UTC)
    async with get_connection() as connection:
        if refresh_token is not None:
            await connection.execute(
                text(
                    """
                    INSERT INTO oauth_tokens (service, access_token, refresh_token, expires_at)
                    VALUES (:service, :access_token, :refresh_token, :expires_at)
                    ON CONFLICT (service) DO UPDATE SET
                        access_token = EXCLUDED.access_token,
                        refresh_token = EXCLUDED.refresh_token,
                        expires_at = EXCLUDED.expires_at
                    """
                ),
                {
                    "service": service,
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "expires_at": expires_at,
                },
            )
        else:
            await connection.execute(
                text(
                    """
                    INSERT INTO oauth_tokens (service, access_token, expires_at)
                    VALUES (:service, :access_token, :expires_at)
                    ON CONFLICT (service) DO UPDATE SET
                        access_token = EXCLUDED.access_token,
                        expires_at = EXCLUDED.expires_at
                    """
                ),
                {
                    "service": service,
                    "access_token": access_token,
                    "expires_at": expires_at,
                },
            )
        await connection.commit()


async def get_oauth_token(service: str) -> tuple[str, str] | None:
    """Return a non-expired stored OAuth token for a service.

    Args:
        service: The service identifier.

    Returns:
        tuple[str, str] | None: The access token and its expiry timestamp, or
            None when absent or expired.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(oauth_tokens).where(oauth_tokens.c.service == service))
        row = result.fetchone()

    if not row:
        return None

    expires_at = row.expires_at.timestamp()
    if datetime.now(UTC).timestamp() < expires_at:
        return row.access_token, str(expires_at)


async def update_session_step(*, task_id: str, step: str, from_steps: Collection[str] | None = None) -> bool:
    """Update the current workflow step of a session.

    This only advances the step; history rows are recorded separately, either
    through :func:`record_session_step` for non-agent steps or through
    :func:`record_agent_invocation` for agent steps. Keeping the two apart is
    what avoids the empty step rows that used to shadow the invocation rows.

    A step transition also ends the set of agents that were running together, so
    ``active_steps`` is reset: a concurrent set is only valid while the workflow
    publishes it, and clearing it here means a crashed run cannot leave a stale
    second agent on the diagram.

    The new status is broadcast after the commit so open watcher sockets see
    the change without polling the database.

    Args:
        task_id: The Linear task identifier.
        step: The new step value.
        from_steps: The steps the session must currently be in to move, or
            None to advance from any step.

    Returns:
        bool: True when a session row was updated, False when no session matched
            (missing session or a step outside ``from_steps``).
    """
    now = datetime.now(UTC)
    statement = sessions.update().where(sessions.c.task_id == task_id)
    if from_steps is not None:
        statement = statement.where(sessions.c.step.in_(list(from_steps)))
    async with get_connection() as connection:
        result = await connection.execute(statement.values(step=step, active_steps=[], updated_at=now))
        await connection.commit()
    await _broadcast_session_state(task_id=task_id)
    return getattr(result, "rowcount", 0) > 0


async def update_session_active_steps(*, task_id: str, active_steps: Sequence[str]) -> None:
    """Replace the agent steps a session currently runs concurrently.

    The workflow always publishes the whole set in one write, so no
    read-modify-write race can interleave two starts. Writing bumps
    ``updated_at``, which advances the status revision: a connected watcher
    would otherwise drop the change as older than the status it already sent.

    Best-effort by design, like :func:`_broadcast_session_state`: the set is a
    live indicator, and a failed write must not fail the agent step that
    published it. The warning names the task so a stuck indicator is traceable.

    Args:
        task_id: The Linear task identifier.
        active_steps: The agent steps running at the same time; duplicates mean
            several agents of the same step.
    """
    try:
        async with get_connection() as connection:
            await connection.execute(
                sessions.update()
                .where(sessions.c.task_id == task_id)
                .values(active_steps=list(active_steps), updated_at=datetime.now(UTC))
            )
            await connection.commit()
    except (SQLAlchemyError, OSError) as e:
        logger.warning(f"Failed to record the active agent steps for {task_id}: {e}")
        return
    await _broadcast_session_state(task_id=task_id)


async def update_session_labels(*, task_id: str, labels: Sequence[str], keep_existing: bool = False) -> bool:
    """Replace the flow labels a session carries.

    The labels record the flow decided for the session (``FastTrack`` or
    ``FullFlow``) and drive both the workflow and the diagram its watchers
    render, so the new state is broadcast after the commit.

    When ``keep_existing`` is set, the write only lands on a session that carries
    no flow label yet. Two jobs deciding the same ticket therefore keep the
    first stored verdict instead of overwriting each other's.

    Args:
        task_id: The Linear task identifier.
        labels: The labels to store, replacing the current set.
        keep_existing: Whether a flow label already stored wins over ``labels``.

    Returns:
        bool: True when a session row was updated, False when no session matched
            or, with ``keep_existing``, a flow label was already stored.
    """
    statement = (
        sessions.update().where(sessions.c.task_id == task_id).values(labels=list(labels), updated_at=datetime.now(UTC))
    )
    if keep_existing:
        statement = statement.where(
            ~sessions.c.labels.contains([FASTTRACK_LABEL]) & ~sessions.c.labels.contains([FULLFLOW_LABEL])
        )
    async with get_connection() as connection:
        result = await connection.execute(statement)
        await connection.commit()
    await _broadcast_session_state(task_id=task_id)
    return getattr(result, "rowcount", 0) > 0


async def _broadcast_session_state(task_id: str) -> None:
    """Publish a task's current session status to the watcher subscribers.

    Best-effort by design: a watcher that misses a status only shows a stale
    step until the next one, while raising here would fail a write that has
    already committed — the step would look failed to the caller even though it
    was persisted. A failed read is therefore logged and dropped, like the
    publish leg.

    The published state carries the revision of the read it was built from, so
    a subscriber can discard it when a fresher status has already reached it.

    Args:
        task_id: The Linear task identifier.
    """
    try:
        row = await _session_state_row(task_id=task_id)
        if row is None:
            return
        loops = await _get_feedback_loops(task_ids=[task_id])
    except (SQLAlchemyError, OSError) as e:
        logger.warning(f"Failed to read the session state to broadcast for {task_id}: {e}")
        return
    await publish_session_status(
        task_id=task_id, user_id=row.user_id, state=_session_state_from_row(row=row, task_id=task_id, loops=loops)
    )


async def record_session_step(
    task_id: str, step: str, message: str | None = None, *, repeat: bool = False
) -> SessionHistory:
    """Record a non-agent workflow step as a ``kind='step'`` history row.

    By default the row is upserted per ``(task_id, step)`` so a step recorded
    from two paths (e.g. ``awaiting_input`` is set both when the plan moves the
    ticket and again by the cleanup path) produces exactly one row instead of
    the empty/populated duplicates that used to shadow agent rows. ``repeat``
    records a fresh row per call instead, which the lint and test steps use so
    every feedback-loop attempt stays in the timeline. ``message`` carries the
    failure reason for terminal failure rows; on an existing row a new message
    overwrites the old one, while ``None`` keeps it.

    A written row changes the feedback-loop counts of the session status, so the
    status is broadcast once the row commits — otherwise a connected watcher
    would keep the pre-step counts for the whole step.

    Args:
        task_id: The Linear task identifier.
        step: The workflow step name.
        message: Optional failure reason recorded with the step row.
        repeat: Whether to insert a new row instead of upserting the step.

    Returns:
        SessionHistory: The persisted history record.
    """
    now = datetime.now(UTC)
    wrote_row = False
    async with get_connection() as connection:
        row = None
        if not repeat:
            existing = await connection.execute(
                select(session_history.c.id).where(
                    (session_history.c.task_id == task_id)
                    & (session_history.c.step == step)
                    & (session_history.c.kind == "step")
                )
            )
            row = existing.fetchone()
        if row is not None:
            if message is not None:
                await connection.execute(
                    session_history.update().where(session_history.c.id == row.id).values(message=message)
                )
                await connection.commit()
            record = SessionHistory(
                id=row.id,
                session_id=None,
                task_id=task_id,
                kind="step",
                step=step,
                message=message,
                created_at=now.isoformat(),
            )
        else:
            history_id = str(uuid4())
            await connection.execute(
                insert(session_history).values(
                    id=history_id,
                    task_id=task_id,
                    kind="step",
                    step=step,
                    message=message,
                    created_at=now,
                )
            )
            await connection.commit()
            wrote_row = True
            record = SessionHistory(
                id=history_id,
                session_id=None,
                task_id=task_id,
                kind="step",
                step=step,
                message=message,
                created_at=now.isoformat(),
            )

    if wrote_row:
        await _broadcast_session_state(task_id=task_id)
    return record


async def set_session_step(
    *,
    task_id: str,
    step: str,
    from_steps: Collection[str] | None = None,
    message: str | None = None,
    repeat: bool = False,
) -> None:
    """Move a session to a step and record its history row together.

    Most workflow steps need both writes: the session's current step (and the
    status broadcast that follows it) and the timeline row that explains it.
    Unifying them keeps the two in sync instead of asking every caller to
    remember the pair. A rejected transition (a step outside ``from_steps``)
    leaves the timeline unchanged, while without ``from_steps`` the history row
    is recorded even when no session row exists yet, so a run that failed
    before session creation keeps its failure history.

    Args:
        task_id: The Linear task identifier.
        step: The new step value.
        from_steps: The steps the session must currently be in to move, or
            None to advance from any step.
        message: Optional failure reason recorded with the history row.
        repeat: Whether to insert a new history row instead of upserting the
            step.
    """
    advanced = await update_session_step(task_id=task_id, step=step, from_steps=from_steps)
    if not advanced and from_steps is not None:
        return
    await record_session_step(task_id=task_id, step=step, message=message, repeat=repeat)


async def update_session_step_with_history(*, task_id: str, step: str, from_steps: Collection[str]) -> bool:
    """Move a session to a step and record its history row in one transaction.

    Used by the Linear status listener when a ticket reaches Done: that
    transition is written once and a session already at ``merged`` is skipped
    by every later poll, so a step that committed without its history row
    would never be repaired and the session view would show no merge event.
    Both statements run inside ``get_transaction``, since the engine's
    ``AUTOCOMMIT`` isolation would otherwise commit each one on its own.

    The update only applies while the session is still in one of
    ``from_steps``, so a step another writer moved after the caller read it is
    never overwritten. A history row is recorded for every transition that
    applied, so a session that is re-run and reaches the step again gets a
    fresh row instead of reusing the first run's.

    Args:
        task_id: The Linear task identifier.
        step: The new step value.
        from_steps: The steps the session must currently be in to move.

    Returns:
        bool: True when the session moved and its history row was recorded.
    """
    now = datetime.now(UTC)
    async with get_transaction() as connection:
        result = await connection.execute(
            sessions.update()
            .where((sessions.c.task_id == task_id) & sessions.c.step.in_(list(from_steps)))
            .values(step=step, active_steps=[], updated_at=now)
        )
        if getattr(result, "rowcount", 0) == 0:
            return False
        await connection.execute(
            insert(session_history).values(
                id=str(uuid4()),
                task_id=task_id,
                kind="step",
                step=step,
                created_at=now,
            )
        )
    return True


async def record_llm_call(
    *,
    task_id: str,
    step: str,
    model: str | None = None,
    usage: TokenUsage | None = None,
    cost: float | None = None,
    price: dict[str, float] | None = None,
    message: str | None = None,
) -> SessionHistory:
    """Record one OpenRouter LLM call as a ``kind='llm_call'`` history row.

    Unlike ``kind='invocation'`` rows, a direct LLM call reports its own exact
    token usage, so there is no cumulative cursor to diff against and no
    ``agent_sessions`` row to attribute it to. ``step`` carries the prompt name
    (e.g. ``summarize_review``) so the call keeps its timeline position, and
    ``message`` carries the failure reason for a failed call. ``cost`` is
    derived from the usage and the rate snapshot in ``price`` when a price is
    published for the model; both stay NULL otherwise.

    Args:
        task_id: The Linear task identifier.
        step: The prompt name the call ran for.
        model: The OpenRouter model serving the call, or None when unresolved.
        usage: The token usage reported by the response, or None.
        cost: The computed USD cost of the call, or None.
        price: The per-million-token rates used to compute ``cost``, or None.
        message: Optional failure reason recorded with the row.

    Returns:
        SessionHistory: The persisted LLM call record.
    """
    now = datetime.now(UTC)
    history_id = str(uuid4())
    length = usage.total if usage is not None else None
    async with get_connection() as connection:
        await connection.execute(
            insert(session_history).values(
                id=history_id,
                task_id=task_id,
                kind="llm_call",
                step=step,
                length=length,
                input_tokens=usage.input if usage is not None else None,
                output_tokens=usage.output if usage is not None else None,
                reasoning_tokens=usage.reasoning if usage is not None else None,
                cache_read_tokens=usage.cache_read if usage is not None else None,
                cache_write_tokens=usage.cache_write if usage is not None else None,
                context_tokens=usage.context if usage is not None else None,
                cost=cost,
                price=price,
                model=model,
                agent="openrouter",
                message=message,
                created_at=now,
            )
        )
        await connection.commit()

    return SessionHistory(
        id=history_id,
        session_id=None,
        task_id=task_id,
        kind="llm_call",
        step=step,
        length=length,
        input_tokens=usage.input if usage is not None else None,
        output_tokens=usage.output if usage is not None else None,
        reasoning_tokens=usage.reasoning if usage is not None else None,
        cache_read_tokens=usage.cache_read if usage is not None else None,
        cache_write_tokens=usage.cache_write if usage is not None else None,
        context_tokens=usage.context if usage is not None else None,
        cost=cost,
        price=price,
        model=model,
        agent="openrouter",
        message=message,
        created_at=now.isoformat(),
    )


async def record_agent_invocation(
    *,
    task_id: str,
    step: str,
    session_id: str,
    usage: TokenUsage | None = None,
    agent: str | None = None,
    model: str | None = None,
    cost: float | None = None,
    price: dict[str, float] | None = None,
    rate_card: ModelPrice | None = None,
    outcome: str | None = None,
    fork_of: str | None = None,
    is_primary: bool = False,
    tool_usage: dict[str, ToolUsage] | None = None,
) -> SessionHistory:
    """Record one agent invocation, attributing an exact token delta to it.

    ``agent_sessions`` keeps one row per ``(task_id, session_id)`` and holds the
    cumulative cursor last observed from ``info.tokens``; the delta
    ``max(0, cumulative - cursor)`` is written to its own ``kind='invocation'``
    ``session_history`` row. Every invocation gets a distinct row, so a resumed
    session's iterations (the build loop, which reuses one opencode session)
    stay visible in the timeline in their real order instead of collapsing into
    the first iteration's row. A ``None`` ``usage`` (a failed export) records
    attribution with no counters and does not advance the cursor or clear
    previously recorded tokens. The cursor is never seeded from a fork parent: a
    fork's ``info.tokens`` restarts, so its first delta is its own cumulative
    total.

    ``tool_usage`` carries the per-tool counts the caller already filtered by its
    invocation watermark; they are written to ``session_tool_usage`` rows keyed
    by ``(history_id, tool_name)``, one set per invocation. A ``None``
    ``tool_usage`` (a failed export) writes no tool rows.

    An invocation row is part of the feedback-loop history the session status is
    derived from, so the status is broadcast once the row commits.

    Args:
        task_id: The Linear task identifier.
        step: The workflow step name.
        session_id: The opencode session id.
        usage: The cumulative token usage from the export, or None.
        agent: The agent reported by ``info.agent``.
        model: The serialized model reported by ``info.model``.
        cost: The cumulative session cost reported by ``info.cost``; its delta
            is stored only when no ``rate_card`` is supplied. The value always
            advances the cost cursor on the vendor-reported basis.
        price: The per-million-token rates persisted on the history row, or
            None when no published rate was found.
        rate_card: The rate card used to price this invocation's token delta at
            the current rate, or None to fall back to the reported cost delta.
        outcome: The session outcome reported by ``info.outcome``.
        fork_of: The parent session id when this session was forked, for
            lineage only — it never feeds the delta.
        is_primary: Whether this session becomes the task's primary session.
        tool_usage: Per-tool counts for this invocation, keyed by tool name, or
            None when the export failed.

    Returns:
        SessionHistory: The persisted invocation history record.
    """
    now = datetime.now(UTC)
    history_id = str(uuid4())
    async with get_transaction() as connection:
        existing = await connection.execute(
            text(
                """
                SELECT id, cursor_input, cursor_output, cursor_reasoning, cursor_cache_read, cursor_cache_write, cursor_cost
                  FROM agent_sessions
                 WHERE task_id = :task_id AND session_id = :session_id
                """
            ),
            {"task_id": task_id, "session_id": session_id},
        )
        cursor = existing.fetchone()

        agent_session_id = cursor.id if cursor is not None else None
        delta: dict[str, int | None] = {
            "input_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
        }
        context_tokens: int | None = None
        delta_cost: float | None = None
        new_cursor: dict[str, int | float | None] = {
            "cursor_input": None,
            "cursor_output": None,
            "cursor_reasoning": None,
            "cursor_cache_read": None,
            "cursor_cache_write": None,
            "cursor_cost": None,
        }

        if usage is not None:
            previous = {
                "input_tokens": cursor.cursor_input if cursor is not None else None,
                "output_tokens": cursor.cursor_output if cursor is not None else None,
                "reasoning_tokens": cursor.cursor_reasoning if cursor is not None else None,
                "cache_read_tokens": cursor.cursor_cache_read if cursor is not None else None,
                "cache_write_tokens": cursor.cursor_cache_write if cursor is not None else None,
            }
            current = {
                "input_tokens": usage.input,
                "output_tokens": usage.output,
                "reasoning_tokens": usage.reasoning,
                "cache_read_tokens": usage.cache_read,
                "cache_write_tokens": usage.cache_write,
            }
            for field in delta:
                delta[field] = max(0, current[field] - (previous[field] or 0))
            context_tokens = usage.context
            new_cursor = {
                "cursor_input": usage.input,
                "cursor_output": usage.output,
                "cursor_reasoning": usage.reasoning,
                "cursor_cache_read": usage.cache_read,
                "cursor_cache_write": usage.cache_write,
                "cursor_cost": None,
            }
            if cost is not None:
                new_cursor["cursor_cost"] = cost
                if rate_card is None:
                    previous_cost = cursor.cursor_cost if cursor is not None else None
                    delta_cost = max(0.0, cost - (previous_cost or 0.0))
            if rate_card is not None:
                delta_cost = calculate_cost(
                    usage=TokenUsage(
                        input=delta["input_tokens"] or 0,
                        output=delta["output_tokens"] or 0,
                        reasoning=delta["reasoning_tokens"] or 0,
                        cache_read=delta["cache_read_tokens"] or 0,
                        cache_write=delta["cache_write_tokens"] or 0,
                    ),
                    price=rate_card,
                )

        is_new = agent_session_id is None
        if agent_session_id is None:
            agent_session_id = str(uuid4())

        # Clear the previous primary before writing this one: the partial unique
        # index on (task_id) WHERE is_primary rejects a second primary row, so
        # the insert/update must come after the demotion.
        if is_primary:
            await connection.execute(
                update(agent_sessions)
                .where((agent_sessions.c.task_id == task_id) & (agent_sessions.c.id != agent_session_id))
                .values(is_primary=False)
            )
            await connection.execute(
                update(sessions).where(sessions.c.task_id == task_id).values(session_id=session_id, updated_at=now)
            )

        if is_new:
            await connection.execute(
                insert(agent_sessions).values(
                    id=agent_session_id,
                    task_id=task_id,
                    session_id=session_id,
                    step=step,
                    agent=agent,
                    model=model,
                    fork_of=fork_of,
                    outcome=outcome,
                    is_primary=is_primary,
                    created_at=now,
                    updated_at=now,
                    **new_cursor,
                )
            )
        else:
            await connection.execute(
                update(agent_sessions)
                .where(agent_sessions.c.id == agent_session_id)
                .values(
                    step=step,
                    agent=agent if agent is not None else agent_sessions.c.agent,
                    model=model if model is not None else agent_sessions.c.model,
                    fork_of=fork_of if fork_of is not None else agent_sessions.c.fork_of,
                    outcome=outcome if outcome is not None else agent_sessions.c.outcome,
                    is_primary=is_primary if is_primary else agent_sessions.c.is_primary,
                    updated_at=now,
                    **{
                        field: (value if value is not None else getattr(agent_sessions.c, field))
                        for field, value in new_cursor.items()
                    },
                )
            )

        length = None
        if usage is not None:
            length = sum(value or 0 for value in delta.values())

        # Every invocation gets its own history row: the delta is already the
        # exact per-invocation increment, so there is nothing to accumulate.
        # Keeping the rows distinct is what preserves the real workflow order
        # (build, validate, build, ...) in the timeline, including the
        # iterations of a resumed session such as the build loop.
        await connection.execute(
            insert(session_history).values(
                id=history_id,
                task_id=task_id,
                agent_session_id=agent_session_id,
                session_id=session_id,
                kind="invocation",
                step=step,
                length=length,
                context_tokens=context_tokens,
                cost=delta_cost,
                price=price,
                agent=agent,
                model=model,
                created_at=now,
                **delta,
            )
        )

        recorded_tools: list[ToolUsage] = []
        if tool_usage:
            for tool_name in sorted(tool_usage):
                tool_counts = tool_usage[tool_name]
                recorded = ToolUsage(
                    name=tool_name,
                    calls=tool_counts.calls,
                    succeeded=tool_counts.succeeded,
                    failed=tool_counts.failed,
                    duration_ms=tool_counts.duration_ms,
                )
                await connection.execute(
                    insert(session_tool_usage).values(
                        id=str(uuid4()),
                        task_id=task_id,
                        agent_session_id=agent_session_id,
                        history_id=history_id,
                        step=step,
                        tool_name=tool_name,
                        calls=recorded.calls,
                        succeeded=recorded.succeeded,
                        failed=recorded.failed,
                        duration_ms=recorded.duration_ms,
                        created_at=now,
                        updated_at=now,
                    )
                )
                recorded_tools.append(recorded)

    history = SessionHistory(
        id=history_id,
        session_id=session_id,
        task_id=task_id,
        agent_session_id=agent_session_id,
        kind="invocation",
        step=step,
        length=length,
        input_tokens=delta["input_tokens"],
        output_tokens=delta["output_tokens"],
        reasoning_tokens=delta["reasoning_tokens"],
        cache_read_tokens=delta["cache_read_tokens"],
        cache_write_tokens=delta["cache_write_tokens"],
        context_tokens=context_tokens,
        cost=delta_cost,
        price=price,
        model=model,
        agent=agent,
        created_at=now.isoformat(),
        tool_usage=recorded_tools,
    )
    await _broadcast_session_state(task_id=task_id)
    return history


async def get_primary_agent_session_origin_step(*, task_id: str) -> str | None:
    """Return the step that created the task's primary agent session.

    ``agent_sessions.step`` names the last invocation recorded for the
    session, so a feature repair rewrites a build session's step to ``fix``.
    The first invocation row of the session is stable and names the step that
    created it, which is what tells a plan session from an already-built one.

    Args:
        task_id: The Linear task identifier.

    Returns:
        str | None: The step that created the primary session (``plan`` or
            ``build``), or None when the task has no primary session or no
            recorded invocation.
    """
    async with get_connection() as connection:
        primary = await connection.execute(
            select(agent_sessions.c.id).where((agent_sessions.c.task_id == task_id) & (agent_sessions.c.is_primary))
        )
        row = primary.fetchone()
        if row is None:
            return None
        result = await connection.execute(
            select(session_history.c.step)
            .where((session_history.c.agent_session_id == row.id) & (session_history.c.task_id == task_id))
            .order_by(session_history.c.created_at.asc())
            .limit(1)
        )
        origin = result.fetchone()
    return origin.step if origin is not None else None


async def promote_agent_session(*, task_id: str, session_id: str) -> None:
    """Make an agent session the task's primary session.

    The primary marker names the session the workflow continues from, so it is
    only set once the run behind the session succeeded: a failed run must not
    become the session the next run resumes.

    Args:
        task_id: The Linear task identifier.
        session_id: The opencode session id to promote.
    """
    now = datetime.now(UTC)
    async with get_transaction() as connection:
        await connection.execute(
            update(agent_sessions)
            .where((agent_sessions.c.task_id == task_id) & (agent_sessions.c.session_id != session_id))
            .values(is_primary=False, updated_at=now)
        )
        await connection.execute(
            update(agent_sessions)
            .where((agent_sessions.c.task_id == task_id) & (agent_sessions.c.session_id == session_id))
            .values(is_primary=True, updated_at=now)
        )
        await connection.execute(
            update(sessions).where(sessions.c.task_id == task_id).values(session_id=session_id, updated_at=now)
        )


async def invalidate_agent_sessions(task_id: str) -> None:
    """Clear the primary marker for a task's agent sessions.

    Called after a worktree is removed so a superseded session is never resolved
    as the task's live primary. History still resolves by ``task_id``, so this
    never hides the session's history.

    Args:
        task_id: The Linear task identifier.
    """
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            update(agent_sessions)
            .where((agent_sessions.c.task_id == task_id) & (agent_sessions.c.is_primary))
            .values(is_primary=False, updated_at=now)
        )
        await connection.commit()


async def _session_state_row(task_id: str, user_id: str | None = None):
    """Fetch the session columns a status is derived from, optionally user-scoped.

    The revision is the latest change to the status: the session row's own
    write time or, when it is newer, the last history row's. A broadcast whose
    read began earlier therefore carries a lower revision, which lets a
    subscriber discard a status published after a fresher one.

    Args:
        task_id: The Linear task identifier.
        user_id: Optional user id to scope the query to.

    Returns:
        The session row carrying the step, name, research flag, owner, task
        kind, labels and revision, or None when the session does not exist.
    """
    latest_history = (
        select(func.max(session_history.c.created_at))
        .where(session_history.c.task_id == sessions.c.task_id)
        .scalar_subquery()
    )
    query = (
        select(
            sessions.c.step,
            sessions.c.name,
            sessions.c.is_research,
            sessions.c.user_id,
            sessions.c.active_steps,
            sessions.c.labels,
            tasks.c.kind.label("kind"),
            func.greatest(sessions.c.updated_at, func.coalesce(latest_history, sessions.c.updated_at)).label(
                "revision"
            ),
        )
        .join(tasks, tasks.c.id == sessions.c.task_id)
        .where(sessions.c.task_id == task_id)
    )
    if user_id is not None:
        query = query.where(sessions.c.user_id == user_id)
    async with get_connection() as connection:
        result = await connection.execute(query)
        return result.fetchone()


def _session_revision(row) -> int:
    """Return the status revision of a session row in microseconds.

    Args:
        row: The row returned by :func:`_session_state_row`.

    Returns:
        int: The row's revision, or zero when it carries no usable timestamp.
    """
    revision = getattr(row, "revision", None)
    if not isinstance(revision, datetime):
        return 0
    return int(revision.timestamp()) * 1_000_000 + revision.microsecond


def _session_state_from_row(row, *, task_id: str, loops: dict[str, FeedbackLoops]) -> SessionState:
    """Build the status a session row and its feedback loops describe.

    The concurrently active agent steps travel with the state so a watcher that
    connects mid-run sees every running agent, not just the persisted step. The
    session flow labels travel too, so the diagram a watcher renders matches the
    flow the workflow runs.

    Args:
        row: The row returned by :func:`_session_state_row`.
        task_id: The Linear task identifier.
        loops: The per-task feedback-loop counts.

    Returns:
        SessionState: The session status.
    """
    return SessionState(
        step=row.step or "initial",
        name=row.name or "",
        is_research=bool(row.is_research),
        is_chat=row.kind == "chat",
        feedback_loops=loops.get(task_id, empty_feedback_loops()),
        active_steps=[step for step in (row.active_steps or []) if isinstance(step, str)],
        labels=[label for label in (row.labels or []) if isinstance(label, str)],
        revision=_session_revision(row),
    )


async def get_session_state(task_id: str, user_id: str | None = None) -> SessionState | None:
    """Return the current step, name and flow of a session, optionally user-scoped.

    Args:
        task_id: The Linear task identifier.
        user_id: Optional user id to scope the query to.

    Returns:
        SessionState | None: The step, name, research, chat, feedback-loop and
            label state, or None when the session does not exist.
    """
    row = await _session_state_row(task_id=task_id, user_id=user_id)
    if row is None:
        return None
    loops = await _get_feedback_loops(task_ids=[task_id])
    return _session_state_from_row(row=row, task_id=task_id, loops=loops)


async def update_session_is_research(task_id: str, is_research: bool) -> None:
    """Update the research flow flag of a session.

    The flag is part of the session status, so the new state is broadcast after
    the commit.

    Args:
        task_id: The Linear task identifier.
        is_research: Whether the session runs the read-only research flow.
    """
    async with get_connection() as connection:
        await connection.execute(
            sessions.update()
            .where(sessions.c.task_id == task_id)
            .values(is_research=is_research, updated_at=datetime.now(UTC))
        )
        await connection.commit()
    await _broadcast_session_state(task_id=task_id)


async def get_session_id_by_task_id(task_id: str, user_id: str | None = None) -> str | None:
    """Return the opencode session id for a task, optionally user-scoped.

    Args:
        task_id: The Linear task identifier.
        user_id: Optional user id to scope the query to.

    Returns:
        str | None: The opencode session id, or None when not set.
    """
    query = select(sessions.c.session_id).where(sessions.c.task_id == task_id)
    if user_id is not None:
        query = query.where(sessions.c.user_id == user_id)
    async with get_connection() as connection:
        result = await connection.execute(query)
        row = result.fetchone()
    if not row or not row.session_id:
        return None
    return row.session_id


async def get_session_history(task_id: str) -> list[SessionHistory]:
    """Return all history rows for a task in recording order.

    History resolves by ``task_id`` rather than the opencode session id: a task
    can span several sessions (forks, restarts), and the display-only
    ``sessions.session_id`` pointer can be stale or absent. Ordering is by
    ``created_at`` then ``id`` so a step row and its invocation row keep a
    stable, insertion-consistent order. Every invocation has its own row, and
    its tool counts are attached by ``history_id``.

    Args:
        task_id: The Linear task identifier.

    Returns:
        list[SessionHistory]: The history records for the task.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(session_history)
            .where(session_history.c.task_id == task_id)
            .order_by(session_history.c.created_at, session_history.c.id)
        )
        rows = result.fetchall()
        tool_result = await connection.execute(
            select(session_tool_usage)
            .where(session_tool_usage.c.task_id == task_id)
            .order_by(session_tool_usage.c.tool_name)
        )
        tool_rows = tool_result.fetchall()

    tools_by_history: dict[str, list[ToolUsage]] = {}
    for tool_row in tool_rows:
        if tool_row.history_id is None:
            continue
        tools_by_history.setdefault(tool_row.history_id, []).append(
            ToolUsage(
                name=tool_row.tool_name,
                calls=tool_row.calls,
                succeeded=tool_row.succeeded,
                failed=tool_row.failed,
                duration_ms=tool_row.duration_ms,
            )
        )

    return [
        SessionHistory(
            id=row.id,
            session_id=row.session_id,
            task_id=row.task_id,
            agent_session_id=row.agent_session_id,
            kind=row.kind,
            step=row.step,
            length=row.length,
            input_tokens=row.input_tokens,
            output_tokens=row.output_tokens,
            reasoning_tokens=row.reasoning_tokens,
            cache_read_tokens=row.cache_read_tokens,
            cache_write_tokens=row.cache_write_tokens,
            context_tokens=row.context_tokens,
            cost=row.cost,
            price=row.price,
            model=row.model,
            agent=row.agent,
            message=row.message,
            created_at=row.created_at.isoformat(),
            tool_usage=tools_by_history.get(row.id, []) if row.kind == "invocation" else [],
        )
        for row in rows
    ]


async def get_pending_session_task_ids() -> set[str]:
    """Return task ids of sessions that still lack an attributed agent session.

    A session is pending until an ``agent_sessions`` row exists for its
    ``task_id``; the display-only ``sessions.session_id`` pointer is no longer
    the source of truth for attribution.

    Returns:
        set[str]: The task ids of pending sessions.
    """
    has_agent_session = select(agent_sessions.c.id).where(agent_sessions.c.task_id == sessions.c.task_id).exists()
    async with get_connection() as connection:
        result = await connection.execute(select(sessions.c.task_id).where(~has_agent_session))
        rows = result.fetchall()
    return {row.task_id for row in rows}


async def get_user_session_task_ids(user_id: str, task_ids: list[str]) -> set[str]:
    """Return which of the given task ids are sessions owned by a user.

    Used to scope the running jobs reported by the queue to the sessions the
    caller can see, since the job payload carries no owner. Only the candidate
    ids are looked up, so the query stays bounded by the number of jobs
    actually running instead of by the size of the user's session history.

    Args:
        user_id: The user id to scope the query to.
        task_ids: The task ids to check ownership for.

    Returns:
        set[str]: The subset of ``task_ids`` owned by the user.
    """
    if not task_ids:
        return set()
    async with get_connection() as connection:
        result = await connection.execute(
            select(sessions.c.task_id).where(
                sessions.c.user_id == user_id,
                sessions.c.task_id.in_(task_ids),
            )
        )
        rows = result.fetchall()
    return {row.task_id for row in rows}


async def get_exhausted_session_task_ids(task_ids: list[str]) -> set[str]:
    """Return the task ids whose exhaustion transition was recorded successfully.

    Used by the watcher to recognize a task that exhausted its budget, was
    successfully moved to Awaiting Input, and has since returned to ``TODO``, so
    it can grant a fresh attempt budget. The durable ``attempts_exhausted``
    marker is separate from the workflow step, so a failed status update or an
    ``awaiting_input`` step reached any other way never qualifies.

    Args:
        task_ids: The Linear task ids to look up.

    Returns:
        set[str]: The subset of ``task_ids`` carrying the exhaustion marker.
    """
    if not task_ids:
        return set()
    async with get_connection() as connection:
        result = await connection.execute(
            select(sessions.c.task_id).where(sessions.c.task_id.in_(task_ids) & sessions.c.attempts_exhausted)
        )
        rows = result.fetchall()
    return {row.task_id for row in rows}


async def get_session_steps(task_ids: list[str]) -> dict[str, str]:
    """Return the current workflow step of each session among the given task ids.

    Used by the Linear status listener to recognise a session that already
    reached the target step and to skip task ids that have no session, in one
    query instead of one lookup per polled issue.

    Args:
        task_ids: The task ids to look up.

    Returns:
        dict[str, str]: The step of each existing session, keyed by task id.
    """
    if not task_ids:
        return {}
    async with get_connection() as connection:
        result = await connection.execute(
            select(sessions.c.task_id, sessions.c.step).where(sessions.c.task_id.in_(task_ids))
        )
        rows = result.fetchall()
    return {row.task_id: row.step or "initial" for row in rows}


async def get_sessions_awaiting_resume(task_ids: list[str]) -> dict[str, SessionResumeState]:
    """Return the resume state of the sessions among the given task ids.

    Used by the watcher when a ticket is picked up from TODO: a session whose
    plan was never approved resumes at the planning step, while one whose plan
    was posted to the ticket resumes at the build step. The plan presence and
    the approval flag are read in the same query as the step, so the decision
    is made from one consistent snapshot.

    Args:
        task_ids: The task ids to look up.

    Returns:
        dict[str, SessionResumeState]: The resume state of each existing
            session, keyed by task id.
    """
    if not task_ids:
        return {}
    async with get_connection() as connection:
        result = await connection.execute(
            select(
                sessions.c.task_id,
                sessions.c.step,
                sessions.c.build_plan,
                sessions.c.posted_to_linear,
            ).where(sessions.c.task_id.in_(task_ids))
        )
        rows = result.fetchall()
    return {
        row.task_id: SessionResumeState(
            step=row.step or "initial",
            has_build_plan=bool(row.build_plan),
            posted_to_linear=bool(row.posted_to_linear),
        )
        for row in rows
    }


async def get_open_pr_sessions() -> list[dict]:
    """Return the sessions whose pull request has not been marked merged yet.

    Used by the merged-pull-request listener: only sessions that recorded a
    pull request link can be checked against the merged pull requests of their
    project repository, and a session already at ``merged`` is skipped so the
    poll does not grow with the merged history.

    Returns:
        list[dict]: ``task_id``, ``pr_link``, ``repository_owner`` and
            ``repository_name`` of each candidate session.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(
                sessions.c.task_id,
                sessions.c.pr_link,
                projects.c.repository_owner,
                projects.c.repository_name,
            )
            .join(projects, projects.c.id == sessions.c.project_id)
            .where(sessions.c.pr_link.is_not(None), sessions.c.step != "merged")
        )
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def create_user(
    *,
    email: str,
    github_id: str | None = None,
    github_username: str | None = None,
    avatar_url: str | None = None,
    password_hash: str | None = None,
) -> str:
    """Create a new user record and return its id.

    Args:
        email: The user's email address.
        github_id: Optional GitHub account id.
        github_username: Optional GitHub username.
        avatar_url: Optional avatar image URL.
        password_hash: Optional password hash for password auth.

    Returns:
        str: The id of the created user.
    """
    user_id = str(uuid4())
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            insert(users).values(
                id=user_id,
                github_id=github_id,
                github_username=github_username,
                email=email,
                password_hash=password_hash,
                avatar_url=avatar_url,
                role="user",
                created_at=now,
            )
        )
        await connection.commit()
    return user_id


async def get_user_by_github_id(github_id: str) -> dict | None:
    """Fetch a user by GitHub account id.

    Args:
        github_id: The GitHub account id.

    Returns:
        dict | None: The user row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(users).where(users.c.github_id == github_id))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_user_by_email(email: str) -> dict | None:
    """Fetch a user by email address.

    Args:
        email: The user's email address.

    Returns:
        dict | None: The user row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(users).where(users.c.email == email))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_user_by_id(user_id: str) -> dict | None:
    """Fetch a user by its internal id.

    Args:
        user_id: The user id.

    Returns:
        dict | None: The user row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(users).where(users.c.id == user_id))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_user_by_github_username(github_username: str) -> dict | None:
    """Fetch a user by its GitHub username (login).

    Args:
        github_username: The GitHub username.

    Returns:
        dict | None: The user row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(users).where(users.c.github_username == github_username))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def find_allowlist_entry(entry_type: str, value: str) -> dict | None:
    """Fetch an allowlist entry by its type and normalized value.

    Args:
        entry_type: The entry type, ``"email"`` or ``"github_username"``.
        value: The normalized entry value.

    Returns:
        dict | None: The entry row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(allowlist_entries).where(
                (allowlist_entries.c.entry_type == entry_type) & (allowlist_entries.c.value == value)
            )
        )
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def insert_allowlist_entry(
    entry_type: str, value: str, note: str | None, added_by: str | None, connection: AsyncSession | None = None
) -> str:
    """Create a new allowlist entry and return its id.

    Args:
        entry_type: The entry type, ``"email"`` or ``"github_username"``.
        value: The normalized entry value.
        note: Optional operational note (e.g. the GitHub email).
        added_by: Optional user id who added the entry, or None for system seed.
        connection: An optional shared connection to run within; when omitted
            a new connection is opened and the change is committed.

    Returns:
        str: The id of the created entry.
    """
    entry_id = str(uuid4())
    now = datetime.now(UTC)
    statement = insert(allowlist_entries).values(
        id=entry_id,
        entry_type=entry_type,
        value=value,
        note=note,
        added_by=added_by,
        created_at=now,
        updated_at=now,
    )
    if connection is None:
        async with get_connection() as conn:
            await conn.execute(statement)
            await conn.commit()
        return entry_id
    await connection.execute(statement)
    return entry_id


async def delete_allowlist_entry(entry_type: str, value: str) -> bool:
    """Delete an allowlist entry by its type and value.

    Args:
        entry_type: The entry type, ``"email"`` or ``"github_username"``.
        value: The normalized entry value.

    Returns:
        bool: True when a row was deleted, False when none matched.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            delete(allowlist_entries)
            .where((allowlist_entries.c.entry_type == entry_type) & (allowlist_entries.c.value == value))
            .returning(allowlist_entries.c.id)
        )
        row = result.fetchone()
        await connection.commit()
    return row is not None


async def list_allowlist_entries() -> list[dict]:
    """List all allowlist entries, ordered by type then value.

    Returns:
        list[dict]: The allowlist entry rows.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(allowlist_entries).order_by(allowlist_entries.c.entry_type, allowlist_entries.c.value)
        )
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def list_user_allowlist_seed_rows() -> list[dict]:
    """Return one allowlist seed row per user email and GitHub username field.

    Each current user yields an ``email`` row and a ``github_username`` row.
    A missing field is represented with a ``None`` ``value`` so the seeding
    routine can count it as skipped.

    Returns:
        list[dict]: Mappings of ``entry_type``, ``value`` and ``source_user_id``
            for every current user.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(users.c.id, users.c.email, users.c.github_username))
        rows = result.fetchall()

    seed_rows: list[dict] = []
    for row in rows:
        seed_rows.append({"entry_type": "email", "value": row.email, "source_user_id": row.id})
        seed_rows.append({"entry_type": "github_username", "value": row.github_username, "source_user_id": row.id})
    return seed_rows


async def find_waitlist_entry(entry_type: str, value: str) -> dict | None:
    """Fetch a waitlist entry by its type and normalized value.

    Args:
        entry_type: The entry type, ``"email"`` or ``"github_username"``.
        value: The normalized entry value.

    Returns:
        dict | None: The entry row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(waitlist_entries).where(
                (waitlist_entries.c.entry_type == entry_type) & (waitlist_entries.c.value == value)
            )
        )
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def find_waitlist_entry_by_id(entry_id: str) -> dict | None:
    """Fetch a waitlist entry by its id.

    Args:
        entry_id: The waitlist entry id.

    Returns:
        dict | None: The entry row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(waitlist_entries).where(waitlist_entries.c.id == entry_id))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def insert_waitlist_entry(entry_type: str, value: str, note: str | None) -> str:
    """Create a new waitlist entry and return its id.

    Args:
        entry_type: The entry type, ``"email"`` or ``"github_username"``.
        value: The normalized entry value.
        note: Optional operational note (e.g. the GitHub email).

    Returns:
        str: The id of the created entry.
    """
    entry_id = str(uuid4())
    now = datetime.now(UTC)
    async with get_connection() as connection:
        await connection.execute(
            insert(waitlist_entries).values(
                id=entry_id,
                entry_type=entry_type,
                value=value,
                status="pending",
                note=note,
                created_at=now,
                updated_at=now,
            )
        )
        await connection.commit()
    return entry_id


async def update_waitlist_entry(
    entry_id: str,
    changes: WaitlistEntryUpdate,
    connection: AsyncSession | None = None,
) -> bool:
    """Apply a status transition to a waitlist entry by id.

    ``updated_at`` is always bumped. Fields left as None on the update keep
    their current column value; ``clear_approval`` resets the approval
    metadata columns to NULL.

    Args:
        entry_id: The waitlist entry id.
        changes: The status transition and column changes to apply.
        connection: An optional shared connection to run within; when omitted
            a new connection is opened and the change is committed.

    Returns:
        bool: True when a row was updated, False when none matched.
    """
    values: dict = {"updated_at": datetime.now(UTC), "status": changes.status}
    if changes.approved_by is not None:
        values["approved_by"] = changes.approved_by
    if changes.approved_at is not None:
        values["approved_at"] = changes.approved_at
    if changes.notified_at is not None:
        values["notified_at"] = changes.notified_at
    if changes.joined_at is not None:
        values["joined_at"] = changes.joined_at
    if changes.clear_approval:
        values.update(approved_by=None, approved_at=None, notified_at=None, joined_at=None)

    statement = (
        update(waitlist_entries)
        .where(waitlist_entries.c.id == entry_id)
        .values(**values)
        .returning(waitlist_entries.c.id)
    )
    if connection is None:
        async with get_connection() as conn:
            result = await conn.execute(statement)
            row = result.fetchone()
            await conn.commit()
        return row is not None
    result = await connection.execute(statement)
    row = result.fetchone()
    return row is not None


async def delete_waitlist_entry(entry_id: str) -> bool:
    """Delete a waitlist entry by its id.

    Args:
        entry_id: The waitlist entry id.

    Returns:
        bool: True when a row was deleted, False when none matched.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            delete(waitlist_entries).where(waitlist_entries.c.id == entry_id).returning(waitlist_entries.c.id)
        )
        row = result.fetchone()
        await connection.commit()
    return row is not None


async def list_waitlist_entries(status: str | None = None) -> list[dict]:
    """List waitlist entries, optionally filtered by status.

    Args:
        status: Optional status filter (``pending``, ``approved``, ``rejected``
            or ``joined``); None returns every entry.

    Returns:
        list[dict]: The waitlist entry rows ordered by created time.
    """
    async with get_connection() as connection:
        statement = select(waitlist_entries).order_by(waitlist_entries.c.created_at)
        if status is not None:
            statement = statement.where(waitlist_entries.c.status == status)
        result = await connection.execute(statement)
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def save_jwt_token(token: str, user_id: str, expires_at: str) -> None:
    """Persist a JWT session record for a user.

    The stored ``password_version`` is read from the user row at issuance, so
    any token minted before a password reset carries the old version and is
    rejected by :func:`verify_jwt_token` after the reset commits.

    Args:
        token: The JWT to store.
        user_id: The user id the token belongs to.
        expires_at: ISO-8601 expiry timestamp.

    Raises:
        RuntimeError: When no user row exists for the id.
    """
    now = datetime.now(UTC)
    expires_at_dt = datetime.fromisoformat(expires_at)

    async with get_connection() as connection:
        version_result = await connection.execute(
            text("SELECT password_version FROM users WHERE id = :user_id"),
            {"user_id": user_id},
        )
        version_row = version_result.fetchone()
        if version_row is None:
            raise RuntimeError(f"User {user_id} not found while saving JWT session")

        await connection.execute(
            text(
                """
                INSERT INTO jwt_tokens (token, user_id, expires_at, created_at, password_version)
                VALUES (:token, :user_id, :expires_at, :created_at, :password_version)
                ON CONFLICT (token) DO NOTHING
                """
            ),
            {
                "token": token,
                "user_id": user_id,
                "expires_at": expires_at_dt,
                "created_at": now,
                "password_version": version_row[0],
            },
        )
        await connection.commit()


async def get_jwt_token(token: str) -> dict | None:
    """Fetch a stored JWT session record.

    Args:
        token: The JWT to look up.

    Returns:
        dict | None: The token row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(jwt_tokens).where(jwt_tokens.c.token == token))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_user_jwt_tokens(user_id: str) -> list[dict]:
    """Fetch all stored JWT session records for a user.

    Args:
        user_id: The user id the tokens belong to.

    Returns:
        list[dict]: The token rows for the user.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(jwt_tokens).where(jwt_tokens.c.user_id == user_id))
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def delete_jwt_token(token: str, connection: AsyncSession | None = None) -> None:
    """Delete a stored JWT session record, revoking the token.

    Args:
        token: The JWT to revoke.
        connection: An optional shared connection to run within; when omitted
            a new connection is opened and the change is committed.
    """
    statement = delete(jwt_tokens).where(jwt_tokens.c.token == token)
    if connection is None:
        async with get_connection() as conn:
            await conn.execute(statement)
            await conn.commit()
        return
    await connection.execute(statement)


async def update_user_keys(user_id: str, keys: dict) -> None:
    """Encrypt and store the API keys for a user.

    Args:
        user_id: The user id.
        keys: The API keys to encrypt and persist.
    """
    from demetra.services.persistence.encryption import encrypt

    encrypted_keys = encrypt(keys)
    async with get_connection() as connection:
        await connection.execute(users.update().where(users.c.id == user_id).values(keys=encrypted_keys))
        await connection.commit()


async def update_user_password(
    user_id: str,
    password_hash: str,
    connection: AsyncSession | None = None,
) -> None:
    """Replace the stored password hash for a user, invalidating prior sessions.

    Bumps ``password_version`` so every JWT minted before the change is
    rejected by :func:`verify_jwt_token`.

    Args:
        user_id: The user id.
        password_hash: The new password hash.
        connection: An optional shared connection to run within; when omitted
            a new connection is opened and the change is committed.
    """
    statement = (
        users.update()
        .where(users.c.id == user_id)
        .values(password_hash=password_hash, password_version=users.c.password_version + 1)
    )
    if connection is None:
        async with get_connection() as conn:
            await conn.execute(statement)
            await conn.commit()
        return
    await connection.execute(statement)


async def create_project(
    user_id: str,
    name: str,
    repository_url: str,
    repository_owner: str,
    repository_name: str,
    linear_project_id: str | None = None,
    local_path: str | None = None,
    state: str = "provisioning",
) -> dict:
    """Create a project record and return its row as a dict.

    Args:
        user_id: The owning user id.
        name: The project display name.
        repository_url: The repository clone URL.
        repository_owner: The repository owner.
        repository_name: The repository name.
        linear_project_id: Optional linked Linear project id.
        local_path: Optional local checkout path.
        state: Initial project state, defaulting to ``"provisioning"``.

    Returns:
        dict: The created project row.
    """
    project_id = str(uuid4())
    now = datetime.now(UTC)

    async with get_connection() as connection:
        await connection.execute(
            insert(projects).values(
                id=project_id,
                user_id=user_id,
                linear_project_id=linear_project_id,
                name=name,
                repository_url=repository_url,
                repository_name=repository_name,
                repository_owner=repository_owner,
                local_path=local_path,
                state=state,
                created_at=now,
                updated_at=now,
            )
        )
        await connection.commit()

    return {
        "id": project_id,
        "user_id": user_id,
        "linear_project_id": linear_project_id,
        "name": name,
        "repository_url": repository_url,
        "repository_name": repository_name,
        "repository_owner": repository_owner,
        "local_path": local_path,
        "state": state,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }


async def search_projects_by_name(name: str) -> list[dict]:
    """Search projects by an exact, case-insensitive name match.

    Args:
        name: The project name to search for.

    Returns:
        list[dict]: The matching project rows.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(projects).where(func.lower(projects.c.name) == name.lower()))
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def get_projects_by_user(user_id: str) -> list[dict]:
    """List all projects owned by a user.

    Args:
        user_id: The owning user id.

    Returns:
        list[dict]: The project rows for the user.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(projects).where(projects.c.user_id == user_id))
        rows = result.fetchall()
    return [dict(row._mapping) for row in rows]


async def get_project_by_id_system(project_id: str) -> dict | None:
    """Fetch a project by id without user scoping (system access).

    Args:
        project_id: The project id.

    Returns:
        dict | None: The project row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(select(projects).where(projects.c.id == project_id))
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_project_by_id(project_id: str, user_id: str) -> dict | None:
    """Fetch a project by id, scoped to a specific user.

    Args:
        project_id: The project id.
        user_id: The owning user id.

    Returns:
        dict | None: The project row, or None when not found.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(projects).where(projects.c.id == project_id, projects.c.user_id == user_id)
        )
        row = result.fetchone()
    return dict(row._mapping) if row else None


def is_project_ready(project: dict) -> bool:
    """Whether a project row is cloned and usable for new runs.

    Args:
        project: The project row as returned by :func:`get_project_by_id`.

    Returns:
        bool: True when the project is active and has a local checkout path.
    """
    return project.get("state") == "active" and bool(project.get("local_path"))


async def update_project(
    project_id: str,
    user_id: str,
    linear_project_id: str | None = None,
    name: str | None = None,
    repository_url: str | None = None,
    local_path: str | None = None,
    state: str | None = None,
) -> dict | None:
    """Update mutable fields of a user-scoped project.

    Only non-None fields are updated; the record must belong to the given
    user.

    Args:
        project_id: The project id.
        user_id: The owning user id.
        linear_project_id: Optional new Linear project link.
        name: Optional new project name.
        repository_url: Optional new repository URL.
        local_path: Optional new local checkout path.
        state: Optional new project state.

    Returns:
        dict | None: The updated project row, or None when not found.
    """
    now = datetime.now(UTC)
    update_values: dict[str, datetime | str] = {"updated_at": now}

    if linear_project_id is not None:
        update_values["linear_project_id"] = linear_project_id

    if name is not None:
        update_values["name"] = name

    if repository_url is not None:
        update_values["repository_url"] = repository_url

    if local_path is not None:
        update_values["local_path"] = local_path

    if state is not None:
        update_values["state"] = state

    async with get_connection() as connection:
        await connection.execute(
            projects.update()
            .where((projects.c.id == project_id) & (projects.c.user_id == user_id))
            .values(**update_values)
        )
        await connection.commit()

        result = await connection.execute(
            select(projects).where((projects.c.id == project_id) & (projects.c.user_id == user_id))
        )
        row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_project_environments(project_id: str, user_id: str | None = None) -> dict[str, str]:
    """Return the decrypted environment variables of a project.

    Encrypted values are decrypted on read; failures yield an empty value.
    Only rows scoped to ``"project"`` are returned; user-shared rows are
    resolved separately via :func:`get_user_environments_decrypted`.

    Args:
        project_id: The project id.
        user_id: Optional user id for ownership verification.

    Returns:
        dict[str, str]: The environment as a key-value mapping.

    Raises:
        LookupError: When a user is given and the project is not owned by them.
    """
    from demetra.services.persistence.encryption import decrypt_str

    if user_id and not await get_project_by_id(project_id=project_id, user_id=user_id):
        raise LookupError("Project not found")

    async with get_connection() as connection:
        result = await connection.execute(
            select(project_environments).where(
                (project_environments.c.project_id == project_id) & (project_environments.c.scope == "project")
            )
        )
        rows = result.fetchall()

    env: dict[str, str] = {}
    for row in rows:
        if row.type == "encrypted":
            try:
                env[row.key] = decrypt_str(row.value)
            except ValueError:
                logger.exception("Failed to decrypt env var '%s' for project '%s'", row.key, project_id)
                env[row.key] = ""
        else:
            env[row.key] = row.value
    return env


async def list_project_environments(project_id: str, user_id: str) -> list[dict]:
    """List a project's environment entries, masking encrypted values.

    Only rows scoped to ``"project"`` are returned.

    Args:
        project_id: The project id.
        user_id: The owning user id for verification.

    Returns:
        list[dict]: One entry per environment variable; encrypted values are
            replaced with a mask.

    Raises:
        LookupError: When the project is not owned by the user.
    """
    from demetra.library.models import ENCRYPTED_VALUE_MASK

    if not await get_project_by_id(project_id=project_id, user_id=user_id):
        raise LookupError("Project not found")

    async with get_connection() as connection:
        result = await connection.execute(
            select(project_environments).where(
                (project_environments.c.project_id == project_id) & (project_environments.c.scope == "project")
            )
        )
        rows = result.fetchall()
    return [
        {
            "id": row.id,
            "project_id": row.project_id,
            "key": row.key,
            "value": ENCRYPTED_VALUE_MASK if row.type == "encrypted" else row.value,
            "type": row.type,
        }
        for row in rows
    ]


async def _fetch_stored_encrypted_value(owner_column: Column, owner_id: str, scope: str, keys: list[str]) -> str | None:
    """Return the stored ciphertext of an existing encrypted row among ``keys``.

    Keys are tried in order, so callers list the current key first and the
    previous (pre-rename) key second.

    Args:
        owner_column: The owner column (``project_id`` or ``user_id``).
        owner_id: The owner id to match.
        scope: ``"project"`` or ``"user"``.
        keys: Candidate environment variable names, in preference order.

    Returns:
        str | None: The stored encrypted value, or None when no candidate
            row is encrypted.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            select(project_environments.c.key, project_environments.c.value, project_environments.c.type).where(
                (owner_column == owner_id)
                & (project_environments.c.key.in_(keys))
                & (project_environments.c.scope == scope)
            )
        )
        rows = {row.key: row for row in result.fetchall()}
    for key in keys:
        row = rows.get(key)
        if row is not None and row.type == "encrypted":
            return row.value
    return None


async def _resolve_encrypted_env_value(
    *,
    key: str,
    value: str,
    previous_key: str | None,
    owner_column: Column,
    owner_id: str,
    scope: str,
) -> str:
    """Return the ciphertext to store for an encrypted environment variable.

    A non-blank ``value`` is encrypted fresh; a blank one reuses the stored
    ciphertext of the row under ``key`` or ``previous_key``, so editing or
    renaming an encrypted variable without re-entering the secret preserves
    it. Falls back to encrypting the blank value when no encrypted row exists.

    Args:
        key: The environment variable name.
        value: The new plaintext value, possibly blank.
        previous_key: Optional prior key when renaming an existing entry.
        owner_column: The owner column (``project_id`` or ``user_id``).
        owner_id: The owner id to match.
        scope: ``"project"`` or ``"user"``.

    Returns:
        str: The ciphertext to store.
    """
    from demetra.services.persistence.encryption import encrypt_str

    if value.strip():
        return encrypt_str(plaintext=value)
    keys = [key]
    if previous_key and previous_key != key:
        keys.append(previous_key)
    stored = await _fetch_stored_encrypted_value(owner_column=owner_column, owner_id=owner_id, scope=scope, keys=keys)
    return stored if stored is not None else encrypt_str(plaintext=value)


async def _delete_previous_environment_key(
    connection: AsyncSession,
    *,
    owner_column: Column,
    owner_id: str,
    key: str,
    previous_key: str | None,
    scope: str,
) -> None:
    """Delete the old row after an environment variable rename.

    No-op when the rename carries no previous key or it matches the new key.

    Args:
        connection: An open transaction to run the delete within.
        owner_column: The owner column (``project_id`` or ``user_id``).
        owner_id: The owner id to match.
        key: The new environment variable name.
        previous_key: Optional prior key when renaming an existing entry.
        scope: ``"project"`` or ``"user"``.
    """
    if not previous_key or previous_key == key:
        return
    await connection.execute(
        delete(project_environments).where(
            (owner_column == owner_id)
            & (project_environments.c.key == previous_key)
            & (project_environments.c.scope == scope)
        )
    )


async def upsert_project_environment(
    project_id: str,
    user_id: str,
    key: str,
    value: str,
    env_type: str = "text",
    previous_key: str | None = None,
) -> dict:
    """Create or update a project environment variable.

    Encrypted values are encrypted before storage. When ``value`` is blank
    the stored ciphertext of the row under ``key`` or ``previous_key`` is
    reused, so editing or renaming an encrypted variable without re-entering
    the secret preserves it. The row is scoped to ``"project"``.

    Args:
        project_id: The project id.
        user_id: The owning user id for verification.
        key: The environment variable name.
        value: The environment variable value.
        env_type: ``"text"`` or ``"encrypted"``.
        previous_key: Optional prior key when renaming an existing entry.

    Returns:
        dict: The created or updated entry with the value masked when
            encrypted.

    Raises:
        LookupError: When the project is not owned by the user.
        RuntimeError: When the database returns no row.
    """
    from uuid import uuid4

    from demetra.library.models import ENCRYPTED_VALUE_MASK

    if not await get_project_by_id(project_id=project_id, user_id=user_id):
        raise LookupError("Project not found")

    stored_value: str
    if env_type == "encrypted":
        stored_value = await _resolve_encrypted_env_value(
            key=key,
            value=value,
            previous_key=previous_key,
            owner_column=project_environments.c.project_id,
            owner_id=project_id,
            scope="project",
        )
    else:
        stored_value = value

    async with get_transaction() as connection:
        result = await connection.execute(
            text(
                """
                INSERT INTO project_environment (id, project_id, key, value, type, scope)
                VALUES (:id, :project_id, :key, :value, :type, 'project')
                ON CONFLICT (project_id, key) WHERE project_id IS NOT NULL DO UPDATE SET
                    value = EXCLUDED.value,
                    type = EXCLUDED.type
                RETURNING id, type
                """
            ),
            {
                "id": str(uuid4()),
                "project_id": project_id,
                "key": key,
                "value": stored_value,
                "type": env_type,
            },
        )
        row = result.fetchone()
        await _delete_previous_environment_key(
            connection=connection,
            owner_column=project_environments.c.project_id,
            owner_id=project_id,
            key=key,
            previous_key=previous_key,
            scope="project",
        )

    if row is None:
        raise RuntimeError("Failed to insert project environment")

    return {
        "id": row.id,
        "project_id": project_id,
        "key": key,
        "value": ENCRYPTED_VALUE_MASK if env_type == "encrypted" else value,
        "type": row.type,
    }


async def delete_project_environment(project_id: str, user_id: str, key: str) -> None:
    """Delete an environment variable from a project.

    Args:
        project_id: The project id.
        user_id: The owning user id for verification.
        key: The environment variable name to delete.

    Raises:
        LookupError: When the project is not owned by the user.
    """
    if not await get_project_by_id(project_id=project_id, user_id=user_id):
        raise LookupError("Project not found")

    async with get_connection() as connection:
        await connection.execute(
            delete(project_environments).where(
                (project_environments.c.project_id == project_id)
                & (project_environments.c.key == key)
                & (project_environments.c.scope == "project")
            )
        )
        await connection.commit()


async def get_user_environments_decrypted(user_id: str) -> dict[str, str]:
    """Return the decrypted user-shared environment variables of a user.

    Encrypted values are decrypted on read; failures yield an empty value.
    Only rows scoped to ``"user"`` are returned.

    Args:
        user_id: The user id.

    Returns:
        dict[str, str]: The user-shared environment as a key-value mapping.
    """
    from demetra.services.persistence.encryption import decrypt_str

    async with get_connection() as connection:
        result = await connection.execute(
            select(project_environments).where(
                (project_environments.c.user_id == user_id) & (project_environments.c.scope == "user")
            )
        )
        rows = result.fetchall()

    env: dict[str, str] = {}
    for row in rows:
        if row.type == "encrypted":
            try:
                env[row.key] = decrypt_str(row.value)
            except ValueError:
                logger.exception("Failed to decrypt user env var '%s' for user '%s'", row.key, user_id)
                env[row.key] = ""
        else:
            env[row.key] = row.value
    return env


async def list_user_environments(user_id: str) -> list[dict]:
    """List a user's shared environment entries, masking sensitive values.

    Values are masked when the row is encrypted or when the key matches the
    sensitive-key pattern (``*TOKEN*|*SECRET*|*KEY*|*PASSWORD*``).

    Args:
        user_id: The user id.

    Returns:
        list[dict]: One entry per environment variable; sensitive values are
            replaced with a mask.
    """
    from demetra.library.models import ENCRYPTED_VALUE_MASK, is_sensitive_key

    async with get_connection() as connection:
        result = await connection.execute(
            select(project_environments).where(
                (project_environments.c.user_id == user_id) & (project_environments.c.scope == "user")
            )
        )
        rows = result.fetchall()
    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "key": row.key,
            "value": (ENCRYPTED_VALUE_MASK if row.type == "encrypted" or is_sensitive_key(row.key) else row.value),
            "type": row.type,
        }
        for row in rows
    ]


async def upsert_user_environment(
    user_id: str,
    key: str,
    value: str,
    env_type: str = "text",
    previous_key: str | None = None,
) -> dict:
    """Create or update a user-shared environment variable.

    Encrypted values are encrypted before storage. When ``value`` is blank
    the stored ciphertext of the row under ``key`` or ``previous_key`` is
    reused, so editing or renaming an encrypted variable without re-entering
    the secret preserves it. The row is scoped to ``"user"`` with no project
    link.

    Args:
        user_id: The user id.
        key: The environment variable name.
        value: The environment variable value.
        env_type: ``"text"`` or ``"encrypted"``.
        previous_key: Optional prior key when renaming an existing entry.

    Returns:
        dict: The created or updated entry with the value masked when
            encrypted.

    Raises:
        LookupError: When the user does not exist.
        RuntimeError: When the database returns no row.
    """
    from uuid import uuid4

    from demetra.library.models import ENCRYPTED_VALUE_MASK, is_sensitive_key

    if not await get_user_by_id(user_id=user_id):
        raise LookupError("User not found")

    stored_value: str
    if env_type == "encrypted":
        stored_value = await _resolve_encrypted_env_value(
            key=key,
            value=value,
            previous_key=previous_key,
            owner_column=project_environments.c.user_id,
            owner_id=user_id,
            scope="user",
        )
    else:
        stored_value = value

    async with get_transaction() as connection:
        result = await connection.execute(
            text(
                """
                INSERT INTO project_environment (id, user_id, key, value, type, scope)
                VALUES (:id, :user_id, :key, :value, :type, 'user')
                ON CONFLICT (user_id, key) WHERE user_id IS NOT NULL DO UPDATE SET
                    value = EXCLUDED.value,
                    type = EXCLUDED.type
                RETURNING id, type
                """
            ),
            {
                "id": str(uuid4()),
                "user_id": user_id,
                "key": key,
                "value": stored_value,
                "type": env_type,
            },
        )
        row = result.fetchone()
        await _delete_previous_environment_key(
            connection=connection,
            owner_column=project_environments.c.user_id,
            owner_id=user_id,
            key=key,
            previous_key=previous_key,
            scope="user",
        )

    if row is None:
        raise RuntimeError("Failed to insert user environment")

    return {
        "id": row.id,
        "user_id": user_id,
        "key": key,
        "value": ENCRYPTED_VALUE_MASK if env_type == "encrypted" or is_sensitive_key(key) else value,
        "type": row.type,
    }


async def delete_user_environment(user_id: str, key: str) -> None:
    """Delete a user-shared environment variable.

    Args:
        user_id: The user id.
        key: The environment variable name to delete.

    Raises:
        LookupError: When the user does not exist.
    """
    if not await get_user_by_id(user_id=user_id):
        raise LookupError("User not found")

    async with get_connection() as connection:
        await connection.execute(
            delete(project_environments).where(
                (project_environments.c.user_id == user_id)
                & (project_environments.c.key == key)
                & (project_environments.c.scope == "user")
            )
        )
        await connection.commit()


async def delete_project(project_id: str, user_id: str) -> bool:
    """Delete a user-scoped project together with its environment entries.

    Args:
        project_id: The project id.
        user_id: The owning user id.

    Returns:
        bool: True when the project was deleted, False when it did not exist.

    Raises:
        ValueError: When the project still owns chat sessions, which would be
            orphaned by the cascade.
    """
    async with get_transaction() as connection:
        existing = await connection.execute(
            select(projects.c.id).where((projects.c.id == project_id) & (projects.c.user_id == user_id))
        )
        if not existing.fetchone():
            return False
        has_chats = await connection.execute(
            select(tasks.c.id).where((tasks.c.project_id == project_id) & (tasks.c.kind == "chat")).limit(1)
        )
        if has_chats.fetchone():
            raise ValueError("Project still has chat sessions")
        await connection.execute(delete(project_environments).where(project_environments.c.project_id == project_id))
        await connection.execute(
            delete(projects).where((projects.c.id == project_id) & (projects.c.user_id == user_id))
        )
    return True


CHAT_TASK_ID_PREFIX = "CH-"


def chat_task_id(chat_id: int) -> str:
    """Return the task id used by a chat-mode session.

    Args:
        chat_id: The ``chats`` serial id.

    Returns:
        str: The task id, e.g. ``"CH-12"``.
    """
    return f"{CHAT_TASK_ID_PREFIX}{chat_id}"


def _chat_select():
    """Return a chat select statement with the owning project's name joined in.

    Returns:
        Select: A select of ``chats`` plus the ``tasks`` columns and the
            ``project_name`` label read by :func:`_chat_from_row`.
    """
    return (
        select(chats.c.id.label("chat_id"), tasks, projects.c.name.label("project_name"))
        .join(tasks, tasks.c.id == chats.c.task_id)
        .join(projects, projects.c.id == tasks.c.project_id)
    )


def _chat_from_row(row) -> Chat:
    """Convert a joined ``chats``/``tasks`` row into a Chat dataclass.

    Args:
        row: A SQLAlchemy row from the chat select.

    Returns:
        Chat: The mapped chat record.
    """
    return Chat(
        id=row.id,
        chat_id=row.chat_id,
        identifier=row.identifier,
        title=row.title,
        description=row.description or "",
        priority=row.priority or 0,
        state=row.state,
        url=row.url,
        tags=list(row.tags or []),
        user_id=row.user_id,
        project_id=row.project_id,
        project_name=row.project_name,
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


def _chat_message_from_row(message: Message) -> ChatMessage:
    """Convert a stored message into a ChatMessage dataclass.

    Args:
        message: The stored message.

    Returns:
        ChatMessage: The mapped chat message record.
    """
    return ChatMessage(
        id=message.id,
        task_id=message.task_id,
        parent_id=message.parent_id,
        related_id=message.related_id,
        source=message.source,
        external_id=message.external_id,
        author_id=message.author_id,
        author_name=message.author_name,
        is_system=message.is_system,
        is_added_to_context=message.is_added_to_context,
        kind=message.kind,
        body=message.body,
        created_at=message.created_at,
    )


async def create_chat(
    *,
    user_id: str,
    project_id: str,
    title: str,
    description: str,
    tags: list[str] | None = None,
) -> Chat:
    """Create a chat-mode task together with its pending session row.

    The serial id is reserved with ``nextval`` so the ``CH-<id>`` task id is
    known before any row exists. The generic task row is inserted first because
    both the session and the chat reference it, and all three are committed in
    a single transaction so the worker never observes a partial chat. The new
    session starts in the ``draft`` step and no workflow is enqueued: the chat
    is only run once the user explicitly starts it. The session status is
    broadcast after the commit, so a watcher opened before the chat existed
    receives the ``draft`` status.

    Args:
        user_id: The owning user id.
        project_id: The project the chat runs against.
        title: The chat title.
        description: The initial task description.
        tags: Optional functional tags (e.g. ``Research``).

    Returns:
        Chat: The created chat record.
    """
    now = datetime.now(UTC)
    async with get_transaction() as connection:
        sequence = await connection.execute(text("SELECT nextval(pg_get_serial_sequence('chats', 'id')) AS id"))
        chat_id = sequence.scalar_one()
        task_id = chat_task_id(chat_id)
        await connection.execute(
            insert(tasks).values(
                id=task_id,
                kind="chat",
                identifier=task_id,
                title=title,
                description=description,
                priority=0,
                state="initial",
                url=None,
                tags=list(tags or []),
                project_id=project_id,
                user_id=user_id,
                created_at=now,
                updated_at=now,
            )
        )
        await connection.execute(
            insert(sessions).values(
                task_id=task_id,
                name=f"{task_id}: {title}",
                session_id=None,
                build_plan="",
                posted_to_linear=False,
                step="draft",
                is_research=False,
                project_id=project_id,
                user_id=user_id,
                run_attempts=0,
                attempts_exhausted=False,
                listener_attempts=0,
                review_attempts=0,
                pr_link=None,
                linear_link=None,
                research_report=None,
                created_at=now,
                updated_at=now,
            )
        )
        await connection.execute(insert(chats).values(id=chat_id, task_id=task_id))
        project_row = await connection.execute(select(projects.c.name).where(projects.c.id == project_id))
        project_name = project_row.scalar_one()

    await _broadcast_session_state(task_id=task_id)

    return Chat(
        id=task_id,
        chat_id=chat_id,
        identifier=task_id,
        title=title,
        description=description,
        priority=0,
        state="initial",
        url=None,
        tags=list(tags or []),
        user_id=user_id,
        project_id=project_id,
        project_name=project_name,
        created_at=now.isoformat(),
        updated_at=now.isoformat(),
    )


async def get_chat_by_task_id(task_id: str) -> Chat | None:
    """Return a chat-mode task by its task id, without user scoping.

    Args:
        task_id: The ``CH-<id>`` task id.

    Returns:
        Chat | None: The chat record, or None when the task is a Linear task.
    """
    async with get_connection() as connection:
        result = await connection.execute(_chat_select().where(chats.c.task_id == task_id))
        row = result.fetchone()
    return _chat_from_row(row) if row else None


async def get_chat(task_id: str, user_id: str) -> Chat | None:
    """Return a user-scoped chat-mode task by its task id.

    Args:
        task_id: The ``CH-<id>`` task id.
        user_id: The owning user id.

    Returns:
        Chat | None: The chat record, or None when it does not exist or is
            owned by another user.
    """
    async with get_connection() as connection:
        result = await connection.execute(
            _chat_select().where((chats.c.task_id == task_id) & (tasks.c.user_id == user_id))
        )
        row = result.fetchone()
    return _chat_from_row(row) if row else None


async def list_chats(user_id: str, tag: str | None = None) -> list[Chat]:
    """List chat-mode tasks for a user, newest first.

    Args:
        user_id: The owning user id.
        tag: Optional tag filter.

    Returns:
        list[Chat]: The matching chat records.
    """
    query = _chat_select().where(tasks.c.user_id == user_id)
    if tag is not None:
        query = query.where(tasks.c.tags.contains([tag]))
    async with get_connection() as connection:
        result = await connection.execute(query.order_by(tasks.c.created_at.desc()))
        rows = result.fetchall()
    return [_chat_from_row(row) for row in rows]


async def update_chat(
    *,
    task_id: str,
    user_id: str,
    title: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
) -> Chat | None:
    """Update the editable fields of a chat-mode task.

    Only the fields that are supplied are written, so a caller can change the
    title without touching the description or the tags. The session display
    name is kept in sync with the title so the sidebar entry keeps matching the
    chat. The update is scoped by the owning user, so another user's chat is
    reported as absent.

    Args:
        task_id: The ``CH-<id>`` task id.
        user_id: The owning user id.
        title: Optional new title.
        description: Optional new description.
        tags: Optional new tag list, already normalised by the caller.

    Returns:
        Chat | None: The updated chat record, or None when the chat does not
            exist or is owned by another user.
    """
    values: dict = {"updated_at": datetime.now(UTC)}
    if title is not None:
        values["title"] = title
    if description is not None:
        values["description"] = description
    if tags is not None:
        values["tags"] = list(tags)
    async with get_transaction() as connection:
        result = await connection.execute(
            update(tasks)
            .where((tasks.c.id == task_id) & (tasks.c.user_id == user_id) & (tasks.c.kind == "chat"))
            .values(**values)
        )
        if getattr(result, "rowcount", 0) == 0:
            return None
        if title is not None:
            await connection.execute(
                update(sessions).where(sessions.c.task_id == task_id).values(name=f"{task_id}: {title}")
            )
        row = await connection.execute(_chat_select().where(chats.c.task_id == task_id))
        chat_row = row.fetchone()
    return _chat_from_row(chat_row) if chat_row else None


async def post_chat_message(
    *,
    task_id: str,
    body: str,
    author_id: str | None = None,
    is_system: bool = False,
    kind: ChatMessageKind = "message",
) -> ChatMessage | None:
    """Append a message to a chat-mode thread.

    The existence check and the insert run in one transaction, and the task
    row is locked for the append. A deletion that races with the append
    therefore either happens before the check, which reports the chat as
    gone, or after the commit, which removes the message with the chat. The
    task is never recreated by the append.

    Args:
        task_id: The ``CH-<id>`` task id.
        body: The message body.
        author_id: The authoring user id, or None for system messages.
        is_system: Whether the message was produced by the workflow.
        kind: The message kind (``message``, ``question``, ``plan``, ...).

    Returns:
        ChatMessage | None: The created message, or None when the chat does not
            exist.
    """
    async with get_transaction() as connection:
        task = await connection.execute(select(tasks.c.id).where(tasks.c.id == task_id).with_for_update())
        if task.fetchone() is None:
            return None
        chat = await connection.execute(select(chats.c.id).where(chats.c.task_id == task_id))
        if chat.fetchone() is None:
            return None
        message = await _insert_message(
            connection,
            task_id=task_id,
            body=body,
            kind=kind,
            source="chat",
            author_id=author_id,
            is_system=is_system,
        )
    return _chat_message_from_row(message)


async def post_chat_answer(
    *,
    task_id: str,
    question_id: str,
    body: str,
    author_id: str | None = None,
) -> ChatMessage | None:
    """Store a user answer linked to a plan question in a chat thread.

    The task row is locked and the question is validated in the same
    transaction as the insert, so an answer cannot be attached to a deleted
    chat or to a message of another task.

    Args:
        task_id: The ``CH-<id>`` task id.
        question_id: The id of the question message being answered.
        body: The answer body.
        author_id: The id of the user who wrote the answer.

    Returns:
        ChatMessage | None: The stored answer, or None when the chat is gone
            or the question does not belong to it.
    """
    async with get_transaction() as connection:
        task = await connection.execute(select(tasks.c.id).where(tasks.c.id == task_id).with_for_update())
        if task.fetchone() is None:
            return None
        chat = await connection.execute(select(chats.c.id).where(chats.c.task_id == task_id))
        if chat.fetchone() is None:
            return None
        question = await connection.execute(
            select(messages.c.id).where(
                (messages.c.id == question_id) & (messages.c.task_id == task_id) & (messages.c.kind == "question")
            )
        )
        if question.fetchone() is None:
            return None
        message = await _insert_message(
            connection,
            task_id=task_id,
            body=body,
            kind="answer",
            source="chat",
            author_id=author_id,
            related_id=question_id,
        )
    return _chat_message_from_row(message)


async def mark_messages_added_to_context(*, message_ids: list[str]) -> None:
    """Flag messages that have been compiled into the plan agent's input.

    Args:
        message_ids: The ids of the question and answer rows that were used.
    """
    if not message_ids:
        return
    async with get_connection() as connection:
        await connection.execute(
            update(messages).where(messages.c.id.in_(message_ids)).values(is_added_to_context=True)
        )
        await connection.commit()


async def list_chat_messages(task_id: str) -> list[ChatMessage]:
    """Return a chat thread in recording order.

    Args:
        task_id: The ``CH-<id>`` task id.

    Returns:
        list[ChatMessage]: The chat messages, oldest first.
    """
    stored = await list_messages(task_id, source="chat")
    return [_chat_message_from_row(message) for message in stored]


RESUMABLE_CHAT_STEPS = ("awaiting_input", "failed", "completed", "researched", "timed_out")

RERUNNABLE_CHAT_STEPS = ("failed", "awaiting_input", "timed_out")

RUNNABLE_CHAT_STEPS = ("draft",)


async def claim_session_for_rerun(task_id: str, allowed_steps: tuple[str, ...] = RERUNNABLE_CHAT_STEPS) -> bool:
    """Atomically claim a stopped chat session for a rerun.

    Unlike :func:`claim_session_for_resume`, this keeps the recorded build plan,
    the posted flag and the run-attempt counter intact, so the workflow resumes
    the previous run instead of re-planning from scratch. The exception is a
    plan that is not actually approved — either it was never posted (the plan
    agent stopped with open questions before the plan reached the thread) or
    the posted flag carries no plan content. Keeping either would start a
    rerun with an unusable plan, so those sessions restart at ``initial`` with
    the saved plan cleared and the posted flag reset, which also makes the
    claim exclusive because a second rerun sees a non-rerunnable step. A
    restart records an ``initial`` step row so the timeline shows the
    discarded run. A session parked at ``timed_out`` is rerunnable, and the
    step write clears that marker so the new run starts with a fresh budget.

    Args:
        task_id: The task id.
        allowed_steps: Session steps that may be rerun.

    Returns:
        bool: True when this call claimed the session, False when it was not in
            a rerunnable step (or another request claimed it first).
    """
    approved = sessions.c.posted_to_linear.is_(True) & (sessions.c.build_plan != "")
    async with get_connection() as connection:
        result = await connection.execute(
            update(sessions)
            .where(sessions.c.task_id == task_id, sessions.c.step.in_(allowed_steps))
            .values(
                step=case((approved, "build"), else_="initial"),
                build_plan=case((approved, sessions.c.build_plan), else_=""),
                posted_to_linear=case((approved, sessions.c.posted_to_linear), else_=False),
                active_steps=[],
                updated_at=datetime.now(UTC),
            )
        )
        await connection.commit()
    if getattr(result, "rowcount", 0) == 0:
        return False
    async with get_connection() as connection:
        row = await connection.execute(select(sessions.c.step).where(sessions.c.task_id == task_id))
        step = row.scalar()
    if step == "initial":
        await record_session_step(task_id=task_id, step="initial", repeat=True)
    return True


async def claim_session_for_run(task_id: str, allowed_steps: tuple[str, ...] = RUNNABLE_CHAT_STEPS) -> bool:
    """Atomically claim a draft chat session for its first run.

    The step check and the move happen in one conditional ``UPDATE`` so two
    concurrent Run requests cannot both start a workflow: the loser sees an
    affected-row count of zero. Only the ``draft`` step is accepted, so a chat
    that already started cannot be run a second time. The build plan, posted
    flag and run counters are left untouched — they are already empty on a
    fresh draft. The claimed session broadcasts its new status, since the step
    is part of what watchers display.

    Args:
        task_id: The task id.
        allowed_steps: Session steps that may be run.

    Returns:
        bool: True when this call claimed the session, False when it was not in
            a runnable step (or another request claimed it first).
    """
    async with get_connection() as connection:
        result = await connection.execute(
            update(sessions)
            .where(sessions.c.task_id == task_id, sessions.c.step.in_(allowed_steps))
            .values(step="initial", active_steps=[], updated_at=datetime.now(UTC))
        )
        await connection.commit()
    claimed = getattr(result, "rowcount", 0) > 0
    if claimed:
        await _broadcast_session_state(task_id=task_id)
    return claimed


async def claim_session_for_resume(task_id: str, allowed_steps: tuple[str, ...] = RESUMABLE_CHAT_STEPS) -> bool:
    """Atomically claim a stopped session for a new run.

    The reset and the step check happen in one conditional ``UPDATE`` so two
    concurrent resume requests cannot both start a workflow: the loser sees an
    affected-row count of zero. Only stopped steps are accepted, which keeps a
    run from overlapping an active one. Clears the build plan (so the plan step
    re-runs with the updated thread as task context), the posted flag and the
    run-attempt and review-round counters, then moves the session back to
    ``initial``. A claimed session broadcasts its new status, since the step is
    part of what watchers display. A session parked at ``timed_out`` is resumable,
    and the reset to ``initial`` clears that marker.

    Args:
        task_id: The task id.
        allowed_steps: Session steps that may be resumed.

    Returns:
        bool: True when this call claimed the session, False when it was not in
            a resumable step (or another request claimed it first).
    """
    async with get_connection() as connection:
        result = await connection.execute(
            update(sessions)
            .where(sessions.c.task_id == task_id, sessions.c.step.in_(allowed_steps))
            .values(
                build_plan="",
                posted_to_linear=False,
                run_attempts=0,
                review_attempts=0,
                step="initial",
                active_steps=[],
                updated_at=datetime.now(UTC),
            )
        )
        await connection.commit()
    claimed = getattr(result, "rowcount", 0) > 0
    if claimed:
        await _broadcast_session_state(task_id=task_id)
    return claimed


async def _remove_session_worktree(project: Project, branch_name: str) -> None:
    """Force-remove the worktree a session used, when one is still present.

    The VCS helpers are imported here because the vcs package facade imports
    github, which in turn imports this module.

    Args:
        project: The project that owns the worktree.
        branch_name: The branch the worktree was created for.
    """
    from demetra.services.vcs.git import get_worktree_path, git_worktree_exists, git_worktree_remove

    if not git_worktree_exists(project=project, branch_name=branch_name):
        return

    await git_worktree_remove(
        target_path=project.local_path,
        worktree_path=get_worktree_path(project=project, branch_name=branch_name),
        force=True,
        project_id=project.id,
    )


async def delete_session(task_id: str, user_id: str) -> bool:
    """Delete a user-scoped session, its log file and its worktree.

    The session, its history, its agent sessions and the chat task are
    deleted in one transaction, so a failure never leaves a chat task, a chat
    row and its messages behind without a session. The deletion is broadcast
    after the commit so open watcher sockets learn that the session is gone.
    Worktree removal is best-effort after the commit, so a worktree that cannot
    be removed does not fail an otherwise successful deletion.

    Args:
        task_id: The Linear task identifier.
        user_id: The owning user id.

    Returns:
        bool: True when the session existed and was deleted, otherwise False.
    """
    from demetra.settings import LOG_DIR

    if not SAFE_TASK_ID_PATTERN.fullmatch(task_id):
        return False

    task = await get_task(task_id=task_id)
    project_row = await get_project_by_id_system(project_id=task.project_id) if task and task.project_id else None

    async with get_transaction() as connection:
        result = await connection.execute(
            delete(sessions)
            .where((sessions.c.task_id == task_id) & (sessions.c.user_id == user_id))
            .returning(sessions.c.task_id)
        )
        row = result.fetchone()
        if not row:
            return False
        await connection.execute(delete(session_history).where(session_history.c.task_id == task_id))
        await connection.execute(delete(agent_sessions).where(agent_sessions.c.task_id == task_id))
        kind = await connection.execute(select(tasks.c.kind).where(tasks.c.id == task_id))
        kind_row = kind.fetchone()
        if kind_row is not None and kind_row.kind == "chat":
            await connection.execute(delete(tasks).where(tasks.c.id == task_id))

    await publish_session_status(task_id=task_id, user_id=user_id, state=deleted_session_state())

    if task is not None and project_row is not None and project_row.get("local_path"):
        project = Project(**project_row)
        project.local_path = Path(project.local_path)
        try:
            await _remove_session_worktree(project=project, branch_name=task.slug)
        except (OSError, RuntimeError):
            logger.warning(f"Failed to remove worktree for deleted session {task_id}")

    sessions_log_dir = (LOG_DIR / "sessions").resolve()
    log_path = (sessions_log_dir / f"{task_id}.log").resolve()
    try:
        log_path.relative_to(sessions_log_dir)
    except ValueError:
        return True

    if log_path.exists():
        try:
            log_path.unlink()
        except OSError:
            pass

    return True
