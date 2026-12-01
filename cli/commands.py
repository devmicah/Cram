"""Slash-command registry, parsing, and tab completion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document

from agent.modes import MODES


@dataclass(frozen=True)
class Command:
    """A slash command. `milestone` marks commands not built yet."""

    name: str
    help: str
    args: str = ""
    milestone: int | None = None
    mode: str | None = None       # switch to this mode and send `starter`
    starter: str = ""             # first message; {arg} is replaced with the command's argument


COMMANDS: tuple[Command, ...] = (
    Command("today", "Prioritized plan from your Canvas deadlines", "[notes]", mode="today",
            starter="Plan my day. {arg}"),
    Command("plan", "Calendar of what to work on each day in a date range", "[start] [end] [notes]",
            mode="plan", starter="Build my study calendar for: {arg}"),
    Command("study", "Study guide + practice questions from your materials", "<topic>", mode="study",
            starter="Make me a study guide for: {arg}"),
    Command("quiz", "Interactive quiz; tracks what you miss", "<course> [topic]", mode="quiz",
            starter="Quiz me on: {arg}"),
    Command("weak", "Show your weak topics from quiz history (no AI call)", "[course]"),
    Command("feedback", "Feedback on work you wrote (no rewrites)", "<file> [assignment]", mode="feedback"),
    Command("chat", "Switch to general chat mode"),
    Command("mode", "Switch mode (starts a fresh conversation)", "<name>"),
    Command("save", "Save the last answer as Markdown in study_guides/", "[name]"),
    Command("clear", "Start a fresh conversation"),
    Command("usage", "Show session tokens and estimated cost"),
    Command("help", "Show commands and shortcuts"),
    Command("exit", "Quit (or Ctrl-D)"),
)
BY_NAME = {c.name: c for c in COMMANDS} | {"quit": COMMANDS[-1]}


def parse(line: str) -> tuple[str, str] | None:
    """Split '/cmd args' into ('cmd', 'args'). Returns None for normal messages."""
    if not line.startswith("/") or line.startswith("//"):
        return None
    name, _, rest = line[1:].partition(" ")
    return name.lower(), rest.strip()


class SlashCompleter(Completer):
    """Completes /commands, and mode names after '/mode '."""

    def get_completions(self, document: Document, event: CompleteEvent) -> Iterable[Completion]:
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        if text.startswith("/mode "):
            word = text[len("/mode "):]
            for name, mode in MODES.items():
                if name.startswith(word):
                    yield Completion(name, start_position=-len(word), display_meta=mode.description)
            return
        if " " in text:
            return
        for c in COMMANDS:
            if c.name.startswith(text[1:]):
                meta = c.help + (f"  (milestone {c.milestone})" if c.milestone else "")
                yield Completion(f"/{c.name}", start_position=-len(text),
                                 display=f"/{c.name} {c.args}".strip(), display_meta=meta)
