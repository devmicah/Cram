"""Backends run the model loop. `make_backend` picks one from config."""

from __future__ import annotations

from agent.backends.base import Backend
from agent.config import Config
from agent.modes import Mode

BACKENDS = ("subscription", "api")


def make_backend(config: Config, mode: Mode, name: str | None = None) -> Backend:
    """Create the configured backend for `mode`."""
    name = name or config.backend
    if name == "subscription":
        from agent.backends.subscription import SubscriptionBackend

        return SubscriptionBackend(config, mode)
    if name == "api":
        from agent.backends.api import ApiBackend

        return ApiBackend(config, mode)
    raise ValueError(f"Unknown backend '{name}'. Choose one of: {', '.join(BACKENDS)}")
