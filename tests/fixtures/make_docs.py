"""Build small sample materials (PDF, PPTX, Markdown) for tests and evals."""

from __future__ import annotations

from pathlib import Path


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of text per page (no dependencies)."""
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {n} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{off:010d} 00000 n \n" for off in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def make_pptx(path: Path, slides: list[tuple[str, str, str]]) -> None:
    """slides: (title, body, speaker notes)."""
    from pptx import Presentation

    prs = Presentation()
    for title, body, notes in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
    prs.save(str(path))


LINALG_NOTES = """# Eigenvalues and eigenvectors

An eigenvector of a square matrix A is a nonzero vector v with Av = λv. The scalar λ is the eigenvalue.

# Characteristic polynomial

Eigenvalues are the roots of the characteristic polynomial det(A - λI) = 0.
The algebraic multiplicity of λ is its multiplicity as a root.

# Diagonalization

A is diagonalizable when it has n linearly independent eigenvectors: A = PDP^-1.
The geometric multiplicity is the dimension of the eigenspace.
"""

DM_PDF_PAGES = [
    "Decision trees split data using impurity measures such as Gini index and entropy.",
    "Overfitting happens when a tree is too deep. Pruning and max depth reduce variance.",
    "Random forests average many trees trained on bootstrap samples (bagging).",
]

PHYSICS_SLIDES = [
    ("Standing waves", "Nodes do not move. Antinodes have maximum amplitude.", "Harmonics are integer multiples."),
    ("Resonance", "A system driven at its natural frequency vibrates with large amplitude.", ""),
]


def build_materials(root: Path) -> Path:
    """Create materials/{linalg,dm,physics}/ with one notes, PDF, and slides file. Returns root."""
    (root / "linalg").mkdir(parents=True, exist_ok=True)
    (root / "dm").mkdir(exist_ok=True)
    (root / "physics").mkdir(exist_ok=True)
    (root / "english").mkdir(exist_ok=True)  # empty course folder
    (root / "linalg" / "ch5-eigen.md").write_text(LINALG_NOTES)
    (root / "dm" / "trees.pdf").write_bytes(make_pdf(DM_PDF_PAGES))
    make_pptx(root / "physics" / "waves.pptx", PHYSICS_SLIDES)
    (root / "syllabus.txt").write_text("General syllabus: office hours are Tuesdays.")
    return root
