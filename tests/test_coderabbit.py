import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from demetra.services.agents.coderabbit import (
    coderabbit_review_agent,
    format_findings_for_review,
    parse_agent_output,
    run_coderabbit_agent,
)


def _stream(*events: dict) -> str:
    return "\n".join(json.dumps(event) for event in events)


class TestParseAgentOutput:
    def test_collects_only_finding_events(self):
        stdout = _stream(
            {"type": "review_context", "workingDirectory": "/repo"},
            {
                "type": "finding",
                "severity": "major",
                "fileName": "demetra/app.py",
                "startLine": 10,
                "endLine": 12,
                "title": "Bug",
                "codegenInstructions": "Fix it",
            },
            {"type": "heartbeat"},
            {
                "type": "finding",
                "severity": "trivial",
                "fileName": "demetra/utils.py",
                "title": "Nit",
                "comment": "Rename this",
            },
            {"type": "complete", "status": "review_completed", "findings": 2},
        )

        findings = parse_agent_output(stdout)

        assert len(findings) == 2
        assert findings[0]["file_name"] == "demetra/app.py"
        assert findings[0]["start_line"] == 10
        assert findings[0]["end_line"] == 12
        assert findings[0]["severity"] == "major"
        assert findings[0]["instructions"] == "Fix it"
        assert findings[1]["instructions"] == "Rename this"
        assert findings[1]["start_line"] is None

    def test_skips_malformed_lines_without_raising(self):
        stdout = "\n".join(
            [
                "not json",
                json.dumps({"type": "finding", "severity": "minor", "fileName": "a.py", "comment": "Real finding"}),
                "{broken",
            ]
        )

        findings = parse_agent_output(stdout)

        assert len(findings) == 1
        assert findings[0]["instructions"] == "Real finding"

    def test_falls_back_to_comment_when_instructions_are_empty(self):
        stdout = _stream(
            {
                "type": "finding",
                "severity": "minor",
                "fileName": "a.py",
                "codegenInstructions": "",
                "comment": "Fallback text",
            }
        )

        findings = parse_agent_output(stdout)

        assert findings[0]["instructions"] == "Fallback text"

    def test_keeps_every_severity(self):
        severities = ["critical", "major", "minor", "trivial", "info", "none"]
        stdout = _stream(
            *(
                {"type": "finding", "severity": severity, "fileName": "a.py", "comment": "Finding"}
                for severity in severities
            )
        )

        findings = parse_agent_output(stdout)

        assert [finding["severity"] for finding in findings] == severities


class TestFormatFindingsForReview:
    def test_renders_location_severity_and_body(self):
        findings = parse_agent_output(
            _stream(
                {
                    "type": "finding",
                    "severity": "major",
                    "fileName": "demetra/app.py",
                    "startLine": 5,
                    "title": "Bug",
                    "codegenInstructions": "Fix it",
                }
            )
        )

        text = format_findings_for_review(findings)

        assert text.startswith("Finding 1 — demetra/app.py:5 [major]")
        assert "Fix it" in text

    def test_returns_empty_string_without_findings(self):
        assert format_findings_for_review([]) == ""


class TestCodeRabbitAgent:
    @pytest.fixture
    def mock_run_command(self):
        with patch(
            "demetra.services.agents.coderabbit.run_command",
            new_callable=AsyncMock,
            return_value=(0, "", ""),
        ) as mock:
            yield mock

    @pytest.fixture
    def mock_coderabbit_config(self):
        config = {"path": Path("/usr/local/bin/coderabbit"), "api_key": "cr-test", "region": "us"}
        with (
            patch("demetra.services.agents.coderabbit.CODERABBIT", config),
            patch("demetra.settings.CODERABBIT", config),
        ):
            yield

    @pytest.mark.asyncio
    async def test_builds_the_agent_command_with_the_api_key(self, mock_run_command, mock_coderabbit_config):
        await run_coderabbit_agent(Path("/test"))

        command = mock_run_command.call_args.kwargs["command"]
        assert str(command[0]) == "/usr/local/bin/coderabbit"
        assert "review" in command
        assert "--agent" in command
        assert "--uncommitted" in command
        assert "--include-untracked" in command
        assert "--api-key" in command
        assert "cr-test" in command
        assert "--region" not in command

    @pytest.mark.asyncio
    async def test_omits_the_api_key_when_unconfigured(self, mock_run_command):
        config = {"path": Path("/usr/local/bin/coderabbit"), "api_key": None, "region": "us"}
        with (
            patch("demetra.services.agents.coderabbit.CODERABBIT", config),
            patch("demetra.settings.CODERABBIT", config),
        ):
            await run_coderabbit_agent(Path("/test"))

        command = mock_run_command.call_args.kwargs["command"]
        assert "--api-key" not in command
        assert "--region" not in command

    @pytest.mark.asyncio
    async def test_adds_the_eu_region_with_a_key(self, mock_run_command):
        config = {"path": Path("/usr/local/bin/coderabbit"), "api_key": "cr-eu", "region": "eu"}
        with (
            patch("demetra.services.agents.coderabbit.CODERABBIT", config),
            patch("demetra.settings.CODERABBIT", config),
        ):
            await run_coderabbit_agent(Path("/test"))

        command = mock_run_command.call_args.kwargs["command"]
        assert "--region" in command
        assert "eu" in command

    @pytest.mark.asyncio
    async def test_returns_a_nonzero_exit_without_raising(self, mock_run_command, mock_coderabbit_config):
        mock_run_command.return_value = (1, "", "review failed")

        exit_code, findings, stderr = await run_coderabbit_agent(Path("/test"))

        assert exit_code == 1
        assert findings == []
        assert stderr == "review failed"

    @pytest.mark.asyncio
    async def test_parses_findings_from_stdout(self, mock_run_command, mock_coderabbit_config):
        mock_run_command.return_value = (
            0,
            _stream(
                {
                    "type": "finding",
                    "severity": "major",
                    "fileName": "a.py",
                    "codegenInstructions": "Fix",
                }
            ),
            "",
        )

        exit_code, findings, _ = await run_coderabbit_agent(Path("/test"))

        assert exit_code == 0
        assert len(findings) == 1
        assert findings[0]["file_name"] == "a.py"

    @pytest.mark.asyncio
    async def test_review_agent_delegates_to_the_runner(self, mock_run_command, mock_coderabbit_config):
        result = await coderabbit_review_agent(Path("/test"))

        assert result[0] == 0
        mock_run_command.assert_awaited_once()
