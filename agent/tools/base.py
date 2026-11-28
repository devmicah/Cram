"""Tool definition and lightweight input validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


class ToolInputError(ValueError):
    """The model sent arguments that don't match the tool's schema."""


@dataclass(frozen=True)
class Tool:
    """A callable tool: name, description, JSON schema, and the Python function."""

    name: str
    description: str
    input_schema: dict[str, Any]
    fn: Callable[..., Any]

    def to_api(self) -> dict[str, Any]:
        """Return the tool definition in Anthropic API format."""
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}

    def run(self, args: dict[str, Any]) -> str:
        """Validate `args`, call the function, and return its result as text."""
        validate_input(self.input_schema, args)
        result = self.fn(**args)
        return result if isinstance(result, str) else json.dumps(result, indent=2, default=str)


def validate_input(schema: dict[str, Any], args: Any) -> None:
    """Check top-level required keys, unknown keys, types, and enums. Raises ToolInputError."""
    if not isinstance(args, dict):
        raise ToolInputError("arguments must be a JSON object")
    props: dict[str, Any] = schema.get("properties", {})
    missing = [k for k in schema.get("required", []) if k not in args]
    if missing:
        raise ToolInputError(f"missing required argument(s): {', '.join(missing)}")
    if schema.get("additionalProperties") is False:
        extra = [k for k in args if k not in props]
        if extra:
            raise ToolInputError(f"unexpected argument(s): {', '.join(extra)}")
    for key, value in args.items():
        spec = props.get(key, {})
        expected = spec.get("type")
        if expected in _JSON_TYPES:
            ok = isinstance(value, _JSON_TYPES[expected])
            if expected in ("integer", "number") and isinstance(value, bool):
                ok = False  # bool is a subclass of int in Python
            if not ok:
                raise ToolInputError(f"'{key}' must be of type {expected}")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolInputError(f"'{key}' must be one of {spec['enum']}")
