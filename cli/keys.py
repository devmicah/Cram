"""Read Ctrl-C as a keypress while a turn runs.

A normal SIGINT would also hit the Claude CLI child process (same process
group) and kill it. Turning off the terminal's ISIG flag makes Ctrl-C arrive
as a byte on stdin instead, so we can interrupt the turn cleanly.
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Callable

try:
    import termios
except ImportError:  # Windows
    termios = None  # type: ignore[assignment]

CTRL_C = b"\x03"


class CtrlCWatcher:
    """While started, Ctrl-C calls `on_ctrl_c` instead of sending SIGINT."""

    def __init__(self, on_ctrl_c: Callable[[], None]) -> None:
        self.on_ctrl_c = on_ctrl_c
        self._old: list | None = None
        self._fd: int | None = None

    @property
    def supported(self) -> bool:
        return termios is not None and sys.stdin.isatty()

    def start(self) -> None:
        if not self.supported or self._old is not None:
            return
        fd = sys.stdin.fileno()
        self._old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ISIG | termios.ICANON | termios.ECHO)
        termios.tcsetattr(fd, termios.TCSANOW, new)
        self._fd = fd
        asyncio.get_running_loop().add_reader(fd, self._on_input)

    def stop(self) -> None:
        if self._old is None or self._fd is None:
            return
        asyncio.get_running_loop().remove_reader(self._fd)
        termios.tcsetattr(self._fd, termios.TCSANOW, self._old)
        self._old = self._fd = None

    def _on_input(self) -> None:
        try:
            data = os.read(self._fd, 1024) if self._fd is not None else b""
        except OSError:
            return
        if CTRL_C in data:
            self.on_ctrl_c()
