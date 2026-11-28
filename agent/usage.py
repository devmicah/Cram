"""Token and cost accounting per turn and per session."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.config import Price


@dataclass
class Usage:
    """Token counts and estimated USD cost. `unpriced_calls` counts models missing from pricing."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    unpriced_calls: int = 0

    def add(self, other: Usage) -> None:
        """Accumulate another Usage into this one."""
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


class UsageTracker:
    """Converts API usage objects into Usage records and keeps a session total."""

    def __init__(self, pricing: dict[str, Price]) -> None:
        self.pricing = pricing
        self.session = Usage()

    def record(self, model: str, api_usage: Any) -> Usage:
        """Record one API response's usage; returns that call's Usage."""
        u = Usage(
            input_tokens=getattr(api_usage, "input_tokens", 0) or 0,
            output_tokens=getattr(api_usage, "output_tokens", 0) or 0,
            cache_read_tokens=getattr(api_usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(api_usage, "cache_creation_input_tokens", 0) or 0,
            calls=1,
        )
        price = self.pricing.get(model)
        if price is None:
            u.unpriced_calls = 1
        else:
            u.cost_usd = (
                u.input_tokens * price.input
                + u.output_tokens * price.output
                + u.cache_read_tokens * price.cache_read
                + u.cache_write_tokens * price.cache_write
            ) / 1_000_000
        self.session.add(u)
        return u
