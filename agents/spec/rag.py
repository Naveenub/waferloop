"""Standards retrieval for the spec agent: BM25 over a local directory of standards excerpts.

The corpus is `*.md` / `*.txt` files you supply (WL_STANDARDS_DIR); nothing is bundled. Retrieved
text is untrusted data: the spec agent fences it and the reply still has to validate as a
`DesignSpec`, so a poisoned excerpt can change wording, never the schema or the approval gate.
The spec agent has no tools by design, so retrieval runs in-process, not through the MCP layer.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_TOKEN = re.compile(r"[a-z0-9_]+")
MAX_CHUNK = 800
MAX_FILE_BYTES = 1_000_000


@dataclass(frozen=True)
class Chunk:
    source: str
    text: str


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def _chunks(source: str, text: str) -> list[Chunk]:
    """Paragraphs, with oversize paragraphs split on line boundaries."""
    out: list[Chunk] = []
    for para in re.split(r"\n\s*\n", text):
        buf = ""
        for line in para.splitlines():
            if buf and len(buf) + len(line) + 1 > MAX_CHUNK:
                out.append(Chunk(source, buf))
                buf = ""
            buf = f"{buf}\n{line}" if buf else line[:MAX_CHUNK]
        if buf.strip():
            out.append(Chunk(source, buf))
    return out


class StandardsIndex:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks, self.k1, self.b = chunks, k1, b
        self._tf = [Counter(_tokens(c.text)) for c in chunks]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = (sum(self._len) / len(chunks)) if chunks else 0.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    @classmethod
    def from_dir(cls, path: str | Path) -> StandardsIndex:
        chunks: list[Chunk] = []
        for f in sorted(Path(path).rglob("*")):
            if f.suffix not in (".md", ".txt") or not f.is_file() or f.is_symlink():
                continue
            if f.stat().st_size > MAX_FILE_BYTES:
                continue
            chunks += _chunks(f.name, f.read_text(errors="replace"))
        return cls(chunks)

    @classmethod
    def from_env(cls) -> StandardsIndex | None:
        d = os.environ.get("WL_STANDARDS_DIR")
        return cls.from_dir(d) if d else None

    def search(self, query: str, k: int = 4) -> list[Chunk]:
        q = set(_tokens(query))
        scored: list[tuple[float, int]] = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            for t in q & tf.keys():
                norm = tf[t] + self.k1 * (1 - self.b + self.b * self._len[i] / self._avg)
                s += self._idf[t] * tf[t] * (self.k1 + 1) / norm
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda x: (-x[0], x[1]))  # ties: corpus order, so results are stable
+        return [self.chunks[i] for _, i in scored[:k]]
