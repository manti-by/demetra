import pytest

from demetra import settings
from demetra.library.constants import OS_ENV_ALLOWLIST, SEARCH_STOP_WORDS
from demetra.library.exceptions import SettingsError


class TestSettings:
    @pytest.mark.parametrize("value", ["0", "-5", "not-an-int"])
    def test_pending_comments_ttl_rejects_nonpositive_values(self, monkeypatch, value):
        monkeypatch.setenv("PENDING_COMMENTS_TTL", value)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.PENDING_COMMENTS_TTL == 24 * 60 * 60
        finally:
            monkeypatch.delenv("PENDING_COMMENTS_TTL", raising=False)
            importlib.reload(settings_module)

    def test_worktree_cleanup_defaults_false(self, monkeypatch):
        monkeypatch.delenv("WORKTREE_CLEANUP", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.FEATURES["is_worktree_cleanup_enabled"] is False
        finally:
            importlib.reload(settings_module)

    def test_worktree_cleanup_env_override(self, monkeypatch):
        monkeypatch.setenv("WORKTREE_CLEANUP", "true")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.FEATURES["is_worktree_cleanup_enabled"] is True
        finally:
            monkeypatch.delenv("WORKTREE_CLEANUP", raising=False)
            importlib.reload(settings_module)

    def test_coderabbit_flags_default_false(self, monkeypatch):
        monkeypatch.delenv("IS_CODERABBIT_ENABLED", raising=False)
        monkeypatch.delenv("CODERABBIT_REVIEW_EVERY_ROUND", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.FEATURES["is_coderabbit_enabled"] is False
            assert settings_module.FEATURES["is_coderabbit_every_round_enabled"] is False
        finally:
            importlib.reload(settings_module)

    def test_coderabbit_flags_env_override(self, monkeypatch):
        monkeypatch.setenv("IS_CODERABBIT_ENABLED", "true")
        monkeypatch.setenv("CODERABBIT_REVIEW_EVERY_ROUND", "true")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.FEATURES["is_coderabbit_enabled"] is True
            assert settings_module.FEATURES["is_coderabbit_every_round_enabled"] is True
        finally:
            monkeypatch.delenv("IS_CODERABBIT_ENABLED", raising=False)
            monkeypatch.delenv("CODERABBIT_REVIEW_EVERY_ROUND", raising=False)
            importlib.reload(settings_module)

    def test_os_env_allowlist_contains_expected_keys(self, monkeypatch):
        monkeypatch.delenv("OS_ENV_PROJECT_OPTINS", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert "PATH" in OS_ENV_ALLOWLIST
            assert "HOME" in OS_ENV_ALLOWLIST
            assert "VIRTUAL_ENV" in OS_ENV_ALLOWLIST
            assert "PWD" in OS_ENV_ALLOWLIST
            assert "GITHUB_TOKEN" not in OS_ENV_ALLOWLIST
        finally:
            importlib.reload(settings_module)

    def test_os_env_allowlist_includes_ssh_and_proxy_keys(self, monkeypatch):
        monkeypatch.delenv("OS_ENV_PROJECT_OPTINS", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            for key in (
                "SSH_AUTH_SOCK",
                "SSH_AGENT_PID",
                "GIT_SSH_COMMAND",
                "DOCKER_HOST",
                "http_proxy",
                "https_proxy",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "NO_PROXY",
                "no_proxy",
                "all_proxy",
                "ALL_PROXY",
            ):
                assert key in OS_ENV_ALLOWLIST
        finally:
            importlib.reload(settings_module)

    def test_os_env_project_optins_parses_registry(self, monkeypatch):
        monkeypatch.setenv("OS_ENV_PROJECT_OPTINS", "project-a=GITHUB_TOKEN,GITHUB_ACTIONS;project-b=AWS_PROFILE")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.OS_ENV_PROJECT_OPTINS == {
                "project-a": ["GITHUB_TOKEN", "GITHUB_ACTIONS"],
                "project-b": ["AWS_PROFILE"],
            }
        finally:
            monkeypatch.delenv("OS_ENV_PROJECT_OPTINS", raising=False)
            importlib.reload(settings_module)

    def test_demetra_secret_key_falls_back_to_secret_key(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", "fallback-secret")
        monkeypatch.delenv("DEMETRA_SECRET_KEY", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.SECRET_KEY == "fallback-secret"
        finally:
            monkeypatch.delenv("SECRET_KEY", raising=False)
            importlib.reload(settings_module)

    def test_secret_key_env_override(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", "dedicated-secret")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.SECRET_KEY == "dedicated-secret"
        finally:
            monkeypatch.delenv("SECRET_KEY", raising=False)
            importlib.reload(settings_module)

    def test_wiki_budget_reads_build_plan_cap(self, monkeypatch):
        monkeypatch.setenv("WIKI_BUILD_PLAN_CAP", "500")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.WIKI["build_plan_cap"] == 500
            assert "llm_budget_files" not in settings_module.WIKI
            assert "llm_budget_lines" not in settings_module.WIKI
        finally:
            monkeypatch.delenv("WIKI_BUILD_PLAN_CAP", raising=False)
            importlib.reload(settings_module)

    def test_openrouter_base_url_allows_loopback_http(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_BASE_URL", "http://localhost:8000/v1")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.OPENROUTER["base_url"] == "http://localhost:8000/v1"
        finally:
            monkeypatch.delenv("OPENROUTER_BASE_URL", raising=False)
            importlib.reload(settings_module)

    @pytest.mark.parametrize(
        "base_url",
        [
            "",
            "   ",
            "not a url",
            "openrouter.ai/api/v1",
            "https://",
            "http://evil.example/v1",
            "https://user:pass@evil.example/v1",
        ],
    )
    def test_openrouter_base_url_rejects_invalid(self, monkeypatch, base_url):
        monkeypatch.setenv("OPENROUTER_BASE_URL", base_url)

        import importlib

        import demetra.settings as settings_module

        with pytest.raises(SettingsError):
            importlib.reload(settings_module)
        monkeypatch.delenv("OPENROUTER_BASE_URL", raising=False)
        importlib.reload(settings_module)


class TestLangSmithSettings:
    def test_tracing_requires_an_api_key(self, monkeypatch):
        monkeypatch.setenv("LANGSMITH_TRACING", "true")
        monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.LANGSMITH["api_key"] is None
            assert settings_module.LANGSMITH["tracing"] is False
        finally:
            monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
            importlib.reload(settings_module)

    def test_tracing_on_when_key_and_flag_configured(self, monkeypatch):
        monkeypatch.setenv("LANGSMITH_TRACING", "true")
        monkeypatch.setenv("LANGSMITH_API_KEY", "test-key")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.LANGSMITH["api_key"] == "test-key"
            assert settings_module.LANGSMITH["tracing"] is True
        finally:
            monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
            monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
            importlib.reload(settings_module)

    def test_whitespace_only_key_counts_as_missing(self, monkeypatch):
        monkeypatch.setenv("LANGSMITH_TRACING", "true")
        monkeypatch.setenv("LANGSMITH_API_KEY", "   ")

        import importlib

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert settings_module.LANGSMITH["api_key"] is None
            assert settings_module.LANGSMITH["tracing"] is False
        finally:
            monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
            monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
            importlib.reload(settings_module)

    def test_in_process_tracing_flags_forced_off_without_a_key(self, monkeypatch):
        monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)

        import importlib
        import os

        import demetra.settings as settings_module

        importlib.reload(settings_module)

        try:
            assert os.environ["LANGSMITH_TRACING"] == "false"
            assert os.environ["LANGSMITH_TRACING_V2"] == "false"
            assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
        finally:
            importlib.reload(settings_module)


class TestSearchStopWords:
    def test_stop_words_not_in_search_settings(self):
        assert "stop_words" not in settings.SEARCH

    def test_search_stop_words_cover_common_english_stop_words(self):
        assert {"a", "an", "and", "in", "is", "of", "the", "to", "was", "with"} <= SEARCH_STOP_WORDS
