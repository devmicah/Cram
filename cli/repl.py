"""Interactive session: prompt_toolkit input + Rich output, driving any Backend."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from datetime import date
from pathlib import Path
from typing import Any

# Some terminals (e.g. embedded panels) don't answer cursor-position requests;
# prompt_toolkit then prints a warning. We don't need CPR.
os.environ.setdefault("PROMPT_TOOLKIT_NO_CPR", "1")

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.table import Table
from rich.text import Text

from agent.backends import make_backend
from agent.backends.base import Backend
from agent.config import PROJECT_ROOT, Config
from agent import student_files
from agent.memory import get_memory
from agent.tools import memory_tools
from agent.events import Decision, ErrorEvent, Text as TextEvent, TextDelta, ToolCall, ToolResult, TurnDone
from agent.modes import MODES, get_mode
from agent.usage import Usage
from cli.commands import BY_NAME, COMMANDS, SlashCompleter, parse
from cli.keys import CtrlCWatcher
from cli.render import ACCENT, Renderer, fmt_args, fmt_usage

SHORTCUTS = "Enter send · Esc+Enter or trailing \\ for newline · ↑/↓ history · Tab complete · Ctrl-C interrupt · Ctrl-D quit"


def _key_bindings() -> KeyBindings:
    kb = KeyBindings()

    @kb.add("enter")
    def _(event: Any) -> None:
        buf = event.current_buffer
        if buf.complete_state and buf.complete_state.current_completion:
            buf.apply_completion(buf.complete_state.current_completion)
        elif buf.text.endswith("\\"):
            buf.delete_before_cursor(1)
            buf.insert_text("\n")
        else:
            buf.validate_and_handle()

    @kb.add("escape", "enter")
    def _(event: Any) -> None:
        event.current_buffer.insert_text("\n")

    return kb


class Repl:
    """One interactive session. Switching modes swaps the backend."""

    def __init__(self, config: Config, mode: str = "chat", backend: str | None = None,
                 console: Console | None = None) -> None:
        self.config = config
        self.backend_name = backend or config.backend
        self.console = console or Console()
        self.renderer = Renderer(self.console)
        self.backend: Backend = make_backend(config, get_mode(mode), self.backend_name)
        self.total = Usage()
        self._session: PromptSession[str] | None = None
        self._keys = CtrlCWatcher(self._on_ctrl_c)
        self.last_answer = ""
        self.last_prompt = ""
        self._session_id: int | None = None
        self._first_prompt = ""

    # -- entry points ------------------------------------------------------

    async def run(self, first_message: str | None = None) -> None:
        """Interactive loop until /exit or Ctrl-D."""
        self._session = PromptSession(
            history=FileHistory(str(PROJECT_ROOT / ".cram_history")),
            completer=SlashCompleter(), complete_while_typing=True,
            key_bindings=_key_bindings(), multiline=True,
            prompt_continuation=lambda width, n, soft: " " * (width - 2) + "┊ ",
            bottom_toolbar=self._toolbar,
        )
        self._banner()
        pending = first_message
        try:
            while True:
                if pending is None:
                    try:
                        pending = await self._session.prompt_async(HTML(f'<style fg="{ACCENT}">›</style> '))
                    except KeyboardInterrupt:
                        continue  # Ctrl-C clears the line, like most shells
                    except EOFError:
                        break
                line, pending = pending.strip(), None
                if line and not await self.handle(line):
                    break
        finally:
            await self.backend.close()
            self._end_session()
            if self.total.calls:
                self.console.print(Text(f"Session: {fmt_usage(self.total)}", style="dim"))

    async def once(self, message: str) -> bool:
        """Answer a single message and exit. Returns False on a fatal error."""
        try:
            return await self.ask(message)
        finally:
            await self.backend.close()
            self._end_session()

    # -- input handling ----------------------------------------------------

    async def handle(self, line: str) -> bool:
        """Handle one input line. Returns False to quit."""
        cmd = parse(line)
        if cmd is None:
            return await self.ask(line)
        name, arg = cmd
        command = BY_NAME.get(name)
        if command is None:
            self.console.print(Text(f"Unknown command /{name}. Try /help.", style="yellow"))
        elif command.name == "exit":
            return False
        elif command.name == "help":
            self._help()
        elif command.name == "usage":
            self.console.print(Text(f"Session: {fmt_usage(self.total)}", style="dim"))
        elif command.name == "clear":
            await self.backend.reset()
            self.console.clear()
            self.console.print(Text("Started a fresh conversation.", style="dim"))
        elif command.name == "weak":
            self.show_weak(arg)
        elif command.name == "save":
            self.save(arg)
        elif command.name in ("mode", "chat"):
            await self.switch_mode(arg if command.name == "mode" else "chat")
        elif command.name == "feedback":
            return await self.feedback(arg)
        elif command.mode:
            if command.args.startswith("<") and not arg:
                self.console.print(Text(f"Usage: /{command.name} {command.args}", style="yellow"))
                return True
            await self.switch_mode(command.mode)
            return await self.ask(command.starter.format(arg=arg).strip())
        elif command.milestone:
            self.console.print(Text(f"/{command.name} isn't built yet. Coming in milestone {command.milestone}.",
                                    style="yellow"))
        return True

    async def switch_mode(self, name: str) -> None:
        if not name:
            self.console.print(Text("Modes: " + ", ".join(MODES), style="dim"))
            return
        try:
            mode = get_mode(name)
        except ValueError as e:
            self.console.print(Text(str(e), style="yellow"))
            return
        await self.backend.close()
        self._end_session()
        self.backend = make_backend(self.config, mode, self.backend_name)
        self.console.print(Text(f"Switched to {mode.name} mode (fresh conversation).", style="dim"))

    async def ask(self, message: str) -> bool:
        """Run one turn, streaming events to the renderer. Ctrl-C interrupts the turn."""
        ok = True
        pieces: list[str] = []
        self._begin_session(message)
        self._keys.start()
        self.renderer.spinner()
        try:
            async for ev in self.backend.send(message, self._approve):
                if isinstance(ev, TextDelta):
                    pieces.append(ev.text)
                    self.renderer.text_delta(ev.text)
                elif isinstance(ev, TextEvent):
                    pieces.append(ev.text)
                    self.renderer.text(ev.text)
                elif isinstance(ev, ToolCall):
                    pieces.append("\n\n")
                    self.renderer.tool_call(ev)
                elif isinstance(ev, ToolResult):
                    self.renderer.tool_result(ev)
                elif isinstance(ev, ErrorEvent):
                    self.renderer.error(ev)
                    ok = ok and not ev.fatal
                elif isinstance(ev, TurnDone):
                    self.total.add(ev.usage)
                    if "".join(pieces).strip():
                        self.last_answer, self.last_prompt = "".join(pieces).strip(), message
                    self.renderer.turn_done(ev)
        finally:
            self.renderer.flush()
            self._keys.stop()
        return ok

    async def feedback(self, arg: str) -> bool:
        """/feedback <file> [assignment]: share a file, then ask for feedback on it."""
        try:
            parts = shlex.split(arg)
        except ValueError:
            parts = arg.split()
        if not parts:
            self.console.print(Text("Usage: /feedback <file> [assignment name or id]", style="yellow"))
            return True
        try:
            path = student_files.allow(parts[0])
        except ValueError as e:
            self.console.print(Text(str(e), style="yellow"))
            return True
        assignment = " ".join(parts[1:])
        await self.switch_mode("feedback")
        self.console.print(Text(f"Shared {path} (read-only).", style="dim"))
        message = f"Please give me feedback on my work in {path}."
        if assignment:
            message += f" It's for this assignment: {assignment}. Check it against the rubric."
        return await self.ask(message)

    # -- memory ------------------------------------------------------------

    def _begin_session(self, message: str) -> None:
        if self._session_id is None:
            self._session_id = get_memory().start_session(self.backend.mode.name)
            self._first_prompt = message
            memory_tools.set_session(self._session_id)

    def _end_session(self) -> None:
        if self._session_id is not None:
            get_memory().end_session(self._session_id, self._first_prompt)
            self._session_id = None
            memory_tools.set_session(None)

    def show_weak(self, course: str = "") -> None:
        """Print weak topics straight from the database (no model call)."""
        result = memory_tools.get_weak_topics(course or None, limit=15)
        if not result["weak_topics"]:
            self.console.print(Text(result["note"], style="dim"))
            return
        table = Table(box=None, padding=(0, 2), header_style="bold")
        for col in ("course", "topic", "mastery", "right", "last seen", "why"):
            table.add_column(col)
        for w in result["weak_topics"]:
            table.add_row(w["course"], w["label"], f"{w['mastery']:.0%}",
                          f"{round(w['accuracy'] * w['attempts'])}/{w['attempts']}",
                          f"{w['days_since']:g}d ago", w["reason"])
        self.console.print(table)

    def save(self, name: str = "") -> Path | None:
        """Write the last answer to study_guides/<date>-<mode>-<name>.md."""
        if not self.last_answer:
            self.console.print(Text("Nothing to save yet.", style="yellow"))
            return None
        slug = re.sub(r"[^a-z0-9]+", "-", (name or self.last_prompt).lower()).strip("-")[:50] or "answer"
        path = PROJECT_ROOT / "study_guides" / f"{date.today():%Y-%m-%d}-{self.backend.mode.name}-{slug}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"<!-- prompt: {self.last_prompt} -->\n\n{self.last_answer}\n")
        self.console.print(Text(f"Saved to {path.relative_to(PROJECT_ROOT)}", style="green"))
        return path

    def _on_ctrl_c(self) -> None:
        self.renderer.flush()
        self.console.print(Text("Interrupting…", style="yellow"))
        asyncio.ensure_future(self.backend.interrupt())

    async def _approve(self, tool: str, args: dict[str, Any]) -> Decision:
        """Ask before running a tool that needs approval."""
        self.renderer.pause()
        self._keys.stop()  # give the terminal back to the prompt
        self.console.print(Text.assemble(("? ", ACCENT), ("Allow ", ""), (tool, "bold"), (f"({fmt_args(args)})", "dim")))
        try:
            answer = await PromptSession().prompt_async(HTML("  <b>[y]</b>es · <b>[n]</b>o · <b>[a]</b>lways this session › "))
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        decision: Decision = {"y": "allow", "a": "always"}.get(answer.strip().lower()[:1], "deny")
        self._keys.start()
        self.renderer.spinner()
        return decision

    # -- chrome ------------------------------------------------------------

    def _toolbar(self) -> HTML:
        t = self.total
        tokens = t.input_tokens + t.output_tokens + t.cache_read_tokens + t.cache_write_tokens
        return HTML(f" <b>{self.backend.mode.name}</b> · {self.config.model} · {self.backend_name}"
                    f" · {tokens:,} tok · ~${t.cost_usd:.3f}   <i>/help</i>")

    def _banner(self) -> None:
        self.console.print(Text.assemble(("✻ ", ACCENT), ("Cram", "bold"),
                                         (f"  {self.backend.mode.name} mode · {self.config.model} · effort "
                                          f"{self.config.effort}", "dim")))
        self.console.print(Text("  /help for commands · I explain, quiz, and give feedback; I don't do graded work.",
                                style="dim"))
        self.console.print()

    def _help(self) -> None:
        table = Table(show_header=False, box=None, padding=(0, 2))
        for c in COMMANDS:
            label = f"/{c.name} {c.args}".strip()
            note = f" [dim](milestone {c.milestone})[/dim]" if c.milestone else ""
            table.add_row(f"[bold]{label}[/bold]", c.help + note)
        self.console.print(table)
        self.console.print(Text(SHORTCUTS, style="dim"))
