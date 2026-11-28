"""Tools over the local materials/ folder: list, search, read."""

from __future__ import annotations

from typing import Any

from agent.config import PROJECT_ROOT, get_config
from agent.materials import Library
from agent.retrieval import Retriever, make_retriever
from agent.tools.base import Tool

READ_LIMIT = 15000
_library: Library | None = None
_retriever: tuple[tuple | None, Retriever] | None = None


def set_library(lib: Library | None) -> None:
    """Swap the library (tests/evals)."""
    global _library, _retriever
    _library, _retriever = lib, None


def library() -> Library:
    global _library
    if _library is None:
        _library = Library(get_config().materials_path, cache_dir=PROJECT_ROOT / ".cache")
    return _library


def retriever() -> Retriever:
    """BM25 index, rebuilt only when files change."""
    global _retriever
    lib = library()
    lib.documents()  # refresh fingerprint
    if _retriever is None or _retriever[0] != lib._fingerprint:
        _retriever = (lib._fingerprint, make_retriever(lib.chunks()))
    return _retriever[1]


def course_folder(course: str | None) -> str | None:
    """Map 'linalg', 'Linear Algebra', or 'MATH 2400' to a materials folder name."""
    if not course:
        return None
    lib, key = library(), course.strip().lower()
    folders = lib.courses() + (["general"] if any("/" not in d.path for d in lib.documents()) else [])
    for f in folders:
        if f.lower() == key:
            return f
    for alias, target in get_config().course_aliases.items():
        if key in target.lower() or target.lower() in key:
            if alias in folders:
                return alias
    hits = [f for f in folders if key in f.lower()]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(f"No materials folder for '{course}'. Folders: {', '.join(folders) or '(none yet)'}")


def _empty_hint() -> str:
    folders = library().courses()
    where = ", ".join(f"materials/{f}/" for f in folders) or "materials/<course>/"
    return (f"No materials found. Ask the student to put notes, slides, or readings (PDF, PPTX, MD, TXT) in "
            f"{where}. Until then you can explain from general knowledge, but say it isn't from their materials.")


def list_materials(course: str | None = None) -> dict[str, Any]:
    """Files per course with page/slide/section counts."""
    folder = course_folder(course)
    docs = [d for d in library().documents() if folder is None or d.course == folder]
    if not docs:
        return {"files": {}, "note": _empty_hint()}
    by_course: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        unit = {"pdf": "pages", "slides": "slides"}.get(d.kind, "sections")
        entry: dict[str, Any] = {"path": d.path, "kind": d.kind, unit: len(d.units)}
        if d.error:
            entry["error"] = d.error
        elif d.units and not any(u.text for u in d.units):
            entry["warning"] = "no extractable text (scanned PDF?)"
        by_course.setdefault(d.course, []).append(entry)
    return {"files": by_course}


def search_materials(query: str, course: str | None = None, k: int = 6) -> dict[str, Any]:
    """Top matching passages with file and page/slide/section."""
    if not library().documents():
        return {"results": [], "note": _empty_hint()}
    folder = course_folder(course)
    hits = retriever().search(query, k=max(1, min(int(k), 12)), course=folder)
    if not hits:
        return {"results": [], "note": "No matching passages. Try other keywords or list_materials."}
    return {"results": [
        {"path": c.path, "where": c.label, "score": round(s, 2), "text": c.text[:900]} for s, c in hits
    ]}


def _parse_range(spec: str, n: int) -> list[int]:
    """'3', '3-7', '1,4-5' -> 0-based indices."""
    out: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        out.extend(range(max(lo, 1) - 1, min(hi, n)))
    return out


def read_document(path: str, pages: str | None = None) -> dict[str, Any]:
    """Text of a file in materials/, optionally only some pages/slides/sections."""
    doc = library().get(path)
    if doc.error:
        raise ValueError(f"Couldn't read {doc.path}: {doc.error}")
    idx = _parse_range(pages, len(doc.units)) if pages else list(range(len(doc.units)))
    parts, used, last = [], 0, None
    for i in idx:
        u = doc.units[i]
        block = f"[{u.label}]\n{u.text}"
        if used + len(block) > READ_LIMIT and parts:
            break
        parts.append(block[:READ_LIMIT])
        used += len(block)
        last = i
    result: dict[str, Any] = {"path": doc.path, "kind": doc.kind, "total_units": len(doc.units),
                              "text": "\n\n".join(parts)}
    if last is not None and idx and last != idx[-1]:
        result["truncated"] = f"Stopped after unit {last + 1}. Call again with pages='{last + 2}-{idx[-1] + 1}'."
    return result


_COURSE = {"type": "string", "description": "Course folder or alias (e.g. 'linalg'), or part of the course name."}

TOOLS = [
    Tool("list_materials",
         "List the student's local course files (notes, slides, readings) by course, with page/slide counts.",
         {"type": "object", "properties": {"course": _COURSE}, "required": [], "additionalProperties": False},
         list_materials),
    Tool("search_materials",
         "Keyword (BM25) search over the student's materials. Returns the best passages with file and "
         "page/slide/section so you can cite them. Use specific terms; search more than once if needed.",
         {"type": "object", "properties": {
             "query": {"type": "string", "description": "Keywords, e.g. 'eigenvalue characteristic polynomial'."},
             "course": _COURSE,
             "k": {"type": "integer", "description": "Number of passages (1-12, default 6)."}},
          "required": ["query"], "additionalProperties": False},
         search_materials),
    Tool("read_document",
         "Read the text of one file from materials/. For long files pass pages (e.g. '12-18'; slides and "
         "Markdown sections are numbered the same way). Output is capped at ~15k characters per call.",
         {"type": "object", "properties": {
             "path": {"type": "string", "description": "Path relative to materials/, e.g. 'linalg/ch5.pdf'."},
             "pages": {"type": "string", "description": "Optional range like '3', '3-7', or '1,4-6'."}},
          "required": ["path"], "additionalProperties": False},
         read_document),
]
