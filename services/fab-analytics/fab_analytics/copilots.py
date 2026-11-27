"""Yield-copilot (loss attribution with uncertainty) and SOP-copilot (cited retrieval, refuses).

Both are deterministic tool layers; an LLM may phrase their output but cannot change the numbers
or invent a citation. `SopIndex` (TF-IDF) is the offline default; `sop_qdrant.QdrantSopIndex`
(Qdrant + bge-m3) satisfies the same `SopRetriever` protocol.
"""

import re
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer


@dataclass(frozen=True)
class LossItem:
    factor: str
    level: str
    n: int
    mean_yield: float
    loss_pts: float  # wafer-weighted yield points lost vs the rest
    ci_low: float
    ci_high: float


def attribute_yield_loss(
    df: pd.DataFrame,
    yield_col: str,
    factors: list[str],
    min_n: int = 5,
    n_boot: int = 500,
    seed: int = 0,
) -> list[LossItem]:
    """loss = (mean_yield_rest - mean_yield_level) * n_level / N, with a bootstrap 95% CI."""
    rng = np.random.default_rng(seed)
    y = df[yield_col].to_numpy(dtype=float)
    n_tot = len(y)
    items: list[LossItem] = []
    for f in factors:
        codes = df[f].astype(str).to_numpy()
        for lvl in np.unique(codes):
            mask = codes == lvl
            n = int(mask.sum())
            if n < min_n or n == n_tot:
                continue

            def loss(ix: np.ndarray, lvl=lvl, codes=codes) -> float:
                m = codes[ix] == lvl
                if not m.any() or m.all():
                    return 0.0
                return float((y[ix][~m].mean() - y[ix][m].mean()) * m.sum() / len(ix))

            point = loss(np.arange(n_tot))
            boots = [loss(rng.integers(0, n_tot, n_tot)) for _ in range(n_boot)]
            lo, hi = np.percentile(boots, [2.5, 97.5])
            items.append(
                LossItem(f, str(lvl), n, float(y[mask].mean()), point, float(lo), float(hi))
            )
    items.sort(key=lambda i: i.loss_pts, reverse=True)
    return items


@dataclass(frozen=True)
class Citation:
    doc_id: str
    section: str
    score: float
    text: str


@dataclass(frozen=True)
class SopAnswer:
    refused: bool
    citations: list[Citation]
    text: str


class SopRetriever(Protocol):
    def answer(self, question: str, k: int = 2) -> SopAnswer: ...


def chunk_markdown(doc_id: str, md: str) -> list[tuple[str, str, str]]:
    """Split by '#' headings into (doc_id, section, body)."""
    parts = re.split(r"^#+\s*(.+)$", md, flags=re.M)
    return [
        (doc_id, parts[i].strip(), parts[i + 1].strip())
        for i in range(1, len(parts) - 1, 2)
        if parts[i + 1].strip()
    ]


class SopIndex:
    def __init__(self, chunks: list[tuple[str, str, str]], min_score: float = 0.15):
        if not chunks:
            raise ValueError("no SOP chunks")
        self.chunks, self.min_score = chunks, min_score
        self.vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), sublinear_tf=True)
        self.mat = self.vec.fit_transform(f"{s} {b}" for _, s, b in chunks)

    def answer(self, question: str, k: int = 2) -> SopAnswer:
        sims = (self.mat @ self.vec.transform([question]).T).toarray().ravel()
        order = np.argsort(sims)[::-1][:k]
        cites = [
            Citation(self.chunks[i][0], self.chunks[i][1], float(sims[i]), self.chunks[i][2])
            for i in order
            if sims[i] >= self.min_score
        ]
        if not cites:
            return SopAnswer(True, [], "No SOP source found for this question.")
        return SopAnswer(False, cites, cites[0].text)
