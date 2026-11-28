"""Discover tool modules in this package and filter them by mode."""

from __future__ import annotations

import importlib
import pkgutil
from functools import cache

from agent.tools.base import Tool

_SKIP = {"base", "registry"}


@cache
def all_tools() -> dict[str, Tool]:
    """Import every tool module once and return {name: Tool}."""
    import agent.tools as pkg

    found: dict[str, Tool] = {}
    for info in pkgutil.iter_modules(pkg.__path__):
        if info.name in _SKIP or info.name.startswith("_"):
            continue
        module = importlib.import_module(f"agent.tools.{info.name}")
        tools = list(getattr(module, "TOOLS", [])) + ([module.TOOL] if hasattr(module, "TOOL") else [])
        for tool in tools:
            if tool.name in found:
                raise ValueError(f"Duplicate tool name: {tool.name}")
            found[tool.name] = tool
    return found


def get_tools(names: tuple[str, ...] | list[str]) -> list[Tool]:
    """Return the named tools, sorted by name so the request prefix stays cacheable."""
    available = all_tools()
    unknown = [n for n in names if n not in available]
    if unknown:
        raise ValueError(f"Unknown tool(s): {', '.join(unknown)}")
    return [available[n] for n in sorted(names)]
