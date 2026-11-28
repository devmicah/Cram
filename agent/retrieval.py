"""Search over material chunks. BM25 today; embeddings can plug in via `Retriever`."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Protocol, Sequence

from agent.materials import Chunk

STOPWORDS = set("""
a an and are as at be been but by can do does for from has have how i if in into is it its of on or
so than that the their them then there these this those to was we were what when where which while
who why will with you your about also any each more most not only other our out over such very
""".split())


def stem(word: str) -> str:
    """Tiny plural stemmer: 'eigenvalues' -> 'eigenvalue', 'matrices' stays close enough."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS and len(w) > 1]


class Retriever(Protocol):
    """Anything that can rank chunks for a query. Swap in an embedding retriever later."""

    def search(self, query: str, k: int = 6, course: str | None = None) -> list[tuple[float, Chunk]]: ...


class BM25Retriever:
    """Classic Okapi BM25 over chunk text (plus file name and section label)."""

    def __init__(self, chunks: Sequence[Chunk], k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks = list(chunks)
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(f"{c.path} {c.label} {c.text}")) for c in self.chunks]
        self.lengths = [sum(tf.values()) for tf in self.tfs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0
        df: Counter[str] = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(self.chunks)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def search(self, query: str, k: int = 6, course: str | None = None) -> list[tuple[float, Chunk]]:
        terms = set(tokenize(query))
        scored = []
        for chunk, tf, dl in zip(self.chunks, self.tfs, self.lengths):
            if course and chunk.course != course:
                continue
            score = 0.0
            for t in terms:
                f = tf.get(t)
                if f:
                    score += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:k]


def make_retriever(chunks: Sequence[Chunk], kind: str = "bm25") -> Retriever:
    """Factory: the hook for adding an embeddings retriever later."""
    if kind == "bm25":
        return BM25Retriever(chunks)
    raise ValueError(f"Retriever '{kind}' isn't implemented yet (only 'bm25').")
