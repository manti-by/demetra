from langchain_openai import ChatOpenAI

from demetra.library.models import SessionEnvironment


OPENROUTER_MODEL_PREFIX = "openrouter/"


def api_model_name(model: str) -> str:
    """Return the OpenRouter model id the chat model is built with.

    OpenRouter serves bare ``vendor/model`` ids, while a configured model may
    carry the ``openrouter/`` provider prefix used for pricing and history. The
    prefix is stripped here only, so recorded and priced names stay unchanged.
    A native ``openrouter/`` slug such as ``openrouter/auto`` has no vendor
    segment after the prefix, so it is passed through unchanged instead of being
    truncated to a model id OpenRouter does not serve.

    Args:
        model: The resolved model name.

    Returns:
        str: The model id to send to OpenRouter.
    """
    stripped = model[len(OPENROUTER_MODEL_PREFIX) :]
    if model.lower().startswith(OPENROUTER_MODEL_PREFIX) and "/" in stripped:
        return stripped
    return model


def resolve_llm_model(environment: SessionEnvironment | None = None, *, model: str | None = None) -> str:
    """Return the model name the chat model is built with.

    Callers recording an LLM call in the session history need the model name
    without instantiating a chat model.

    Args:
        environment: Optional resolved env layer configuring the model; falls
            back to the settings-only layers when omitted.
        model: Optional explicit model overriding ``OPENROUTER_MODEL``.

    Returns:
        str: The resolved OpenRouter model name.
    """
    if model:
        return model
    resolver = environment or SessionEnvironment(project_environment={}, user_environment={})
    return resolver.openrouter_config["model"]


async def build_llm(
    *,
    temperature: float,
    max_tokens: int,
    max_retries: int = 2,
    environment: SessionEnvironment | None = None,
    model: str | None = None,
) -> ChatOpenAI:
    """Build a chat model backed by OpenRouter.

    Centralizes the model instantiation so changing the model or endpoint
    is a one-line config change instead of touching every chain. The resolved
    environment can override the model and API key via ``OPENROUTER_MODEL``
    and ``OPENROUTER_API_KEY``.

    Args:
        temperature: Sampling temperature for the model.
        max_tokens: Maximum number of tokens to generate.
        max_retries: Number of retries on transient API failures.
        environment: Optional resolved env layer configuring the model and
            API key; falls back to the settings-only layers when omitted.
        model: Optional explicit model overriding ``OPENROUTER_MODEL``, used by
            the callers that run a dedicated model such as the flow decider.

    Returns:
        ChatOpenAI: The configured chat model.
    """
    resolver = environment or SessionEnvironment(project_environment={}, user_environment={})
    config = resolver.openrouter_config
    return ChatOpenAI(
        model=api_model_name(resolve_llm_model(environment=resolver, model=model)),
        temperature=temperature,
        max_tokens=max_tokens,
        max_retries=max_retries,
        api_key=config["api_key"],
        base_url=config["base_url"],
    )
