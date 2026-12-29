import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Self
from uuid import uuid4

from slugify import slugify

from demetra.library.constants import FASTTRACK_LABEL
from demetra.library.exceptions import AgentFailureError, EnvironmentConfigError
from demetra.library.types import FeedbackLoops, OpenRouterConfig, WaitlistStatus


StepType = Literal[
    "draft",
    "initial",
    "plan",
    "research",
    "build",
    "validate",
    "review",
    "lint",
    "test",
    "wiki",
    "push",
    "merge",
    "rebase",
    "completed",
    "failed",
    "awaiting_input",
    "researched",
    "merged",
    "test_plan",
    "tests",
    "fix",
    "timed_out",
]


TaskKind = Literal["linear", "chat"]

MessageSource = Literal["chat", "linear"]

ChatMessageKind = Literal["message", "question", "answer", "plan", "failure", "research", "status", "comment"]


@dataclass(frozen=True, kw_only=True)
class AgentFailure:
    """Result of classifying a non-zero agent exit against known signatures."""

    code: str
    error_class: type[AgentFailureError]
    retryable: bool
    retry_after_ms: int | None = None


@dataclass(kw_only=True)
class Message:
    """A message in a task's conversation history.

    Messages are the unified history of a task: chat turns for chat tasks and
    mirrored Linear comments for Linear tasks.
    """

    id: str
    task_id: str
    body: str
    created_at: str
    parent_id: str | None = None
    related_id: str | None = None
    source: MessageSource = "chat"
    external_id: str | None = None
    author_id: str | None = None
    author_name: str | None = None
    is_system: bool = False
    is_added_to_context: bool = False
    kind: ChatMessageKind = "message"


@dataclass(kw_only=True)
class Task:
    """Base entity for a unit of work handled by Demetra.

    A task is either backed by a Linear issue (``kind="linear"``) or by a chat
    session (``kind="chat"``). The fields below are the ones every source can
    supply; source-specific fields live on the subtypes.

    The dataclass is keyword-only so that subtypes can add defaulted fields
    without tripping the "non-default argument follows default argument"
    error that plain dataclass inheritance raises.
    """

    id: str
    kind: TaskKind
    identifier: str
    title: str
    description: str = ""
    priority: int = 0
    state: str | None = None
    url: str | None = None
    tags: list[str] = field(default_factory=list)
    project_id: str | None = None
    project_name: str | None = None
    user_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    messages: list[Message] = field(default_factory=list)

    @property
    def full_title(self) -> str:
        """Return the identifier and title combined into a single display string.

        Returns:
            str: The stripped identifier and title separated by a colon,
                e.g. ``"DEMETRA-123: Add auth"``.
        """
        return f"{self.identifier.strip()}: {self.title.strip()}"

    @property
    def message_bodies(self) -> list[str]:
        """Return the bodies of the task's context messages.

        Returns:
            list[str]: The message bodies in recording order.
        """
        return [message.body for message in self.messages]

    @property
    def text(self) -> str:
        """Return the task body formatted for LLM consumption.

        Includes the title and description, and appends any messages when
        present.

        Returns:
            str: The prompt-ready task text, optionally with messages.
        """
        bodies = self.message_bodies
        if bodies:
            return f"{self.title.strip()}\n({self.description.strip()})\n\nComments:\n{'\n'.join(bodies)}"
        return f"{self.title.strip()}\n({self.description.strip()})"

    @property
    def slug(self) -> str:
        """Return a URL-friendly slug derived from the identifier and title.

        Returns:
            str: A slugified string, e.g. ``"demetra-123-add-auth"``.
        """
        return slugify(f"{self.identifier.strip()}-{self.title.strip()}")


@dataclass(kw_only=True)
class LinearTask(Task):
    """A task backed by a Linear issue."""

    kind: TaskKind = "linear"
    linear_issue_id: str | None = None
    linear_identifier: str | None = None
    linear_state_id: str | None = None
    linear_state_name: str | None = None
    linear_project_id: str | None = None
    branch_name: str | None = None


@dataclass(kw_only=True)
class Chat(Task):
    """A task backed by a chat session."""

    kind: TaskKind = "chat"
    chat_id: int | None = None


@dataclass(kw_only=True)
class ChatMessage(Message):
    """A message written into a chat thread."""

    source: MessageSource = "chat"


@dataclass(kw_only=True)
class LinearComment(Message):
    """A comment mirrored from a Linear issue."""

    source: MessageSource = "linear"
    kind: ChatMessageKind = "comment"


@dataclass
class CreateChat:
    title: str
    description: str
    project_id: str
    tags: list[str] = field(default_factory=list)


@dataclass
class UpdateChat:
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None


@dataclass
class CreateChatMessage:
    body: str


@dataclass
class CreateChatAnswer:
    body: str


@dataclass
class ChatTemplate:
    name: str
    label: str
    content: str


@dataclass
class TokenUsage:
    input: int = 0
    output: int = 0
    reasoning: int = 0
    cache_read: int = 0
    cache_write: int = 0
    context: int | None = None

    @property
    def total(self) -> int:
        """Return the sum of all recorded token counts.

        Returns:
            int: Total tokens across input, output, reasoning, cache reads and
                cache writes.
        """
        return self.input + self.output + self.reasoning + self.cache_read + self.cache_write


@dataclass
class ModelPrice:
    """USD price per one million tokens for one model of one provider.

    The four rates are kept disjoint: ``input`` excludes cached prompt tokens
    and ``output`` excludes reasoning tokens, matching :class:`TokenUsage`.
    """

    provider: str
    source: str
    input: float = 0.0
    output: float = 0.0
    cache_read: float = 0.0
    cache_write: float = 0.0


@dataclass
class ToolUsage:
    name: str
    calls: int = 0
    succeeded: int = 0
    failed: int = 0
    duration_ms: int = 0


@dataclass
class SessionHistory:
    id: str
    session_id: str | None
    step: str
    created_at: str
    task_id: str | None = None
    agent_session_id: str | None = None
    kind: str = "step"
    length: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    context_tokens: int | None = None
    cost: float | None = None
    price: dict[str, float] | None = None
    model: str | None = None
    agent: str | None = None
    tool_usage: list[ToolUsage] = field(default_factory=list)
    message: str | None = None


@dataclass
class AgentSession:
    id: str
    task_id: str
    session_id: str
    step: str
    created_at: str
    updated_at: str
    agent: str | None = None
    model: str | None = None
    fork_of: str | None = None
    outcome: str | None = None
    is_primary: bool = False
    cursor_input: int | None = None
    cursor_output: int | None = None
    cursor_reasoning: int | None = None
    cursor_cache_read: int | None = None
    cursor_cache_write: int | None = None
    cursor_cost: float | None = None


@dataclass
class SessionExport:
    """Cumulative session usage plus attribution read from an opencode export.

    ``tokens`` is the session-level cumulative counter (``info.tokens``), not a
    per-message sum; the delta model in the persistence layer turns it into
    per-invocation deltas. ``context`` is a snapshot of the last assistant
    turn's input + cache read, consumed as a gauge, never as a delta.
    ``tool_usage`` maps each tool name to its invocation counts, already
    filtered by the caller's ``invoked_at`` watermark.
    """

    tokens: TokenUsage
    agent: str | None = None
    model: str | None = None
    cost: float | None = None
    outcome: str | None = None
    tool_usage: dict[str, ToolUsage] = field(default_factory=dict)


@dataclass
class Session:
    task_id: str
    build_plan: str
    posted_to_linear: bool
    created_at: str
    updated_at: str
    step: StepType = "initial"
    is_research: bool = False
    name: str | None = None
    session_id: str | None = None
    project_id: str | None = None
    user_id: str | None = None
    run_attempts: int = 0
    listener_attempts: int = 0
    review_attempts: int = 0
    pr_link: str | None = None
    linear_link: str | None = None
    research_report: str | None = None
    test_plan: str | None = None
    test_plan_posted: bool = False
    labels: list[str] = field(default_factory=list)

    @property
    def is_fasttrack(self) -> bool:
        """Return whether the session runs the FastTrack flow.

        A FastTrack session skips the test-plan and tests agents, so the plan
        and build agents implement the change and its tests on their own.

        Returns:
            bool: True when the session carries the FastTrack label.
        """
        return any(label.casefold() == FASTTRACK_LABEL.casefold() for label in self.labels)


@dataclass(frozen=True)
class SessionResumeState:
    """The persisted state a re-picked session resumes from.

    Read in one query on pickup so the watcher can decide whether the run
    starts from ``plan`` or ``build`` before the workflow subprocess begins:
    ``posted_to_linear`` is true only once the plan was approved and posted to
    the ticket, so it separates a session parked on unanswered plan questions
    from one parked after the plan was accepted.

    Attributes:
        step: The session's current workflow step.
        has_build_plan: Whether a non-empty build plan is stored.
        posted_to_linear: Whether the build plan was posted to the ticket.
    """

    step: str
    has_build_plan: bool
    posted_to_linear: bool


def finite_timestamp(value: object) -> float:
    """Coerce a persisted value to a finite timestamp.

    Args:
        value: The value read from a state file.

    Returns:
        float: The timestamp, or zero when it is missing or malformed.
    """
    if not isinstance(value, (int, float, str)):
        return 0.0
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return 0.0
    return timestamp if math.isfinite(timestamp) else 0.0


@dataclass
class DonePollCursor:
    """Where the Linear Done poll resumes its incremental read.

    ``updated_since`` is None until a poll succeeds, so the first poll after a
    watcher start reads the whole Done column once and reconciles anything
    missed while it was down; later polls only read the issues updated since.
    """

    updated_since: datetime | None = None


@dataclass
class DeployState:
    """Deploy daemon state persisted between poll cycles.

    ``last_deployed_sha`` is set only after a deploy succeeds, so a failed
    pull, build, migration or stack roll-out is retried once the minimum
    interval elapsed. ``last_failed_sha`` records the commit of the last
    reported failure, either a failed CI gate or a failed deploy, so the error
    is logged once per commit instead of on every poll. ``pending_recreate``
    records a deploy whose image was built but whose deployer task is still
    running the previous one, so the self-update is retried independently of a
    deploy.
    """

    last_deployed_sha: str | None = None
    last_deploy_at: float = 0.0
    last_failed_sha: str | None = None
    last_error: str | None = None
    pending_recreate: bool = False

    @classmethod
    def from_payload(cls, payload: dict) -> Self:
        """Build the state from its persisted JSON mapping.

        Unknown or malformed values fall back to the empty state so a state
        file written by an older daemon never stops the poll loop. A non-finite
        timestamp is rejected too: ``NaN`` and ``inf`` parse as floats but make
        every ``now - last_deploy_at`` comparison false, which would block
        deployments forever. The worker-generation fields of the retired
        blue/green swap are simply ignored.

        Args:
            payload: The decoded JSON object.

        Returns:
            DeployState: The state described by the payload.
        """
        return cls(
            last_deployed_sha=payload.get("last_deployed_sha"),
            last_deploy_at=finite_timestamp(value=payload.get("last_deploy_at")),
            last_failed_sha=payload.get("last_failed_sha"),
            last_error=payload.get("last_error"),
            pending_recreate=bool(payload.get("pending_recreate")),
        )


@dataclass
class DeployStatus:
    """Rollout progress of the worker service.

    ``updated`` counts the workers already running the target revision and
    ``busy`` counts those still running the previous one. ``target_revision``
    is the commit the rollout is converging on, and ``state`` is the Swarm
    update state (``completed``, ``paused``, ``none`` ...).
    """

    updated: int = 0
    busy: int = 0
    total: int = 0
    target_revision: str | None = None
    state: str | None = None

    @property
    def is_idle(self) -> bool:
        """Return whether every worker runs the target revision."""
        return self.busy == 0


@dataclass
class AppInfo:
    """The app version and the current worker rollout status."""

    version: str
    deploy: DeployStatus = field(default_factory=DeployStatus)


def empty_feedback_loops() -> FeedbackLoops:
    """Return the zero-valued feedback-loop counts shared by fresh sessions.

    Returns:
        FeedbackLoops: ``{"review": 0, "test": 0}``.
    """
    return FeedbackLoops(review=0, test=0)


@dataclass
class SessionState:
    step: str
    name: str
    is_research: bool = False
    is_chat: bool = False
    feedback_loops: FeedbackLoops = field(default_factory=empty_feedback_loops)
    active_steps: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    revision: int = field(default=0, compare=False)


EnvironmentType = Literal["text", "encrypted"]
ENCRYPTED_VALUE_MASK = "********"

EnvironmentScope = Literal["project", "user"]

SENSITIVE_KEY_PATTERN = re.compile(
    r"(?:TOKEN|SECRET|KEY|PASSWORD)$|(?:^|[\W_])(?:TOKEN|SECRET|KEY|PASSWORD)[\W_]", re.IGNORECASE
)


def is_sensitive_key(key: str) -> bool:
    """Return whether an environment key should be treated as sensitive.

    Keys containing the whole words ``TOKEN``, ``SECRET``, ``KEY`` or
    ``PASSWORD`` (case-insensitive) are masked in API responses and the
    React UI, even when stored as plaintext. A keyword matches when it is
    delimited by start/end or a non-alnum character (like ``_``, ``-`` or
    ``.``), or when it closes the key name at end-of-string (so concatenated
    names such as ``STRIPEAPIKEY`` or ``CLIENTPASSWORD`` are flagged too).
    Delimiter matching avoids false positives such as ``KEYBOARD_LAYOUT``,
    ``MONKEY_BUSINESS`` or ``TOKENIZATION`` while still matching
    ``GITHUB_TOKEN``, ``API_KEY`` and ``DB_PASSWORD``.

    Args:
        key: The environment variable name.

    Returns:
        bool: True when the key matches the sensitive-key pattern.
    """
    return SENSITIVE_KEY_PATTERN.search(key) is not None


@dataclass
class Environment:
    key: str
    value: str
    type: EnvironmentType = "text"
    project_id: str | None = None
    user_id: str | None = None
    scope: EnvironmentScope = "project"


@dataclass
class EnvironmentUpsert:
    value: str
    type: EnvironmentType = "text"
    previous_key: str | None = None


@dataclass
class EnvironmentEntry:
    id: str
    key: str
    value: str
    type: EnvironmentType = "text"
    scope: EnvironmentScope = "project"
    project_id: str | None = None
    user_id: str | None = None


@dataclass
class ProjectEnvironmentUpsert:
    value: str
    type: EnvironmentType = "text"
    previous_key: str | None = None


@dataclass
class ProjectEnvironmentEntry:
    id: str
    project_id: str
    key: str
    value: str
    type: EnvironmentType = "text"


@dataclass
class Project:
    id: str
    user_id: str | None
    linear_project_id: str | None
    name: str
    state: str
    repository_url: str
    repository_name: str
    repository_owner: str
    local_path: Path
    created_at: str
    updated_at: str
    _environment: dict[str, str] | None = None
    _user_environment: dict[str, str] | None = None

    @property
    def environment(self) -> dict[str, str]:
        """Return the cached environment variables for the project.

        Returns:
            dict[str, str]: The environment mapping, or an empty dict when no
                environment has been loaded yet.
        """
        if self._environment is None:
            return {}
        return self._environment

    @environment.setter
    def environment(self, value: dict[str, str]) -> None:
        """Set the cached environment variables for the project.

        Args:
            value: The environment mapping to cache.
        """
        self._environment = value

    @property
    def user_environment(self) -> dict[str, str]:
        """Return the cached user-shared environment for the project's owner.

        Returns:
            dict[str, str]: The user-shared environment mapping, or an empty
                dict when no environment has been loaded yet.
        """
        if self._user_environment is None:
            return {}
        return self._user_environment

    @user_environment.setter
    def user_environment(self, value: dict[str, str]) -> None:
        """Set the cached user-shared environment for the project's owner.

        Args:
            value: The user-shared environment mapping to cache.
        """
        self._user_environment = value


@dataclass
class CreateProject:
    name: str
    repository_url: str
    linear_project_id: str | None = None


@dataclass
class UpdateProject:
    name: str | None = None
    repository_url: str | None = None
    linear_project_id: str | None = None


def settings_default(key: str) -> str | None:
    """Return the ``settings.py`` default for a workflow environment key.

    The settings module is imported lazily so the library layer stays free of
    import-time configuration reads; only a key that misses both the project
    and user-shared env layers reaches this fallback.

    Args:
        key: The environment variable name.

    Returns:
        str | None: The configured default, or None when settings does not
            define the key.
    """
    from demetra.settings import CODERABBIT, DATABASE, LANGSMITH, LINEAR, OPENCODE, OPENROUTER

    match key:
        case "DB_HOST":
            return DATABASE["host"]
        case "DB_PORT":
            return str(DATABASE["port"])
        case "DB_USER":
            return DATABASE["user"]
        case "DB_NAME":
            return DATABASE["name"]

        case "OPENROUTER_API_KEY":
            return OPENROUTER["api_key"]
        case "OPENROUTER_MODEL":
            return OPENROUTER["model"]
        case "OPENROUTER_DECIDER_MODEL":
            return OPENROUTER["decider_model"]
        case "OPENROUTER_BASE_URL":
            return OPENROUTER["base_url"]

        case "LANGSMITH_TRACING":
            return "true" if LANGSMITH["tracing"] else "false"
        case "LANGSMITH_ENDPOINT":
            return LANGSMITH["endpoint"]
        case "LANGSMITH_API_KEY":
            return LANGSMITH["api_key"]
        case "LANGSMITH_PROJECT":
            return LANGSMITH["project"]

        case "LINEAR_TEAM_ID":
            return LINEAR["team_id"]
        case "LINEAR_API_KEY":
            return LINEAR["api_key"]
        case "LINEAR_DEFAULT_STATE_ID":
            return LINEAR["default_state"]
        case "LINEAR_FASTTRACK_LABEL_ID":
            return LINEAR["fasttrack_label_id"]
        case "LINEAR_FULLFLOW_LABEL_ID":
            return LINEAR["fullflow_label_id"]

        case "OPENCODE_REVIEW_MODELS":
            return ",".join(OPENCODE["review_models"])

        case "CODERABBIT_API_KEY":
            return CODERABBIT["api_key"]
        case "CODERABBIT_REGION":
            return CODERABBIT["region"]

    if key.startswith("OPENCODE_") and key.endswith("_MODEL"):
        agent = key[len("OPENCODE_") : -len("_MODEL")].lower()
        match agent:
            case "plan":
                return OPENCODE["plan_model"]
            case "build":
                return OPENCODE["build_model"]
            case "resolve":
                return OPENCODE["resolve_model"]
            case "validate":
                return OPENCODE["validate_model"]
            case "research":
                return OPENCODE["research_model"]
            case "test_plan":
                return OPENCODE.get("test_plan_model")
            case "tests":
                return OPENCODE.get("tests_model")
        return None

    if key.startswith("LINEAR_STATE_") and key.endswith("_ID"):
        state = key[len("LINEAR_STATE_") : -len("_ID")].lower()
        states = {name: value for name, value in dict(LINEAR["states"]).items() if isinstance(value, str)}
        return states.get(state)

    return None


@dataclass
class SessionEnvironment:
    """Resolve workflow environment keys through the configuration layers.

    Every key is looked up in the project environment first, then the
    user-shared environment, and finally the ``settings.py`` defaults. A key
    that no layer provides raises :class:`EnvironmentConfigError` so a workflow
    fails and rolls back instead of running with a silent empty value.

    Attributes:
        project_environment: The project-scope env, layered over the
            user-shared env for subprocess use.
        user_environment: The raw user-shared env, consulted before settings.
    """

    project_environment: dict[str, str]
    user_environment: dict[str, str]

    def lookup(self, key: str) -> str | None:
        """Return the first non-empty value for a key across the layers.

        A layer holding an empty or whitespace-only string counts as absent, so a
        variable exported as ``LANGSMITH_ENDPOINT=`` or ``"  "`` resolves to None
        rather than to an empty value. Non-empty values are returned stripped, so a
        stray leading/trailing space in a stored value (e.g. a model id) never
        reaches an agent invocation.

        Args:
            key: The environment variable name.

        Returns:
            str | None: The resolved non-empty value, or None when no layer
                provides one.
        """
        for layer in (self.project_environment, self.user_environment):
            if value := layer.get(key, "").strip():
                return value

        return settings_default(key)

    def get(self, key: str) -> str:
        """Resolve a single key through the project, user and settings layers.

        Args:
            key: The environment variable name.

        Returns:
            str: The resolved non-empty value.

        Raises:
            EnvironmentConfigError: When no layer defines the key.
        """
        if (value := self.lookup(key)) is not None:
            return value
        raise EnvironmentConfigError(f"Environment key {key!r} is not configured")

    @property
    def subprocess_env(self) -> dict[str, str]:
        """Return everything a demetra subprocess needs, as one mapping.

        The user-shared env is the base, the project env is layered over it (a
        non-blank project key always wins), and the derived LangSmith tracing
        vars from :attr:`system_env` sit on top so an agent subprocess never
        reads a half-configured tracing flag. A blank project value counts as
        absent, matching :meth:`lookup`, so it never masks a user-shared value.
        This is the single place where the layers are combined for
        :func:`run_command`.

        Returns:
            dict[str, str]: The merged environment.
        """
        project_environment = {key: value for key, value in self.project_environment.items() if value.strip()}
        return {**self.user_environment, **project_environment, **self.system_env}

    @property
    def opencode_plan_model(self) -> str:
        """Return the OpenCode model used by the plan agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_PLAN_MODEL")

    @property
    def opencode_build_model(self) -> str:
        """Return the OpenCode model used by the build and merge agents.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_BUILD_MODEL")

    @property
    def opencode_resolve_model(self) -> str:
        """Return the OpenCode model used by the resolve agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_RESOLVE_MODEL")

    @property
    def opencode_validate_model(self) -> str:
        """Return the OpenCode model used by the validate agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_VALIDATE_MODEL")

    @property
    def opencode_research_model(self) -> str:
        """Return the OpenCode model used by the research agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_RESEARCH_MODEL")

    @property
    def opencode_test_plan_model(self) -> str:
        """Return the OpenCode model used by the test-plan agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_TEST_PLAN_MODEL")

    @property
    def opencode_tests_model(self) -> str:
        """Return the OpenCode model used by the tests agent.

        Returns:
            str: The resolved model.
        """
        return self.get("OPENCODE_TESTS_MODEL")

    @property
    def review_models(self) -> list[str]:
        """Return the OpenCode models the review agents run in parallel.

        The models are configured as a comma-separated list, matching the
        ``OPENCODE_REVIEW_MODELS`` separator used by ``env_get_list``.

        Returns:
            list[str]: The resolved models, empty entries removed.
        """
        return [model.strip() for model in self.get("OPENCODE_REVIEW_MODELS").split(",") if model.strip()]

    @property
    def coderabbit_api_key(self) -> str | None:
        """Return the resolved CodeRabbit Agentic API key.

        Uses :meth:`lookup` rather than :meth:`get` so a project that has not
        configured CodeRabbit yields None instead of raising, letting the review
        workflow skip the reviewer instead of failing the round.

        Returns:
            str | None: The resolved API key, or None when unconfigured.
        """
        return self.lookup("CODERABBIT_API_KEY")

    @property
    def coderabbit_region(self) -> str:
        """Return the CodeRabbit region used for inline API-key authentication.

        Returns:
            str: The resolved region, ``us`` by default.
        """
        return self.get("CODERABBIT_REGION")

    @property
    def openrouter_decider_model(self) -> str:
        """Return the OpenRouter model that decides the session flow.

        Returns:
            str: The resolved decider model.
        """
        return self.get("OPENROUTER_DECIDER_MODEL")

    @property
    def openrouter_config(self) -> OpenRouterConfig:
        """Return the resolved OpenRouter configuration.

        Returns:
            OpenRouterConfig: The API key and model resolved through the env
                layers, with the base URL always taken from settings.

        Raises:
            EnvironmentConfigError: When the base URL is not configured.
        """
        base_url = settings_default("OPENROUTER_BASE_URL")
        if not base_url:
            raise EnvironmentConfigError("Environment key 'OPENROUTER_BASE_URL' is not configured")
        return {
            "api_key": self.get("OPENROUTER_API_KEY"),
            "model": self.get("OPENROUTER_MODEL"),
            "base_url": base_url,
        }

    def _langsmith_tracing(self) -> str:
        """Return the platform tracing flag as forwarded to a subprocess.

        Returns:
            str: ``"true"`` only when tracing is opted in and a platform API key
                is configured, otherwise ``"false"``.
        """
        tracing = settings_default("LANGSMITH_TRACING") == "true"
        return "true" if tracing and settings_default("LANGSMITH_API_KEY") else "false"

    @property
    def system_env(self) -> dict[str, str]:
        """Return the non-secret system env vars to forward to a subprocess.

        The LangSmith tracing vars are platform-wide: they come only from the
        ``settings.py`` defaults, never from the project or user layers, so every
        user and project traces into the configured LangSmith project. The
        platform API key is deliberately absent here and is exposed only through
        :attr:`tracing_env`. The remaining keys (Linear and database) are still
        resolved through the env layers.

        Returns:
            dict[str, str]: The system env vars.
        """
        from demetra.services.runtime.utils import env_get_str_from

        enabled = self._langsmith_tracing()
        return {
            "LANGSMITH_TRACING": enabled,
            "TRACE_TO_LANGSMITH": enabled,
            "LANGSMITH_ENDPOINT": settings_default("LANGSMITH_ENDPOINT") or "",
            "LANGSMITH_PROJECT": settings_default("LANGSMITH_PROJECT") or "",
            "LINEAR_API_KEY": env_get_str_from(getter=self.lookup, name="LINEAR_API_KEY", default=""),
            "DB_HOST": env_get_str_from(getter=self.lookup, name="DB_HOST", default=""),
            "DB_PORT": env_get_str_from(getter=self.lookup, name="DB_PORT", default=""),
            "DB_USER": env_get_str_from(getter=self.lookup, name="DB_USER", default=""),
            "DB_NAME": env_get_str_from(getter=self.lookup, name="DB_NAME", default=""),
        }

    @property
    def tracing_env(self) -> dict[str, str]:
        """Return the LangSmith credential for a subprocess that emits traces.

        The platform API key is shared by every user and project, so it is kept
        out of :attr:`system_env`: only the subprocess that produces traces gets
        it, through ``forward_tracing`` in :func:`run_command`. The key is
        omitted entirely while tracing is disabled.

        Returns:
            dict[str, str]: The platform API key, or an empty mapping.
        """
        if self._langsmith_tracing() != "true":
            return {}
        return {"LANGSMITH_API_KEY": settings_default("LANGSMITH_API_KEY") or ""}

    def linear_state(self, name: str) -> str:
        """Resolve a Linear state id from its state name.

        Args:
            name: The state name, e.g. ``"todo"`` or ``"in_review"``.

        Returns:
            str: The resolved Linear state id.
        """
        return self.get(f"LINEAR_STATE_{name.upper()}_ID")

    def linear_value(self, name: str) -> str:
        """Resolve a Linear config value from its config name.

        Args:
            name: The config name, e.g. ``"team_id"`` or ``"default_state"``.

        Returns:
            str: The resolved Linear config value.
        """
        if name == "default_state":
            return self.get("LINEAR_DEFAULT_STATE_ID")
        return self.get(f"LINEAR_{name.upper()}")


def resolve_environment(environment: SessionEnvironment | None = None) -> SessionEnvironment:
    """Return the given environment, or a settings-only resolver when absent.

    Agent entry points accept an optional environment so utilities can run
    without a workflow context. Resolving that None here lets every caller read
    the agent settings through the same properties instead of repeating the
    ``environment is not None`` fallback.

    Args:
        environment: The resolved environment, if any.

    Returns:
        SessionEnvironment: The environment itself, or an empty one whose
            lookups fall back to the settings defaults.
    """
    return environment if environment is not None else SessionEnvironment(project_environment={}, user_environment={})


@dataclass
class Context:
    project: Project
    auto_mode: bool
    task: Task
    branch_name: str
    worktree_path: Path
    session: Session | None
    plan_loop: bool = False
    is_research: bool = False
    chat: Chat | None = None
    run_id: str = field(default_factory=lambda: uuid4().hex)
    _environment: SessionEnvironment | None = None

    @property
    def is_chat(self) -> bool:
        """Return whether the context belongs to a chat-mode session.

        A chat-mode task is backed by a ``chats`` row instead of a Linear
        ticket; every Linear comment/status call site is replaced by a chat
        message or a session step transition.

        Returns:
            bool: True when the context carries a chat record.
        """
        return self.chat is not None or self.task.kind == "chat"

    @property
    def environment(self) -> SessionEnvironment:
        """Return the resolved workflow environment for the context's project.

        Returns:
            SessionEnvironment: The resolver over the project env, user-shared
                env and settings defaults, built lazily and cached.
        """
        if self._environment is None:
            self._environment = SessionEnvironment(
                project_environment=self.project.environment,
                user_environment=self.project.user_environment,
            )
        return self._environment

    @property
    def session_id(self) -> str | None:
        """Return the linked session id when a session is present.

        An empty stored id is treated as absent, so a session that was saved
        without a successful attribution never looks like a resumable session.

        Returns:
            str | None: The session id, or None when the context has no
                session or the stored id is empty.
        """
        if self.session is None:
            return None
        return self.session.session_id or None

    @property
    def build_plan(self) -> str | None:
        """Return the build plan when a session is present.

        Returns:
            str | None: The session build plan, or None when the context has
                no session.
        """
        return self.session.build_plan if self.session is not None else None

    @property
    def test_plan(self) -> str | None:
        """Return the test plan when a session is present.

        Returns:
            str | None: The session test plan, or None when the context has
                no session.
        """
        return self.session.test_plan if self.session is not None else None


@dataclass
class CreateTicket:
    text: str


@dataclass
class Ticket:
    ticket_id: str
    identifier: str
    title: str


@dataclass
class GitHubUser:
    id: str
    login: str
    email: str | None
    avatar_url: str | None = None


@dataclass
class TokenData:
    user_id: str
    exp: int


@dataclass
class UserResponse:
    id: str
    github_username: str | None = None
    email: str | None = None
    avatar_url: str | None = None
    role: str = "user"


@dataclass
class AuthResponse:
    token: str
    user: UserResponse


@dataclass
class SignupRequest:
    email: str
    password: str


@dataclass
class WaitlistedResponse:
    status: str = "waitlisted"
    message: str = "Your waitlist request has been recorded."
    entry_id: str | None = None


@dataclass
class WaitlistEntryUpdate:
    """Status transition with its related waitlist column changes.

    ``status`` is always applied. The other fields are applied when not None
    and keep their current column value when None. ``clear_approval``
    additionally resets every approval metadata column (``approved_by``,
    ``approved_at``, ``notified_at``, ``joined_at``) to NULL.
    """

    status: WaitlistStatus
    approved_by: str | None = None
    approved_at: datetime | None = None
    notified_at: datetime | None = None
    joined_at: datetime | None = None
    clear_approval: bool = False


@dataclass
class LoginRequest:
    email: str
    password: str


@dataclass
class UserKeysUpdateRequest:
    keys: dict
