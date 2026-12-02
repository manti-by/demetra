import asyncio
from pathlib import Path

import pytest

from demetra.library.exceptions import SettingsError, StreamLineLimitError
from demetra.services.runtime.utils import (
    env_get_bool,
    env_get_bool_from,
    env_get_float,
    env_get_int,
    env_get_list,
    env_get_path,
    env_get_str,
    env_get_str_from,
    is_loopback_host,
    live_stream,
    log_stream,
    validate_llm_base_url,
)
from demetra.services.utils import RateLimiter


def _reader_with(*chunks: bytes) -> asyncio.StreamReader:
    """Return a StreamReader yielding the given chunks then EOF."""
    reader = asyncio.StreamReader()
    for chunk in chunks:
        reader.feed_data(chunk)
    reader.feed_eof()
    return reader


class TestUtilsService:
    @pytest.mark.asyncio
    async def test_live_stream_reads_lines(self):
        result = []

        await live_stream(_reader_with(b"line 1\nline 2\n"), result=result)

        assert len(result) == 2
        assert "line 1" in result[0]
        assert "line 2" in result[1]

    @pytest.mark.asyncio
    async def test_live_stream_handles_empty_stream(self):
        result = []

        await live_stream(_reader_with(), result=result)

        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_live_stream_yields_a_final_line_without_a_newline(self):
        result = []

        await live_stream(_reader_with(b"line\nno newline"), result=result)

        assert len(result) == 2
        assert "line" in result[0]
        assert "no newline" in result[1]

    @pytest.mark.asyncio
    async def test_live_stream_reads_a_line_larger_than_the_chunk_size(self):
        """A single oversized line must be read in full instead of raising."""
        oversized = b"x" * (200 * 1024) + b"\n"
        result = []

        await live_stream(_reader_with(oversized[:10_000], oversized[10_000:]), result=result)

        assert len(result) == 1
        assert result[0].strip() == "x" * (200 * 1024)

    @pytest.mark.asyncio
    async def test_live_stream_joins_a_line_split_across_chunks(self):
        result = []

        await live_stream(_reader_with(b"first ha", b"lf\nsecond\n"), result=result)

        assert [line.strip() for line in result] == ["first half", "second"]

    @pytest.mark.asyncio
    async def test_log_stream_forwards_decoded_lines(self):
        received = []

        await log_stream(_reader_with(b"one\ntwo\n"), logger_callable=received.append)

        assert [line.strip() for line in received] == ["one", "two"]

    @pytest.mark.asyncio
    async def test_live_stream_abandons_a_line_past_the_budget(self):
        """A child that never emits a newline must not be buffered without bound."""
        result = []

        with pytest.raises(StreamLineLimitError):
            await live_stream(_reader_with(b"x" * 2_000), result=result, line_limit=1_000)

    @pytest.mark.asyncio
    async def test_log_stream_abandons_a_line_past_the_budget(self):
        received = []

        with pytest.raises(StreamLineLimitError):
            await log_stream(_reader_with(b"x" * 2_000), logger_callable=received.append, line_limit=1_000)

    @pytest.mark.asyncio
    async def test_the_budget_is_released_by_a_newline(self):
        result = []

        await live_stream(_reader_with(b"x" * 900 + b"\n" + b"x" * 900 + b"\n"), result=result, line_limit=1_000)

        assert len(result) == 2


class TestEnvHelpers:
    def test_env_get_bool_returns_true(self, monkeypatch):
        monkeypatch.setenv("TEST_BOOL", "true")
        assert env_get_bool("TEST_BOOL", False) is True

    def test_env_get_bool_returns_true_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("TEST_BOOL", "TRUE")
        assert env_get_bool("TEST_BOOL", False) is True

    def test_env_get_bool_returns_false(self, monkeypatch):
        monkeypatch.setenv("TEST_BOOL", "false")
        assert env_get_bool("TEST_BOOL", True) is False

    def test_env_get_bool_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_BOOL", raising=False)
        assert env_get_bool("TEST_BOOL", True) is True

    def test_env_get_bool_returns_default_when_invalid(self, monkeypatch):
        monkeypatch.setenv("TEST_BOOL", "yep")
        assert env_get_bool("TEST_BOOL", True) is True

    def test_env_get_bool_accepts_one_zero_yes_no_on_off(self, monkeypatch):
        for raw, expected in [("1", True), ("0", False), ("yes", True), ("no", False), ("on", True), ("off", False)]:
            monkeypatch.setenv("TEST_BOOL", raw)
            assert env_get_bool("TEST_BOOL", not expected) is expected

    def test_env_get_bool_warns_and_returns_default_for_invalid(self, monkeypatch, caplog):
        monkeypatch.setenv("TEST_BOOL", "definitely-not-a-bool")
        assert env_get_bool("TEST_BOOL", True) is True
        assert "ignoring invalid value" in caplog.text

    def test_env_get_list_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_LIST", raising=False)
        assert env_get_list("TEST_LIST", ["a", "b"]) == ["a", "b"]

    def test_env_get_list_parses_populated_values(self, monkeypatch):
        monkeypatch.setenv("TEST_LIST", " a ,b ,c ")
        assert env_get_list("TEST_LIST", ["x"]) == ["a", "b", "c"]

    def test_env_get_list_returns_empty_for_explicitly_empty(self, monkeypatch):
        monkeypatch.setenv("TEST_LIST", "")
        assert env_get_list("TEST_LIST", ["x"]) == []

    def test_env_get_str_returns_value(self, monkeypatch):
        monkeypatch.setenv("TEST_STR", "hello")
        assert env_get_str("TEST_STR", "fallback") == "hello"

    def test_env_get_str_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_STR", raising=False)
        assert env_get_str("TEST_STR", "fallback") == "fallback"

    def test_env_get_str_returns_none_when_unset_without_default(self, monkeypatch):
        monkeypatch.delenv("TEST_STR", raising=False)
        assert env_get_str("TEST_STR", None) is None

    def test_env_get_bool_returns_default_for_an_empty_value(self, monkeypatch):
        monkeypatch.setenv("TEST_BOOL", "")
        assert env_get_bool("TEST_BOOL", True) is True

    def test_env_get_str_from_reads_through_a_resolver(self):
        env = {"TEST_STR": "hello"}
        assert env_get_str_from(getter=env.get, name="TEST_STR", default="fallback") == "hello"

    def test_env_get_str_from_returns_the_default_for_a_missing_key(self):
        assert env_get_str_from(getter={}.get, name="TEST_STR", default="fallback") == "fallback"

    def test_env_get_str_from_keeps_an_empty_value(self):
        assert env_get_str_from(getter={"TEST_STR": ""}.get, name="TEST_STR", default="fallback") == ""

    def test_env_get_bool_from_reads_through_a_resolver(self):
        env = {"TEST_BOOL": "YES"}
        assert env_get_bool_from(getter=env.get, name="TEST_BOOL", default=False) is True

    def test_env_get_bool_from_returns_the_default_for_a_missing_key(self):
        assert env_get_bool_from(getter={}.get, name="TEST_BOOL", default=True) is True

    def test_env_get_bool_from_ignores_surrounding_whitespace(self):
        assert env_get_bool_from(getter={"TEST_BOOL": " true "}.get, name="TEST_BOOL", default=False) is True

    def test_env_get_bool_from_returns_the_default_for_an_empty_value(self):
        assert env_get_bool_from(getter={"TEST_BOOL": ""}.get, name="TEST_BOOL", default=True) is True

    def test_env_get_bool_from_warns_and_returns_the_default_for_invalid(self, caplog):
        assert env_get_bool_from(getter={"TEST_BOOL": "definitely-not-a-bool"}.get, name="TEST_BOOL", default=True)
        assert "ignoring invalid value" in caplog.text

    def test_env_get_path_returns_value(self, monkeypatch):
        monkeypatch.setenv("TEST_PATH", "/tmp/foo")
        assert env_get_path("TEST_PATH", None) == Path("/tmp/foo").resolve()

    def test_env_get_path_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_PATH", raising=False)
        assert env_get_path("TEST_PATH", Path("/var/fallback")) == Path("/var/fallback")

    def test_env_get_path_returns_none_when_unset_without_default(self, monkeypatch):
        monkeypatch.delenv("TEST_PATH", raising=False)
        assert env_get_path("TEST_PATH", None) is None

    def test_env_get_int_returns_value(self, monkeypatch):
        monkeypatch.setenv("TEST_INT", "42")
        assert env_get_int("TEST_INT", 7) == 42

    def test_env_get_int_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_INT", raising=False)
        assert env_get_int("TEST_INT", 7) == 7

    def test_env_get_int_returns_default_when_invalid(self, monkeypatch):
        monkeypatch.setenv("TEST_INT", "abc")
        assert env_get_int("TEST_INT", 7) == 7

    def test_env_get_int_returns_default_when_negative(self, monkeypatch):
        monkeypatch.setenv("TEST_INT", "-1")
        assert env_get_int("TEST_INT", 7) == 7

    def test_env_get_int_rejects_negative_default(self, monkeypatch):
        monkeypatch.delenv("TEST_INT", raising=False)
        with pytest.raises(ValueError, match="default must be nonnegative"):
            env_get_int("TEST_INT", -1)

    def test_env_get_float_returns_value(self, monkeypatch):
        monkeypatch.setenv("TEST_FLOAT", "0.5")
        assert env_get_float("TEST_FLOAT", 1.0) == 0.5

    def test_env_get_float_returns_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("TEST_FLOAT", raising=False)
        assert env_get_float("TEST_FLOAT", 1.0) == 1.0

    def test_env_get_float_returns_default_when_invalid(self, monkeypatch):
        monkeypatch.setenv("TEST_FLOAT", "abc")
        assert env_get_float("TEST_FLOAT", 1.0) == 1.0

    def test_env_get_float_returns_default_when_negative(self, monkeypatch):
        monkeypatch.setenv("TEST_FLOAT", "-0.5")
        assert env_get_float("TEST_FLOAT", 1.0) == 1.0

    @pytest.mark.parametrize("raw", ["inf", "Infinity", "-inf", "nan"])
    def test_env_get_float_returns_default_when_not_finite(self, monkeypatch, raw):
        monkeypatch.setenv("TEST_FLOAT", raw)
        assert env_get_float("TEST_FLOAT", 1.0) == 1.0

    def test_env_get_float_rejects_negative_default(self, monkeypatch):
        monkeypatch.delenv("TEST_FLOAT", raising=False)
        with pytest.raises(ValueError, match="default must be nonnegative"):
            env_get_float("TEST_FLOAT", -1.0)


class TestValidateLlmBaseUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1"),
            ("https://custom.example/v1", "https://custom.example/v1"),
            ("http://localhost:8000/v1", "http://localhost:8000/v1"),
            ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1"),
            ("http://[::1]:8000/v1", "http://[::1]:8000/v1"),
        ],
    )
    def test_validate_llm_base_url_accepts_valid(self, url, expected):
        assert validate_llm_base_url(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            None,
            "",
            "   ",
            "not a url",
            "openrouter.ai/api/v1",
            "https://",
            "ftp://host/v1",
            "http://evil.example/v1",
            "https://user:pass@evil.example/v1",
        ],
    )
    def test_validate_llm_base_url_rejects_invalid(self, url):
        with pytest.raises(SettingsError):
            validate_llm_base_url(url)


class TestIsLoopbackHost:
    def test_loopback_host(self):
        assert is_loopback_host("localhost")
        assert is_loopback_host("127.0.0.1")
        assert is_loopback_host("127.5.5.5")
        assert is_loopback_host("::1")
        assert not is_loopback_host("evil.example")


class TestRateLimiter:
    def test_allows_up_to_max_events(self):
        limiter = RateLimiter(max_events=3, window_seconds=60)
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is False

    def test_keys_are_independent(self):
        limiter = RateLimiter(max_events=1, window_seconds=60)
        assert limiter.is_allowed("first") is True
        assert limiter.is_allowed("second") is True
        assert limiter.is_allowed("first") is False

    def test_window_expiry_allows_again(self, monkeypatch):
        now = 1000.0
        monkeypatch.setattr("demetra.services.utils.time.monotonic", lambda: now)

        limiter = RateLimiter(max_events=1, window_seconds=60)
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is False

        now += 61
        assert limiter.is_allowed("ip") is True

    def test_denied_events_do_not_consume_budget(self):
        limiter = RateLimiter(max_events=2, window_seconds=60)
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is True
        assert limiter.is_allowed("ip") is False
        assert limiter.is_allowed("ip") is False
