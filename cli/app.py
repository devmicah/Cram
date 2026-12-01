"""`cram` entry point. Bare `cram` opens an interactive session."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from agent.config import ConfigError, load_config
from agent.modes import MODES
from cli.repl import Repl

app = typer.Typer(help="Cram: plan, study, quiz, and get feedback. Never does graded work for you.",
                  add_completion=False, invoke_without_command=True)
console = Console()

ONCE = typer.Option(False, "--once", "-p", help="Answer one prompt and exit (no interactive session).")
BACKEND = typer.Option(None, "--backend", help="Override config: 'subscription' or 'api'.")


def _config():
    try:
        return load_config()
    except ConfigError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)


def _start(mode: str, prompt: str | None, once: bool, backend: str | None) -> None:
    """Shared launcher for every mode."""
    if mode not in MODES:
        console.print(f"[red]Unknown mode '{mode}'. Available: {', '.join(MODES)}[/red]")
        raise typer.Exit(2)
    repl = Repl(_config(), mode=mode, backend=backend, console=console)
    if once:
        if not prompt:
            console.print("[red]--once needs a prompt.[/red]")
            raise typer.Exit(2)
        raise typer.Exit(0 if asyncio.run(repl.once(prompt)) else 1)
    asyncio.run(repl.run(prompt))


@app.callback()
def root(ctx: typer.Context, backend: Optional[str] = BACKEND) -> None:
    """Run with no command to start an interactive session."""
    if ctx.invoked_subcommand is None:
        _start("chat", None, False, backend)


@app.command()
def chat(prompt: Optional[str] = typer.Argument(None, help="Optional first message."),
         once: bool = ONCE, backend: Optional[str] = BACKEND) -> None:
    """General chat mode."""
    _start("chat", prompt, once, backend)


def _claude_cli() -> str | None:
    """Path to the Claude Code CLI bundled with the Agent SDK (or on PATH)."""
    import claude_agent_sdk

    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    return str(bundled) if bundled.exists() else shutil.which("claude")


@app.command()
def login() -> None:
    """Sign in with your Claude account (used by the subscription backend)."""
    cli = _claude_cli()
    if cli is None:
        console.print("[red]Claude Code CLI not found. Run `uv sync`.[/red]")
        raise typer.Exit(1)
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    raise typer.Exit(subprocess.call([cli, "auth", "login"], env=env))


@app.command()
def status() -> None:
    """Show which Claude account the subscription backend is signed in with."""
    cli = _claude_cli()
    if cli is None:
        console.print("[red]Claude Code CLI not found. Run `uv sync`.[/red]")
        raise typer.Exit(1)
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    raise typer.Exit(subprocess.call([cli, "auth", "status"], env=env))


@app.command()
def today(notes: Optional[str] = typer.Argument(None, help='Extra context, e.g. "I have work 4-9pm".'),
          once: bool = ONCE, backend: Optional[str] = BACKEND) -> None:
    """Prioritized daily plan from Canvas deadlines."""
    _start("today", f"Plan my day. {notes or ''}".strip(), once, backend)


@app.command()
def plan(when: list[str] = typer.Argument(..., help='Dates and notes, e.g. 2026-12-01 2026-12-14 "I work Saturdays"'),
         once: bool = ONCE, backend: Optional[str] = BACKEND) -> None:
    """Calendar of what to work on each day between two dates (saved as .md + .ics)."""
    _start("plan", f"Build my study calendar for: {' '.join(when)}", once, backend)


@app.command()
def study(topic: str = typer.Argument(..., help='e.g. "linalg eigenvalues"'), once: bool = ONCE,
          backend: Optional[str] = BACKEND) -> None:
    """Study guides and practice questions from your materials."""
    _start("study", f"Make me a study guide for: {topic}", once, backend)


@app.command()
def quiz(course: str = typer.Argument(..., help="Course alias or name, e.g. linalg."),
         topic: Optional[str] = typer.Argument(None, help="Optional topic, e.g. eigenvalues."),
         backend: Optional[str] = BACKEND) -> None:
    """Interactive quiz with weak-topic tracking."""
    _start("quiz", f"Quiz me on: {course} {topic or ''}".strip(), False, backend)


@app.command()
def weak(course: Optional[str] = typer.Argument(None, help="Course alias; omit for all.")) -> None:
    """Show weak topics from your quiz history (no AI call)."""
    Repl(_config(), console=console).show_weak(course or "")


@app.command()
def feedback(path: str = typer.Argument(..., help="A file you wrote (R, Python, notebook, or a draft)."),
             assignment: Optional[str] = typer.Option(None, "--assignment", "-a",
                                                      help="Assignment name or Canvas id, for rubric checks."),
             backend: Optional[str] = BACKEND) -> None:
    """Feedback on your own code or draft (no rewrites)."""
    repl = Repl(_config(), backend=backend, console=console)
    arg = shlex.join([path] + ([assignment] if assignment else []))

    async def go() -> None:
        if await repl.feedback(arg):
            await repl.run()

    asyncio.run(go())


def main() -> None:
    """Console-script entry point."""
    app()
