"""Sandbox, student-file access, and feedback wiring.

Sandbox tests run real code under sandbox-exec, so they're skipped on machines without it.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from agent import sandbox, student_files
from agent.backends.subscription import SubscriptionBackend
from agent.config import PROJECT_ROOT
from agent.modes import get_mode
from agent.tools.registry import all_tools
from cli.repl import Repl
from tests.test_backends import CONFIG, ScriptedBackend

needs_sandbox = pytest.mark.skipif(not sandbox.available(), reason="sandbox-exec not available")
needs_r = pytest.mark.skipif(shutil.which("Rscript") is None, reason="R not installed")

BUGGY_R = """scores <- c(88, 92, NA, 75)
avg <- mean(scores)
if (avg = NA) {
  print("no average")
}
"""


@pytest.fixture(autouse=True)
def clean_registry() -> Iterator[None]:
    student_files.clear()
    yield
    student_files.clear()


# -- sandbox -------------------------------------------------------------------

@needs_sandbox
def test_python_runs_and_reports_errors() -> None:
    r = sandbox.run("python", "print('hi')\n1/0")
    assert r.stdout == "hi\n" and r.exit_code == 1 and "ZeroDivisionError" in r.stderr


@needs_sandbox
def test_network_is_blocked() -> None:
    code = ("import socket\ntry:\n    socket.create_connection(('1.1.1.1', 53), timeout=3)\n    print('OPEN')\n"
            "except OSError:\n    print('BLOCKED')")
    assert sandbox.run("python", code).stdout.strip() == "BLOCKED"


@needs_sandbox
def test_writes_outside_temp_are_blocked(tmp_path: Path) -> None:
    target = tmp_path / "escape.txt"
    r = sandbox.run("python", f"open({str(target)!r}, 'w').write('x')")
    assert r.exit_code != 0 and not target.exists()
    assert sandbox.run("python", "open('ok.txt', 'w').write('x'); print('ok')").stdout == "ok\n"


@needs_sandbox
def test_secrets_are_unreadable() -> None:
    r = sandbox.run("python", f"print(open({str(PROJECT_ROOT / '.env')!r}).read())")
    assert r.exit_code != 0
    assert "Operation not permitted" in r.stderr or "No such file" in r.stderr


@needs_sandbox
def test_timeout_kills_runaway_code() -> None:
    r = sandbox.run("python", "while True: pass", timeout=1.5)
    assert r.timed_out and r.exit_code is None and r.seconds < 5


@needs_sandbox
def test_student_dir_is_readable_not_writable(tmp_path: Path) -> None:
    (tmp_path / "data.csv").write_text("a,b\n1,2\n")
    (tmp_path / ".env").write_text("SECRET=1")
    code = ("import os\nprint(open('data.csv').read().splitlines()[1])\nprint(os.path.exists('.env'))\n"
            "open('data.csv', 'a').write('3,4')")
    r = sandbox.run("python", code, student_dir=tmp_path)
    assert r.stdout.splitlines() == ["1,2", "False"] and r.exit_code != 0
    assert (tmp_path / "data.csv").read_text() == "a,b\n1,2\n"


@needs_sandbox
@needs_r
def test_r_reproduces_student_error() -> None:
    r = sandbox.run("r", BUGGY_R)
    assert r.exit_code == 1 and "unexpected '='" in r.stderr


def test_unknown_language_rejected() -> None:
    with pytest.raises(ValueError, match="'r' or 'python'"):
        sandbox.run("bash", "ls")


def test_output_is_clipped() -> None:
    clipped = sandbox._clip("x" * 20000)
    assert len(clipped) < 8200 and "chars cut" in clipped


# -- student files ---------------------------------------------------------------

def test_only_shared_files_are_readable(tmp_path: Path) -> None:
    hw = tmp_path / "hw" / "analysis.R"
    hw.parent.mkdir()
    hw.write_text(BUGGY_R)
    (hw.parent / "helpers.R").write_text("f <- function(x) x")
    (hw.parent / ".env").write_text("SECRET=1")
    (tmp_path / "other.R").write_text("x")
    with pytest.raises(ValueError, match="only read files you shared"):
        student_files.read(hw)
    student_files.allow(hw)
    out = student_files.read(hw)
    assert out["kind"] == "code" and "3 | if (avg = NA) {" in out["text"]
    assert student_files.read("helpers.R")["text"].startswith("1 | f <-")   # same folder, relative path
    with pytest.raises(ValueError, match="Hidden"):
        student_files.read(hw.parent / ".env")
    with pytest.raises(ValueError, match="only read files you shared"):
        student_files.read(tmp_path / "other.R")
    with pytest.raises(ValueError, match="only read files you shared"):
        student_files.read(PROJECT_ROOT / "config.yaml")


def test_reads_notebook_and_docx(tmp_path: Path) -> None:
    nb = {"cells": [{"cell_type": "code", "source": ["df = load()\n", "df.mean()"],
                     "outputs": [{"output_type": "error", "ename": "NameError", "evalue": "name 'load' is not defined"}]}]}
    (tmp_path / "lab.ipynb").write_text(json.dumps(nb))
    student_files.allow(tmp_path / "lab.ipynb")
    text = student_files.read(tmp_path / "lab.ipynb")["text"]
    assert "cell 1 [code]" in text and "NameError: name 'load' is not defined" in text

    from docx import Document

    doc = Document()
    doc.add_paragraph("Land shapes identity.")
    doc.add_paragraph("In this essay I argue that place is rhetorical.")
    doc.save(str(tmp_path / "essay.docx"))
    student_files.allow(tmp_path / "essay.docx")
    out = student_files.read(tmp_path / "essay.docx")
    assert out["kind"] == "draft" and out["words"] == 12 and "place is rhetorical" in out["text"]


def test_allow_rejects_missing_and_unsupported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="No such file"):
        student_files.allow(tmp_path / "nope.R")
    (tmp_path / "x.exe").write_text("")
    with pytest.raises(ValueError, match="Unsupported"):
        student_files.allow(tmp_path / "x.exe")


# -- feedback mode wiring --------------------------------------------------------

def test_feedback_mode_requires_approval_for_run_code_only() -> None:
    mode = get_mode("feedback")
    assert mode.needs_approval == ("run_code",)
    opts = SubscriptionBackend(CONFIG, mode).options()
    assert "mcp__cram__run_code" not in opts.allowed_tools          # goes through approval
    assert "mcp__cram__read_student_file" in opts.allowed_tools
    assert opts.tools == []
    assert "run_code" not in get_mode("quiz").tools and "run_code" not in get_mode("study").tools


@needs_sandbox
def test_run_code_tool_uses_student_folder(tmp_path: Path) -> None:
    (tmp_path / "grades.csv").write_text("score\n90\n80\n")
    (tmp_path / "hw.py").write_text("import csv")
    student_files.allow(tmp_path / "hw.py")
    out = json.loads(all_tools()["run_code"].run(
        {"language": "python", "code": "print(sum(int(r['score']) for r in __import__('csv').DictReader(open('grades.csv'))))"}))
    assert out["stdout"].strip() == "170" and out["exit_code"] == 0


def test_feedback_command_shares_file_and_sends_message(tmp_path: Path) -> None:
    hw = tmp_path / "my hw.R"
    hw.write_text(BUGGY_R)
    console = Console(record=True, width=120)
    repl = Repl(CONFIG, backend="api", console=console)
    sent: list[str] = []

    class Capture(ScriptedBackend):
        async def send(self, message: str, approve: Any):  # type: ignore[override]
            sent.append(message)
            async for e in super().send(message, approve):
                yield e

    async def go() -> None:
        repl.switch_mode = lambda name: _noop()          # keep our stub backend
        repl.backend = Capture([])
        await repl.handle(f'/feedback "{hw}" Lab 6')

    async def _noop() -> None: ...

    asyncio.run(go())
    assert student_files.allowed_files() == [hw.resolve()]
    assert sent and str(hw.resolve()) in sent[0] and "assignment: Lab 6" in sent[0]
