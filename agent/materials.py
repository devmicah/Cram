"""Local course materials: text extraction, chunking, and an on-disk extraction cache.

Layout: materials/<course>/<any subfolders>/<file>. The first folder is the
course (use your config aliases: dm, linalg, ...). Files directly in
materials/ belong to "general".
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

SUPPORTED = {".pdf", ".pptx", ".md", ".markdown", ".txt"}
CHUNK_CHARS = 1000
CHUNK_OVERLAP = 150
CACHE_VERSION = 1


@dataclass(frozen=True)
class Unit:
    """A page, slide, or Markdown section."""

    label: str
    text: str


@dataclass(frozen=True)
class Document:
    path: str            # relative to materials/, posix style
    course: str
    kind: str            # pdf | slides | notes
    units: tuple[Unit, ...]
    error: str | None = None


@dataclass(frozen=True)
class Chunk:
    """A searchable piece of a unit."""

    path: str
    course: str
    label: str
    text: str


# -- extraction ----------------------------------------------------------------

def _clean(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_pdf(path: Path) -> list[Unit]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return [Unit(f"p. {i}", _clean(page.extract_text() or "")) for i, page in enumerate(reader.pages, 1)]


def extract_pptx(path: Path) -> list[Unit]:
    from pptx import Presentation

    units = []
    for i, slide in enumerate(Presentation(str(path)).slides, 1):
        parts = [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            parts.append("Speaker notes: " + slide.notes_slide.notes_text_frame.text)
        units.append(Unit(f"slide {i}", _clean("\n".join(parts))))
    return units


def extract_text(path: Path) -> list[Unit]:
    """Split Markdown/plain text at headings; long heading-less text is split into parts."""
    raw = path.read_text(errors="replace")
    sections = re.split(r"(?m)^(?=#{1,6}\s)", raw)
    units = []
    for sec in sections:
        if not sec.strip():
            continue
        m = re.match(r"#{1,6}\s+(.+)", sec)
        units.append(Unit(f"§ {m.group(1).strip()}" if m else "intro", _clean(sec)))
    if len(units) == 1 and len(units[0].text) > 6000:
        text = units[0].text
        units = [Unit(f"part {i + 1}", text[s:s + 4000]) for i, s in enumerate(range(0, len(text), 4000))]
    return units


EXTRACTORS = {".pdf": ("pdf", extract_pdf), ".pptx": ("slides", extract_pptx)}


def extract(path: Path) -> tuple[str, list[Unit]]:
    """Return (kind, units) for a supported file."""
    kind, fn = EXTRACTORS.get(path.suffix.lower(), ("notes", extract_text))
    return kind, fn(path)


# -- chunking ------------------------------------------------------------------

def chunk_unit(doc: Document, unit: Unit) -> list[Chunk]:
    """Split a unit into ~CHUNK_CHARS pieces on paragraph boundaries, with a little overlap."""
    if not unit.text:
        return []
    paras = [p for p in re.split(r"\n\s*\n", unit.text) if p.strip()]
    chunks, buf = [], ""
    for p in paras:
        while len(p) > CHUNK_CHARS:  # very long paragraph: hard split
            head, p = p[:CHUNK_CHARS], p[CHUNK_CHARS - CHUNK_OVERLAP:]
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(head)
        if buf and len(buf) + len(p) + 2 > CHUNK_CHARS:
            chunks.append(buf)
            buf = buf[-CHUNK_OVERLAP:] + "\n\n" + p
        else:
            buf = f"{buf}\n\n{p}" if buf else p
    if buf:
        chunks.append(buf)
    return [Chunk(doc.path, doc.course, unit.label, c.strip()) for c in chunks]


# -- library -------------------------------------------------------------------

class Library:
    """All materials under `root`, re-extracted only when a file changes."""

    def __init__(self, root: Path, cache_dir: Path | None = None) -> None:
        self.root = root
        self.cache_file = cache_dir / "materials.json" if cache_dir else None
        self._fingerprint: tuple | None = None
        self._docs: list[Document] = []
        self._disk: dict[str, dict] = self._load_disk_cache()

    def files(self) -> list[Path]:
        if not self.root.exists():
            return []
        return sorted(p for p in self.root.rglob("*")
                      if p.is_file() and p.suffix.lower() in SUPPORTED
                      and not any(part.startswith(".") for part in p.relative_to(self.root).parts))

    def courses(self) -> list[str]:
        """Course folders (even empty ones)."""
        if not self.root.exists():
            return []
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and not p.name.startswith("."))

    def documents(self) -> list[Document]:
        files = self.files()
        fp = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
        if fp != self._fingerprint:
            self._docs = [self._load(f) for f in files]
            self._fingerprint = fp
            self._save_disk_cache()
        return self._docs

    def chunks(self) -> list[Chunk]:
        return [c for d in self.documents() for u in d.units for c in chunk_unit(d, u)]

    def get(self, rel: str) -> Document:
        path = self.resolve(rel)
        rel_posix = path.relative_to(self.root.resolve()).as_posix()
        for d in self.documents():
            if d.path == rel_posix:
                return d
        raise ValueError(f"'{rel}' isn't a supported file ({', '.join(sorted(SUPPORTED))}).")

    def resolve(self, rel: str) -> Path:
        """Resolve a path inside materials/. Anything outside is refused."""
        root = self.root.resolve()
        rel = rel.strip().removeprefix("materials/")
        path = (root / rel).resolve()
        if root != path and root not in path.parents:
            raise ValueError("Only files inside the materials/ folder can be read.")
        if not path.is_file():
            raise ValueError(f"No file '{rel}' in materials/. Use list_materials to see what's there.")
        return path

    # -- internals ---------------------------------------------------------

    def _load(self, f: Path) -> Document:
        rel = f.relative_to(self.root).as_posix()
        course = rel.split("/", 1)[0] if "/" in rel else "general"
        st = f.stat()
        key = f"{rel}|{st.st_mtime_ns}|{st.st_size}"
        cached = self._disk.get(key)
        if cached:
            return Document(rel, course, cached["kind"], tuple(Unit(**u) for u in cached["units"]))
        try:
            kind, units = extract(f)
        except Exception as e:  # corrupt/encrypted files shouldn't break search
            return Document(rel, course, f.suffix.lstrip("."), (), error=f"{type(e).__name__}: {e}")
        self._disk[key] = {"kind": kind, "units": [asdict(u) for u in units]}
        return Document(rel, course, kind, tuple(units))

    def _load_disk_cache(self) -> dict[str, dict]:
        if not self.cache_file or not self.cache_file.exists():
            return {}
        try:
            data = json.loads(self.cache_file.read_text())
            return data["entries"] if data.get("version") == CACHE_VERSION else {}
        except (ValueError, KeyError):
            return {}

    def _save_disk_cache(self) -> None:
        if not self.cache_file:
            return
        live = {f"{d.path}|" for d in self._docs}
        entries = {k: v for k, v in self._disk.items() if any(k.startswith(p) for p in live)}
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps({"version": CACHE_VERSION, "entries": entries}))
