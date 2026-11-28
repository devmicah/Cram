"""Every test gets a throwaway memory database, so tests never touch cram.db."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent.memory import Memory, set_memory


@pytest.fixture(autouse=True)
def temp_memory(tmp_path: Path) -> Iterator[Memory]:
    mem = Memory(tmp_path / "test.db")
    set_memory(mem)
    yield mem
    set_memory(None)
