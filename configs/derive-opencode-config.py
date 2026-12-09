"""Derive a provider-credentials-only OpenCode config from a host config file.

The host credential file mounted into the containers carries model provider
credentials, but it is also an OpenCode config that may hold MCP servers,
agents, plugins or permissions. Mounting it directly as the container's global
``opencode.json`` would let those host sections shadow the project config, so
the container derives a config that keeps only ``$schema`` and ``provider``.
"""

import argparse
import json
import os
from pathlib import Path
from typing import Any


PROVIDER_ONLY_KEYS = ("$schema", "provider")
DEFAULT_CONTEXT_LIMIT = 200_000


def clamp_context_limits(provider: dict[str, Any], *, limit: int) -> None:
    """Lower every declared model context window to at most ``limit`` tokens.

    OpenCode compacts a session only near the declared window, so a 1M window
    lets a long build session grow to several hundred thousand tokens before it
    is compacted; each turn re-reads all of it. Models without a declared
    window are left untouched.

    Args:
        provider: The ``provider`` section, modified in place.
        limit: The largest context window to keep, in tokens.
    """
    for entry in provider.values():
        models = entry.get("models") if isinstance(entry, dict) else None
        if not isinstance(models, dict):
            continue
        for model in models.values():
            model_limit = model.get("limit") if isinstance(model, dict) else None
            if isinstance(model_limit, dict) and isinstance(model_limit.get("context"), int):
                model_limit["context"] = min(model_limit["context"], limit)


def derive_config(source: Path, *, context_limit: int = DEFAULT_CONTEXT_LIMIT) -> dict[str, Any]:
    """Return the provider-credentials-only subset of a host OpenCode config.

    Args:
        source: Path to the host OpenCode config JSON file.
        context_limit: The largest model context window to keep, in tokens.

    Returns:
        dict[str, Any]: A config holding only ``$schema`` and ``provider``, with
            declared context windows clamped to ``context_limit``.

    Raises:
        ValueError: When the file is not a JSON object or ``provider`` is not
            an object.
    """
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{source} must contain a JSON object")
    if "provider" in data and not isinstance(data["provider"], dict):
        raise ValueError(f"{source} has a non-object 'provider' section")

    config = {key: data[key] for key in PROVIDER_ONLY_KEYS if key in data}
    if "provider" in config:
        clamp_context_limits(provider=config["provider"], limit=context_limit)
    return config


def write_config(config: dict[str, Any], target: Path) -> None:
    """Write a derived config atomically with owner-only permissions.

    The temporary file is created with mode ``0600`` before any credential is
    written, so provider keys are never readable by another user during the
    write. A failed write or replace removes the temporary file.

    Args:
        config: The derived config mapping.
        target: The destination path.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(f"{target.suffix}.tmp")
    payload = json.dumps(config, indent=2) + "\n"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
        temporary.replace(target)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def main() -> None:
    """Derive the container's global OpenCode config from the mounted host file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Host OpenCode config with provider credentials")
    parser.add_argument("target", type=Path, help="Derived provider-only config path")
    args = parser.parse_args()

    context_limit = int(os.environ.get("OPENCODE_CONTEXT_LIMIT", DEFAULT_CONTEXT_LIMIT))
    write_config(config=derive_config(source=args.source, context_limit=context_limit), target=args.target)


if __name__ == "__main__":
    main()
