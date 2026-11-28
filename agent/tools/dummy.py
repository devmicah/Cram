"""Dummy tool for exercising the agent loop."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agent.config import get_config
from agent.tools.base import Tool


def get_current_time(timezone: str | None = None) -> dict[str, str]:
    """Return the current date, time, and weekday (default: the configured timezone)."""
    timezone = timezone or get_config().timezone
    try:
        now = datetime.now(ZoneInfo(timezone))
    except ZoneInfoNotFoundError:
        raise ValueError(f"Unknown timezone '{timezone}'. Use an IANA name like 'America/Chicago'.")
    return {
        "iso": now.isoformat(timespec="seconds"),
        "date": now.strftime("%Y-%m-%d"),
        "weekday": now.strftime("%A"),
        "time": now.strftime("%H:%M"),
        "timezone": timezone,
    }


TOOL = Tool(
    name="get_current_time",
    description=(
        "Get the current date, time, and weekday. Use this whenever the answer depends on "
        "today's date (deadlines, 'this week', how many days until something)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "timezone": {
                "type": "string",
                "description": "IANA timezone name. Defaults to the student's configured timezone.",
            }
        },
        "required": [],
        "additionalProperties": False,
    },
    fn=get_current_time,
)
