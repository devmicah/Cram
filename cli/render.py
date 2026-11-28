"""Rich rendering: streaming Markdown, spinner, tool lines, footers."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.spinner import Spinner
from rich.text import Text

from agent.events import ErrorEvent, ToolCall, ToolResult, TurnDone
from agent.usage import Usage

ACCENT = "#d97757"
STOP_NOTES = {
    "max_steps": "hit step limit",
    "max_tokens": "response cut off",
    "refusal": "declined",
    "interrupted": "interrupted",
    "error": "error",
}


def fmt_args(args: dict[str, Any], limit: int = 70) -> str:
    """Compact one-line rendering of tool arguments."""
    s = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in args.items())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def fmt_usage(u: Usage) -> str:
    """'1,234 in · 456 out · ~$0.0123' (cost is an API-price estimate)."""
    cost = f"~${u.cost_usd:.4f}" + ("+?" if u.unpriced_calls else "")
    cache = f" · {u.cache_read_tokens:,} cache read" if u.cache_read_tokens else ""
    cache += f" · {u.cache_write_tokens:,} cache write" if u.cache_write_tokens else ""
    return f"{u.input_tokens:,} in · {u.output_tokens:,} out{cache} · {cost}"


def summarize_output(output: str, limit: int = 90) -> str:
    """One-line preview of a tool result (compact JSON when possible)."""
    text = output.strip()
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, separators=(", ", ": "))
    except (ValueError, TypeError):
        text = (text.splitlines() or [""])[0]
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Renderer:
    """Draws one turn at a time. Only one Rich Live is active at once."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self._live: Live | None = None
        self._buf = ""
        self._spinning = False

    # -- live region management ------------------------------------------

    def _stop(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None
        self._spinning = False

    def spinner(self, label: str = "Thinking…") -> None:
        """Show a transient spinner until the next output."""
        self._stop()
        self._live = Live(Spinner("dots", Text(label, style="dim"), style=ACCENT),
                          console=self.console, refresh_per_second=12, transient=True)
        self._live.start()
        self._spinning = True

    def pause(self) -> None:
        """Stop live drawing (e.g. before an approval prompt)."""
        self.flush()

    def flush(self) -> None:
        """Finish any streaming text block."""
        self._stop()
        if self._buf and not self.console.is_terminal:
            self.console.print(Markdown(self._buf))  # no live redraw when piped
        self._buf = ""

    # -- events ------------------------------------------------------------

    def text_delta(self, chunk: str) -> None:
        if not self.console.is_terminal:
            self._stop()
            self._buf += chunk
            return
        if self._spinning or self._live is None:
            self._stop()
            self._live = Live(Markdown(""), console=self.console, refresh_per_second=12,
                              vertical_overflow="visible")
            self._live.start()
        self._buf += chunk
        self._live.update(Markdown(self._buf))

    def text(self, text: str) -> None:
        self.flush()
        self.console.print(Markdown(text))

    def tool_call(self, ev: ToolCall) -> None:
        self.flush()
        self.console.print(Text.assemble(("⏺ ", ACCENT), (ev.name, "bold"), (f"({fmt_args(ev.input)})", "dim")))
        self.spinner(f"Running {ev.name}…")

    def tool_result(self, ev: ToolResult) -> None:
        self._stop()
        first = summarize_output(ev.output)
        style = "red" if ev.is_error else "dim"
        self.console.print(Text.assemble(("  ⎿  ", "dim"), (first or "(done)", style)))
        self.spinner()

    def error(self, ev: ErrorEvent) -> None:
        self.flush()
        self.console.print(Text("✗ " + ev.message, style="bold red" if ev.fatal else "yellow"))

    def turn_done(self, ev: TurnDone) -> None:
        self.flush()
        note = STOP_NOTES.get(ev.stop_reason)
        parts = [f"{ev.steps} step{'s' if ev.steps != 1 else ''}", fmt_usage(ev.usage)]
        line = Text(" · ".join(parts), style="dim")
        if note:
            line.append(f" · {note}", style="yellow")
        if ev.detail and ev.stop_reason == "error":
            line.append(f" ({ev.detail})", style="yellow")
        self.console.print(line)
        self.console.print()
