"""Read the student's own work (code or drafts) for feedback.

Only files the student explicitly handed over (via /feedback or `cram feedback`)
can be read, plus other non-hidden files in the same folder (e.g. a sourced
helper script or a data file). Nothing else on disk is reachable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_CHARS = 60000
CODE = {".r", ".rmd", ".qmd", ".py", ".sql", ".jl"}
TEXT = {".md", ".txt", ".tex", ".csv"}
SUPPORTED = CODE | TEXT | {".ipynb", ".docx", ".pdf"}

_allowed: list[Path] = []


def allow(path: str | Path) -> Path:
    """Register a file the student gave us. Returns its resolved path."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise ValueError(f"No such file: {path}")
    if p.suffix.lower() not in SUPPORTED:
        raise ValueError(f"Unsupported file type '{p.suffix}'. Supported: {', '.join(sorted(SUPPORTED))}")
    if p not in _allowed:
        _allowed.append(p)
    return p


def clear() -> None:
    _allowed.clear()


def allowed_files() -> list[Path]:
    return list(_allowed)


def check(path: str | Path) -> Path:
    """Resolve `path` and make sure it's a registered file or a sibling of one."""
    p = Path(path).expanduser()
    if not p.is_absolute() and _allowed:
        p = _allowed[-1].parent / p  # relative to the file under review
    p = p.resolve()
    if p.name.startswith("."):
        raise ValueError("Hidden files can't be read.")
    if p in _allowed or any(p.parent == a.parent for a in _allowed):
        if not p.is_file():
            raise ValueError(f"No such file: {path}")
        return p
    raise ValueError("I can only read files you shared with /feedback <file> (or files in the same folder). "
                     "Ask the student to run /feedback with the path.")


def _numbered(text: str) -> str:
    lines = text.splitlines()
    width = len(str(len(lines)))
    return "\n".join(f"{i:>{width}} | {line}" for i, line in enumerate(lines, 1))


def _notebook(p: Path) -> str:
    nb = json.loads(p.read_text())
    parts = []
    for i, cell in enumerate(nb.get("cells", []), 1):
        src = "".join(cell.get("source", []))
        parts.append(f"# ---- cell {i} [{cell.get('cell_type')}] ----\n{src}")
        for out in cell.get("outputs", []):
            if out.get("output_type") == "error":
                parts.append(f"# [error output] {out.get('ename')}: {out.get('evalue')}")
            elif "text" in out:
                parts.append("# [output] " + "".join(out["text"])[:500])
    return "\n".join(parts)


def _docx(p: Path) -> str:
    from docx import Document

    return "\n\n".join(par.text for par in Document(str(p)).paragraphs if par.text.strip())


def _pdf(p: Path) -> str:
    from pypdf import PdfReader

    return "\n\n".join(f"[p. {i}]\n{pg.extract_text() or ''}" for i, pg in enumerate(PdfReader(str(p)).pages, 1))


def read(path: str | Path) -> dict[str, Any]:
    """Return the file's text. Code gets line numbers so feedback can point at lines."""
    p = check(path)
    ext = p.suffix.lower()
    if ext == ".ipynb":
        kind, text = "notebook", _notebook(p)
    elif ext == ".docx":
        kind, text = "draft", _docx(p)
    elif ext == ".pdf":
        kind, text = "draft", _pdf(p)
    elif ext in CODE:
        kind, text = "code", p.read_text(errors="replace")
    else:
        kind, text = ("data" if ext == ".csv" else "draft"), p.read_text(errors="replace")
    words = len(text.split())
    body = _numbered(text) if kind in ("code", "notebook") else text
    out: dict[str, Any] = {"path": str(p), "kind": kind, "words": words, "text": body[:MAX_CHARS]}
    if len(body) > MAX_CHARS:
        out["truncated"] = f"Showing the first {MAX_CHARS} characters of {len(body)}."
    return out
