from unittest.mock import patch

import pytest
from pydantic import SecretStr

from demetra.library.models import SessionEnvironment
from demetra.services.llm.factory import build_llm


OPENROUTER_SETTINGS = {
    "api_key": "settings-key",
    "model": "settings/model",
    "base_url": "https://openrouter.example/v1",
}


class TestBuildLlmEnvLayers:
    @pytest.mark.asyncio
    async def test_wires_resolved_environment_into_model(self):
        environment = SessionEnvironment(
            project_environment={"OPENROUTER_MODEL": "project/model"},
            user_environment={"OPENROUTER_API_KEY": "user-key"},
        )

        with patch("demetra.settings.OPENROUTER", OPENROUTER_SETTINGS):
            llm = await build_llm(temperature=0.1, max_tokens=10, environment=environment)

        assert llm.model_name == "project/model"
        api_key = llm.openai_api_key
        assert isinstance(api_key, SecretStr)
        assert api_key.get_secret_value() == "user-key"

    @pytest.mark.asyncio
    async def test_project_layer_wins_over_user_layer(self):
        environment = SessionEnvironment(
            project_environment={"OPENROUTER_MODEL": "project/model"},
            user_environment={"OPENROUTER_MODEL": "user/model"},
        )

        with patch("demetra.settings.OPENROUTER", OPENROUTER_SETTINGS):
            llm = await build_llm(temperature=0.1, max_tokens=10, environment=environment)

        assert llm.model_name == "project/model"
