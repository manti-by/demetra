import os
import tempfile
from pathlib import Path

from demetra.library.exceptions import SettingsError
from demetra.library.types import (
    CodeRabbitConfig,
    DBConfig,
    DeployConfig,
    GitConfig,
    GitHubConfig,
    JWTConfig,
    LangSmithConfig,
    LinearConfig,
    OpenCodeConfig,
    OpenRouterSettings,
    PathConfig,
)
from demetra.services.runtime.utils import (
    env_get_bool,
    env_get_float,
    env_get_int,
    env_get_list,
    env_get_path,
    env_get_str,
    get_cookie_samesite,
    parse_os_env_project_optins,
    validate_llm_base_url,
)


DEBUG = env_get_bool("DEBUG", False)

HOME_PATH = Path.home()

BASE_PATH = Path(__file__).resolve().parent.parent

PARENT_HOME: Path | None = env_get_path("PARENT_HOME", None)

PROJECTS_PATH = env_get_path("PROJECTS_PATH", HOME_PATH / "www")
WORKTREE_PATH = HOME_PATH / ".demetra" / "projects"
PLAN_FILE_PATH = env_get_path("PLAN_FILE_PATH", Path(tempfile.gettempdir()) / "demetra")

DATABASE: DBConfig = {
    "host": env_get_str("DB_HOST", "localhost"),
    "port": env_get_int("DB_PORT", 5432),
    "user": env_get_str("DB_USER", "demetra"),
    "name": env_get_str("DB_NAME", "demetra"),
    "password": env_get_str("DB_PASSWORD", None),
}

MAX_ATTEMPTS: dict = {
    "run": env_get_int("MAX_RUN_ATTEMPTS", 3),
    "plan": env_get_int("MAX_PLAN_ATTEMPTS", 10),
    "build": env_get_int("MAX_BUILD_ATTEMPTS", 10),
    "review": env_get_int("MAX_REVIEW_ATTEMPTS", 5),
    "merge": env_get_int("MAX_MERGE_ATTEMPTS", 5),
    "rebase": env_get_int("MAX_REBASE_ATTEMPTS", 5),
    "listener": env_get_int("MAX_LISTENER_ATTEMPTS", 5),
    "research": env_get_int("MAX_RESEARCH_ATTEMPTS", 5),
    "ci": env_get_int("MAX_CI_ATTEMPTS", 5),
    "test_plan": env_get_int("MAX_TEST_PLAN_ATTEMPTS", 3),
    "build_fix": env_get_int("MAX_BUILD_FIX_ATTEMPTS", 3),
}

SUBPROCESS_TIMEOUT = env_get_int("SUBPROCESS_TIMEOUT", 4 * 60 * 60)
_WORKER_STOP_GRACE_DEFAULT = 60
WORKER_STOP_GRACE_PERIOD = env_get_int("WORKER_STOP_GRACE_SECONDS", _WORKER_STOP_GRACE_DEFAULT)
if WORKER_STOP_GRACE_PERIOD <= 0:
    WORKER_STOP_GRACE_PERIOD = _WORKER_STOP_GRACE_DEFAULT
SUBPROCESS_READ_LIMIT = env_get_int("SUBPROCESS_READ_LIMIT", 16 * 1024 * 1024)
SUBPROCESS_LINE_LIMIT = env_get_int("SUBPROCESS_LINE_LIMIT", 16 * 1024 * 1024)
CONTEXT_COMPACTION_THRESHOLD = env_get_int("CONTEXT_COMPACTION_THRESHOLD", 100_000)

MAX_AGENT_NETWORK_ATTEMPTS = env_get_int("MAX_AGENT_NETWORK_ATTEMPTS", 5)
MAX_AGENT_FAILURE_ATTEMPTS = env_get_int("MAX_AGENT_FAILURE_ATTEMPTS", 5)
AGENT_NETWORK_BACKOFF_BASE = env_get_float("AGENT_NETWORK_BACKOFF_BASE", 1.0)

FEATURES: dict = {
    "is_ruff_enabled": env_get_bool("IS_RUFF_ENABLED", False),
    "is_pytest_enabled": env_get_bool("IS_PYTEST_ENABLED", False),
    "is_type_check_enabled": env_get_bool(name="IS_TYPE_CHECK_ENABLED", default=False),
    "is_worktree_cleanup_enabled": env_get_bool("WORKTREE_CLEANUP", False),
    "is_coderabbit_enabled": env_get_bool("IS_CODERABBIT_ENABLED", False),
    "is_coderabbit_every_round_enabled": env_get_bool("CODERABBIT_REVIEW_EVERY_ROUND", False),
}

SEARCH: dict = {
    "default_limit": 5,
    "max_results": 20,
    "max_query_length": 500,
    "max_snippets": 3,
    "snippet_length": 200,
    "min_term_length": 2,
    "term_pattern": r"[a-z0-9][a-z0-9_.\-]*",
    "bm25_k1": 1.2,
    "docstring_name_boost": 10.0,
    "docstring_name_length_norm": 0.0,
    "docstring_path_boost": 5.0,
    "docstring_path_length_norm": 0.0,
    "docstring_text_boost": 1.0,
    "docstring_text_length_norm": 0.75,
}

WIKI: dict = {
    "diff_hunk_cap": env_get_int("WIKI_DIFF_HUNK_CAP", 200),
    "build_plan_cap": env_get_int("WIKI_BUILD_PLAN_CAP", 800),
    "revalidation_enabled": env_get_bool("WIKI_REVALIDATION_ENABLED", False),
}

WATCHER_POLL_INTERVAL = env_get_int("WATCHER_POLL_INTERVAL", 60)
LISTENER_POLL_INTERVAL = env_get_int("LISTENER_POLL_INTERVAL", 60)
_PENDING_COMMENTS_TTL_DEFAULT = 24 * 60 * 60
PENDING_COMMENTS_TTL = env_get_int("PENDING_COMMENTS_TTL", _PENDING_COMMENTS_TTL_DEFAULT)
if PENDING_COMMENTS_TTL <= 0:
    PENDING_COMMENTS_TTL = _PENDING_COMMENTS_TTL_DEFAULT

ALLOWLIST_TRUTHY_VALUES = ("true", "1", "yes", "on")
ALLOWLIST_FALSY_VALUES = ("false", "0", "no", "off")

IS_ALLOWLIST_ENABLED = env_get_bool("IS_ALLOWLIST_ENABLED", True)
ALLOWLIST_SEED_FILE = env_get_str("ALLOWLIST_SEED_FILE", None)

OS_ENV_PROJECT_OPTINS = parse_os_env_project_optins(env_get_str("OS_ENV_PROJECT_OPTINS", None))

LOG_PATH = env_get_path("LOG_PATH", Path("/var/log/demetra/demetra.log"))

LOG_DIR = LOG_PATH.parent

LOGGING: dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "ansi_strip": {
            "()": "demetra.services.runtime.utils.AnsiStrippingFilter",
        },
    },
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)-6s: %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        }
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "standard",
            "filters": ["ansi_strip"],
        },
        "file": {
            "level": "INFO",
            "class": "logging.FileHandler",
            "filename": LOG_PATH,
            "formatter": "standard",
            "filters": ["ansi_strip"],
        },
    },
    "loggers": {
        "": {"handlers": ["console", "file"], "level": env_get_str("LOG_LEVEL", "DEBUG"), "propagate": True},
    },
}

REDIS_URL = env_get_str("REDIS_URL", "redis://localhost:6379/1")

STATUS_BUS_CHANNEL = env_get_str("STATUS_BUS_CHANNEL", "demetra:session-status")

STATUS_BUS_DEPLOY_CHANNEL = env_get_str("STATUS_BUS_DEPLOY_CHANNEL", "demetra:deploy-status")

DEPLOY_STATUS_KEY = env_get_str("DEPLOY_STATUS_KEY", "demetra:deploy-status:current")

STATUS_BUS_RECONNECT_MAX_DELAY = env_get_int("STATUS_BUS_RECONNECT_MAX_DELAY", 30)

LINEAR: LinearConfig = {
    "api_url": "https://api.linear.app/graphql",
    "api_key": env_get_str("LINEAR_API_KEY", None),
    "client_id": env_get_str("LINEAR_CLIENT_ID", None),
    "client_secret": env_get_str("LINEAR_CLIENT_SECRET", None),
    "oauth_scope": env_get_str("LINEAR_OAUTH_SCOPE", "read,write,comments:create"),
    "team_id": env_get_str("LINEAR_TEAM_ID", None),
    "oauth_token_url": "https://api.linear.app/oauth/token",
    "service_name": "linear",
    "feature_label_id": env_get_str("LINEAR_FEATURE_LABEL_ID", "242cd332-e78c-42db-acc2-34441db373ab"),
    "backend_label_id": env_get_str("LINEAR_BACKEND_LABEL_ID", ""),
    "frontend_label_id": env_get_str("LINEAR_FRONTEND_LABEL_ID", ""),
    "fasttrack_label_id": env_get_str("LINEAR_FASTTRACK_LABEL_ID", ""),
    "fullflow_label_id": env_get_str("LINEAR_FULLFLOW_LABEL_ID", ""),
    "states": {
        "prd": env_get_str("LINEAR_STATE_PRD_ID", "c2c0b1b6-3fe0-4e60-aa04-1a1ed834f0ed"),
        "todo": env_get_str("LINEAR_STATE_TODO_ID", "9f3c586f-640a-4f78-8170-90217270a0c5"),
        "in_progress": env_get_str("LINEAR_STATE_IN_PROGRESS_ID", "ded08079-9ddf-43cb-8aa8-722ba107b691"),
        "in_review": env_get_str("LINEAR_STATE_IN_REVIEW_ID", "34829892-5ab6-40a4-af4e-7a73636a78a4"),
        "awaiting_input": env_get_str("LINEAR_STATE_AWAITING_INPUT_ID", "e733f22b-fe21-401a-bf68-d2d374507f06"),
        "done": env_get_str("LINEAR_STATE_DONE_ID", "9f3c586f-640a-4f78-8170-90217270a0c6"),
    },
    "default_state": env_get_str("LINEAR_DEFAULT_STATE_ID", "c2c0b1b6-3fe0-4e60-aa04-1a1ed834f0ed"),
    "filter_labels": env_get_list("LINEAR_FILTER_LABELS", []),
    "research_labels": env_get_list("LINEAR_RESEARCH_LABELS", ["Research"]),
}

OPENCODE: OpenCodeConfig = {
    "path": env_get_path("OPENCODE_PATH", HOME_PATH / ".opencode/bin/opencode"),
    "plan_model": env_get_str("OPENCODE_PLAN_MODEL", "opencode-go/minimax-m3"),
    "resolve_model": env_get_str("OPENCODE_RESOLVE_MODEL", "opencode-go/qwen3.7-max"),
    "build_model": env_get_str("OPENCODE_BUILD_MODEL", "opencode-go/deepseek-v4-flash"),
    "validate_model": env_get_str("OPENCODE_VALIDATE_MODEL", "opencode-go/deepseek-v4-flash"),
    "research_model": env_get_str("OPENCODE_RESEARCH_MODEL", "opencode-go/minimax-m3"),
    "test_plan_model": env_get_str("OPENCODE_TEST_PLAN_MODEL", "opencode-go/minimax-m3"),
    "tests_model": env_get_str("OPENCODE_TESTS_MODEL", "opencode-go/deepseek-v4-flash"),
    "review_models": env_get_list(
        "OPENCODE_REVIEW_MODELS", ["opencode-go/qwen3.7-plus", "opencode-go/glm-5.2", "opencode-go/kimi-k2.7-code"]
    ),
}

CURSOR: PathConfig = {
    "path": env_get_path("CURSOR_PATH", HOME_PATH / ".local/bin/cursor-agent"),
}

CODERABBIT: CodeRabbitConfig = {
    "path": env_get_path("CODERABBIT_PATH", Path("/usr/local/bin/coderabbit")),
    "api_key": env_get_str("CODERABBIT_API_KEY", None),
    "region": env_get_str("CODERABBIT_REGION", "us"),
}

UV: PathConfig = {
    "path": env_get_path("UV_PATH", HOME_PATH / ".local/bin/uv"),
}

GIT: GitConfig = {
    "path": env_get_path("GIT_PATH", Path("/usr/bin/git")),
    "worktree_path": env_get_path("GIT_WORKTREE_PATH", HOME_PATH / ".demetra/worktrees/"),
}

GITHUB: GitHubConfig = {
    "path": env_get_path("GH_PATH", Path("/usr/bin/gh")),
    "oauth": {
        "client_id": env_get_str("GITHUB_CLIENT_ID", None),
        "client_secret": env_get_str("GITHUB_CLIENT_SECRET", None),
        "redirect_uri": env_get_str("GITHUB_REDIRECT_URI", "https://demetra.manti.by/github/callback"),
        "oauth_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "user_url": "https://api.github.com/user",
    },
    "webhook": {
        "secret": env_get_str("GITHUB_WEBHOOK_SECRET", None),
    },
    "token": env_get_str("GITHUB_TOKEN", None),
}

DEPLOY: DeployConfig = {
    "poll_interval": env_get_int("DEPLOYER_POLL_INTERVAL", 60),
    "min_interval": env_get_int("DEPLOY_MIN_INTERVAL", 300),
    "step_timeout": env_get_int("DEPLOY_STEP_TIMEOUT", 15000),
    "host_checkout": env_get_path("DEPLOY_HOST_CHECKOUT", Path("/home/manti/www/demetra")),
    "repository": env_get_str("DEPLOY_REPOSITORY", None),
    "state_path": env_get_path("DEPLOY_STATE_PATH", None),
    "docker_path": env_get_path("DOCKER_PATH", Path("/usr/bin/docker")),
    "git_path": GIT["path"],
    "github_path": GITHUB["path"],
    "nginx_reload_command": env_get_str("DEPLOY_NGINX_RELOAD_COMMAND", "nsenter -t 1 -m -p -- service nginx reload"),
}

JWT: JWTConfig = {
    "secret_key": env_get_str("JWT_SECRET_KEY", None),
    "algorithm": "HS256",
    "expiration_days": 14,
}

OPENROUTER: OpenRouterSettings = {
    "api_key": env_get_str("OPENROUTER_API_KEY", None),
    "model": env_get_str("OPENROUTER_MODEL", "openai/gpt-oss-120b"),
    "decider_model": env_get_str("OPENROUTER_DECIDER_MODEL", "openai/gpt-oss-20b"),
    "base_url": validate_llm_base_url(env_get_str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")),
}

_LANGSMITH_API_KEY = (env_get_str(name="LANGSMITH_API_KEY", default="") or "").strip()
_LANGSMITH_TRACING = bool(_LANGSMITH_API_KEY) and env_get_bool("LANGSMITH_TRACING", False)

LANGSMITH: LangSmithConfig = {
    "tracing": _LANGSMITH_TRACING,
    "endpoint": env_get_str("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com"),
    "api_key": _LANGSMITH_API_KEY or None,
    "project": env_get_str("LANGSMITH_PROJECT", "Demetra"),
}

if not _LANGSMITH_TRACING:
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGSMITH_TRACING_V2"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

SECRET_KEY = env_get_str("SECRET_KEY", None)

ENCRYPTION_SALT = env_get_str("ENCRYPTION_SALT", None)

DEFAULT_USER_ID = env_get_str("DEFAULT_USER_ID", None)

COOKIE_SECURE = env_get_bool("COOKIE_SECURE", True)

OAUTH_STATE_COOKIE = "oauth_state"

AUTH_COOKIE_NAME = "auth_token"

AUTH_RATE_LIMIT_MAX = env_get_int("AUTH_RATE_LIMIT_MAX", 10)

AUTH_RATE_LIMIT_WINDOW = env_get_int("AUTH_RATE_LIMIT_WINDOW", 3600)

CORS_ALLOWED_ORIGINS = env_get_list("CORS_ALLOWED_ORIGINS", ["http://localhost:5173", "http://localhost:8000"])

if "*" in CORS_ALLOWED_ORIGINS:
    raise SettingsError("CORS_ALLOWED_ORIGINS must contain explicit origins when credentials are enabled")

COOKIE_SAMESITE = get_cookie_samesite(is_cockie_secure=COOKIE_SECURE)
