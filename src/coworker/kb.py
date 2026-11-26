"""The researcher's tool: keyword search (BM25) over the policy and notes library.

Each paragraph is a chunk with a stable id (kb:<doc>#<n>). A chunk that tries to
instruct an AI is flagged and withheld: the writer sees that it exists, never its text.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from importlib import resources

from .security import injection_heuristic

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "for",
    "on",
    "is",
    "are",
    "be",
    "by",
    "with",
    "what",
    "do",
    "does",
    "our",
    "we",
    "it",
    "at",
    "as",
    "that",
    "this",
}


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in _STOP:
            continue
        if len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.append(w)
    return out


@dataclass(frozen=True)
class Chunk:
    id: str
    doc: str
    heading: str
    text: str
    flagged: bool


def load_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    folder = resources.files("coworker").joinpath("data", "kb")
    for entry in sorted(folder.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".md"):
            continue
        doc = entry.name[:-3]
        heading, n = doc, 0
        for block in re.split(r"\n\s*\n", entry.read_text()):
            block = block.strip()
            if not block:
                continue
            if block.startswith("#"):
                heading = block.lstrip("#").strip()
                continue
            n += 1
            chunks.append(Chunk(f"kb:{doc}#{n}", doc, heading, block, injection_heuristic(block)))
    return chunks


class KnowledgeBase:
    def __init__(self, chunks: list[Chunk] | None = None, k1: float = 1.4, b: float = 0.75):
        self.chunks = chunks or load_chunks()
        self.by_id = {c.id: c for c in self.chunks}
        self._docs = [tokens(f"{c.heading} {c.text}") for c in self.chunks]
        self._tf = [Counter(d) for d in self._docs]
        self._avg = sum(len(d) for d in self._docs) / max(len(self._docs), 1)
        df: Counter[str] = Counter()
        for d in self._docs:
            df.update(set(d))
        n = len(self._docs)
        self._idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 4, min_score: float = 1.0) -> list[tuple[Chunk, float]]:
        q = tokens(query)
        scored = []
        for i, tf in enumerate(self._tf):
            dl = len(self._docs[i])
            s = 0.0
            for t in q:
                if t in tf:
                    s += self._idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * dl / self._avg))
            if s >= min_score:
                scored.append((self.chunks[i], round(s, 3)))
        scored.sort(key=lambda x: (-x[1], x[0].id))
        return scored[:k]
