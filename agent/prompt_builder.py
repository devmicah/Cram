"""Assemble a mode's system prompt: shared integrity rules first, then the mode prompt."""

from __future__ import annotations

from pathlib import Path

SHARED_PROMPT = "shared_integrity.md"


def build_system_prompt(mode: str, prompts_dir: Path) -> str:
    """Return the system prompt for `mode`. The integrity file is always included first."""
    shared = prompts_dir / SHARED_PROMPT
    mode_file = prompts_dir / f"{mode}.md"
    for f in (shared, mode_file):
        if not f.exists():
            raise FileNotFoundError(f"Missing prompt file: {f}")
    # Keep this deterministic (no timestamps) so the prompt cache stays warm.
    return f"{shared.read_text().strip()}\n\n---\n\n{mode_file.read_text().strip()}\n"
