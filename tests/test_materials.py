"""Extraction, chunking, BM25 search, and the materials tools (offline)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent.config import Config
from agent.materials import Chunk, Document, Library, Unit, chunk_unit
from agent.retrieval import BM25Retriever, make_retriever, tokenize
from agent.tools import materials as mt
from tests.fixtures.make_docs import build_materials


@pytest.fixture
def lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Library]:
    root = build_materials(tmp_path / "materials")
    library = Library(root, cache_dir=tmp_path / ".cache")
    mt.set_library(library)
    cfg = Config(model="m", course_aliases={"linalg": "Linear Algebra", "dm": "Data Mining"})
    monkeypatch.setattr(mt, "get_config", lambda: cfg)
    yield library
    mt.set_library(None)


def test_extracts_all_three_formats(lib: Library) -> None:
    docs = {d.path: d for d in lib.documents()}
    assert set(docs) == {"linalg/ch5-eigen.md", "dm/trees.pdf", "physics/waves.pptx", "syllabus.txt"}
    pdf = docs["dm/trees.pdf"]
    assert pdf.kind == "pdf" and [u.label for u in pdf.units] == ["p. 1", "p. 2", "p. 3"]
    assert "Gini index" in pdf.units[0].text
    slides = docs["physics/waves.pptx"]
    assert slides.units[0].label == "slide 1" and "Speaker notes: Harmonics" in slides.units[0].text
    notes = docs["linalg/ch5-eigen.md"]
    assert [u.label for u in notes.units] == ["§ Eigenvalues and eigenvectors", "§ Characteristic polynomial",
                                              "§ Diagonalization"]
    assert docs["syllabus.txt"].course == "general"


def test_disk_cache_reused(lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.documents()
    assert (tmp_path / ".cache" / "materials.json").exists()
    import agent.materials as m

    monkeypatch.setattr(m, "extract", lambda p: (_ for _ in ()).throw(AssertionError("re-extracted")))
    again = Library(lib.root, cache_dir=tmp_path / ".cache")
    assert len(again.documents()) == 4


def test_changed_file_is_reextracted(lib: Library) -> None:
    lib.documents()
    (lib.root / "linalg" / "ch5-eigen.md").write_text("# Determinants\n\nCofactor expansion along a row.")
    titles = [u.label for d in lib.documents() if d.path.startswith("linalg") for u in d.units]
    assert titles == ["§ Determinants"]


def test_chunking_respects_size_and_overlap() -> None:
    doc = Document("x.md", "general", "notes", ())
    text = "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(20))
    chunks = chunk_unit(doc, Unit("intro", text))
    assert len(chunks) > 3 and all(len(c.text) <= 1300 for c in chunks)
    assert all(c.label == "intro" for c in chunks)


def test_tokenize_and_stem() -> None:
    assert tokenize("The Eigenvalues of matrices") == ["eigenvalue", "matrice"]
    assert "analysis" in tokenize("data analysis")


def test_bm25_ranks_relevant_chunk_first() -> None:
    chunks = [Chunk("a.md", "x", "1", "pruning reduces overfitting in deep trees"),
              Chunk("b.md", "x", "1", "eigenvalues are roots of the characteristic polynomial"),
              Chunk("c.md", "y", "1", "the characteristic of sound is pitch")]
    r = BM25Retriever(chunks)
    assert r.search("characteristic polynomial eigenvalue")[0][1].path == "b.md"
    assert [c.path for _, c in r.search("characteristic", course="y")] == ["c.md"]
    assert r.search("photosynthesis") == []
    with pytest.raises(ValueError, match="isn't implemented"):
        make_retriever(chunks, "embeddings")


def test_search_tool_with_course_alias_and_citation(lib: Library) -> None:
    out = mt.search_materials("characteristic polynomial roots", course="Linear Algebra")
    top = out["results"][0]
    assert top["path"] == "linalg/ch5-eigen.md" and top["where"] == "§ Characteristic polynomial"
    out = mt.search_materials("overfitting pruning depth", course="dm")
    assert out["results"][0]["where"] == "p. 2"


def test_list_materials(lib: Library) -> None:
    files = mt.list_materials()["files"]
    assert files["dm"][0] == {"path": "dm/trees.pdf", "kind": "pdf", "pages": 3}
    assert files["physics"][0]["slides"] == 2
    assert mt.list_materials("english")["note"].startswith("No materials found")


def test_read_document_pages_and_limits(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    out = mt.read_document("dm/trees.pdf", pages="2-3")
    assert out["text"].startswith("[p. 2]") and "[p. 1]" not in out["text"]
    monkeypatch.setattr(mt, "READ_LIMIT", 120)
    out = mt.read_document("materials/dm/trees.pdf")
    assert "truncated" in out and "pages='" in out["truncated"]


def test_read_document_refuses_outside_paths(lib: Library) -> None:
    for bad in ("../../etc/passwd", "/etc/hosts", "../.env"):
        with pytest.raises(ValueError, match="Only files inside|No file"):
            mt.read_document(bad)


def test_unknown_course_lists_folders(lib: Library) -> None:
    with pytest.raises(ValueError, match="Folders: dm, english, linalg, physics"):
        mt.search_materials("x", course="organic chem")


def test_empty_library_hint(tmp_path: Path) -> None:
    mt.set_library(Library(tmp_path / "nothing"))
    assert "No materials found" in mt.search_materials("anything")["note"]
    mt.set_library(None)
