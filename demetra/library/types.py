from pathlib import Path
from typing import Literal, TypedDict


CockieSamesite = Literal["lax", "strict", "none"]

WaitlistEntryType = Literal["email", "github_username"]

WaitlistStatus = Literal["pending", "approved", "rejected", "joined"]


class DBConfig(TypedDict):
    host: str
    port: int
    user: str
    name: str
    password: str | None


class FeedbackLoops(TypedDict):
    review: int
    test: int


class LinearStates(TypedDict):
    prd: str
    todo: str
    in_progress: str
    in_review: str
    awaiting_input: str
    done: str


class LinearConfig(TypedDict):
    api_url: str
    api_key: str | None
    client_id: str | None
    client_secret: str | None
    oauth_scope: str
    team_id: str | None
    oauth_token_url: str
    service_name: str
    feature_label_id: str
    backend_label_id: str
    frontend_label_id: str
    fasttrack_label_id: str
    fullflow_label_id: str
    states: LinearStates
    default_state: str
    filter_labels: list[str]
    research_labels: list[str]


class PathConfig(TypedDict):
    path: Path


class CodeRabbitConfig(PathConfig):
    api_key: str | None
    region: str


class CodeRabbitFinding(TypedDict):
    severity: str
    file_name: str
    start_line: int | None
    end_line: int | None
    title: str
    instructions: str


class OpenCodeConfig(PathConfig):
    plan_model: str
    resolve_model: str
    build_model: str
    review_models: list[str]
    validate_model: str
    research_model: str
    test_plan_model: str
    tests_model: str


class GitConfig(PathConfig):
    worktree_path: Path


class DeployConfig(TypedDict):
    poll_interval: int
    min_interval: int
    step_timeout: int
    host_checkout: Path
    repository: str | None
    state_path: Path | None
    docker_path: Path
    git_path: Path
    github_path: Path
    nginx_reload_command: str


class GitHubOAuthConfig(TypedDict):
    client_id: str | None
    client_secret: str | None
    redirect_uri: str
    oauth_url: str
    token_url: str
    user_url: str


class GitHubWebhookConfig(TypedDict):
    secret: str | None


class GitHubConfig(PathConfig):
    oauth: GitHubOAuthConfig
    webhook: GitHubWebhookConfig
    token: str | None


class JWTConfig(TypedDict):
    secret_key: str | None
    algorithm: str
    expiration_days: int


class OpenRouterConfig(TypedDict):
    api_key: str | None
    model: str
    base_url: str


class OpenRouterSettings(OpenRouterConfig):
    decider_model: str


class LangSmithConfig(TypedDict):
    tracing: bool
    endpoint: str
    api_key: str | None
    project: str
