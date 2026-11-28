"""Tools for feedback mode: read the student's work, and run their code in the sandbox."""

from __future__ import annotations

from typing import Any

from agent import sandbox, student_files
from agent.tools.base import Tool

RUN_TIMEOUT = 20.0


def read_student_file(path: str) -> dict[str, Any]:
    """The student's own file (code is line-numbered)."""
    return student_files.read(path)


def run_code(language: str, code: str) -> dict[str, Any]:
    """Run R/Python in the sandbox (no network, temp-only writes, timeout)."""
    files = student_files.allowed_files()
    try:
        result = sandbox.run(language, code, timeout=RUN_TIMEOUT, student_dir=files[-1].parent if files else None)
    except sandbox.SandboxUnavailable as e:
        raise ValueError(str(e)) from None
    out = result.to_dict()
    if result.timed_out:
        out["note"] = f"Stopped after {RUN_TIMEOUT:g}s (infinite loop, or waiting for input?)."
    return out


TOOLS = [
    Tool("read_student_file",
         "Read a file the student wrote and shared for feedback (code is shown with line numbers). Also "
         "reads other files in the same folder, like a sourced script or a CSV the code loads.",
         {"type": "object", "properties": {
             "path": {"type": "string", "description": "Path the student gave, or a file name in the same folder."}},
          "required": ["path"], "additionalProperties": False},
         read_student_file),
    Tool("run_code",
         "Run R or Python to REPRODUCE AN ERROR in the student's own code or check what a line does. "
         "Sandboxed: no network, can't write outside a temp folder, 20s timeout. The student's folder is the "
         "working directory (read-only), so their data files load. The student approves each run. Don't use "
         "this to produce a working solution for them.",
         {"type": "object", "properties": {
             "language": {"type": "string", "enum": ["r", "python"]},
             "code": {"type": "string", "description": "The student's code, or a minimal snippet of it."}},
          "required": ["language", "code"], "additionalProperties": False},
         run_code),
]
