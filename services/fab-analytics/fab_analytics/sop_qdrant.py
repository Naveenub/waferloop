"""SOP retrieval on Qdrant + bge-m3. Same `answer()` contract as `copilots.SopIndex`.

One collection per tenant (`<prefix>_<tenant>`), never shared. Point ids are uuid5(doc, section),
so re-ingesting a document is idempotent and `replace_doc` removes sections that no longer exist.

Refusal gate: the best dense cosine score must reach `min_score`, otherwise the answer is a refusal
with no citations. `UNCALIBRATED_MIN_SCORE` (0.35) is a starting point, not a measured value:
calibrate it on your own SOP questions (answerable and unanswerable) with
`python -m eval.sop_calibrate --out sop_calibration.json` and load the result through
`load_calibrated_min_score`. An optional reranker only reorders hits that already passed the gate;
it never rescues a refusal.

Embedders: `Bgem3Embedder` (sentence-transformers, extra `vec`; point `model` at a local directory
for air-gapped installs) and `HashEmbedder` (offline lexical baseline for tests and smoke runs).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Protocol
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from fab_analytics.copilots import Citation, SopAnswer, chunk_markdown

DEFAULT_URL = "http://qdrant.wl-data:6333"
UNCALIBRATED_MIN_SCORE = 0.35  # a guess: only a calibration run on the tenant's SOPs replaces it
_TENANT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray:
        """(n, dim) float32, L2-normalised rows."""
        ...


class Reranker(Protocol):
    def score(self, question: str, texts: list[str]) -> list[float]: ...


class HashEmbedder:
    """Signed feature hashing of word unigrams + bigrams. Lexical only; deterministic; no model."""

    _STOP = frozenset(
        "a an and are as at be by for from how in is it of on or the to what when with".split()
    )

    def __init__(self, dim: int = 768):
        self.dim = dim

    def _tokens(self, text: str) -> list[str]:
        w = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in self._STOP]
        return w + [f"{a}_{b}" for a, b in zip(w, w[1:], strict=False)]

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok, n in Counter(self._tokens(t)).items():
                h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
                out[i, h % self.dim] += (1 if (h >> 63) & 1 else -1) * (1 + math.log(n))
            norm = np.linalg.norm(out[i])
            if norm:
                out[i] /= norm
        return out


class Bgem3Embedder:
    dim = 1024

    def __init__(self, model: str = "BAAI/bge-m3", device: str = "cpu"):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:  # pragma: no cover
            raise ImportError("Bgem3Embedder needs the `vec` extra (sentence-transformers)") from e
        self._m = SentenceTransformer(model, device=device)

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self._m.encode(texts, normalize_embeddings=True), dtype=np.float32)


class BgeReranker:
    def __init__(self, model: str = "BAAI/bge-reranker-v2-m3", device: str = "cpu"):
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as e:  # pragma: no cover
            raise ImportError("BgeReranker needs the `vec` extra (sentence-transformers)") from e
        self._m = CrossEncoder(model, device=device)

    def score(self, question: str, texts: list[str]) -> list[float]:
        return [float(s) for s in self._m.predict([(question, t) for t in texts])]


def load_calibrated_min_score(path: str | Path, model: str) -> float:
    """`min_score` from a record written by `eval.sop_calibrate --out`.

    Refuses a record measured on too few questions or with a different embedder model: a cosine
    threshold does not transfer between models, so a mismatch must fail rather than quietly gate.
    """
    rec = json.loads(Path(path).read_text())
    if not rec.get("enough_data"):
        raise ValueError(f"{path}: calibrated on too few questions; do not trust it")
    if rec.get("model") != model:
        raise ValueError(f"{path} was measured with {rec.get('model')!r}, not {model!r}")
    return float(rec["min_score"])


def connect(url: str | None = None) -> Any:
    """QdrantClient from `url`, WL_QDRANT_URL, or the in-cluster default. ':memory:' for tests."""
    from qdrant_client import QdrantClient

    target = url or os.environ.get("WL_QDRANT_URL", DEFAULT_URL)
    if target == ":memory:":
        return QdrantClient(location=":memory:")
    # A tenant JWT (or the instance key) when the server runs with service.api_key.
    return QdrantClient(url=target, api_key=os.environ.get("WL_QDRANT_API_KEY") or None)


def _point_id(doc_id: str, section: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"wl-sop:{doc_id}#{section}"))


class QdrantSopIndex:
    def __init__(
        self,
        client: Any,
        embedder: Embedder,
        tenant_id: str,
        reranker: Reranker | None = None,
        min_score: float = UNCALIBRATED_MIN_SCORE,
        prefix: str = "sop",
        candidates: int = 8,
    ):
        if not _TENANT.match(tenant_id):
            raise ValueError("tenant_id must match [A-Za-z0-9_-]{1,64}")
        from qdrant_client.models import Distance, VectorParams

        self.client, self.embedder, self.reranker = client, embedder, reranker
        self.min_score, self.candidates = min_score, candidates
        self.collection = f"{prefix}_{tenant_id}"
        if client.collection_exists(self.collection):
            have = client.get_collection(self.collection).config.params.vectors.size
            if have != embedder.dim:
                raise ValueError(
                    f"{self.collection} holds {have}-d vectors but the embedder is "
                    f"{embedder.dim}-d; re-index into a new collection"
                )
        else:
            client.create_collection(
                self.collection,
                vectors_config=VectorParams(size=embedder.dim, distance=Distance.COSINE),
            )

    # ---- ingest
    def upsert(self, chunks: list[tuple[str, str, str]]) -> int:
        """chunks: (doc_id, section, body), as produced by `copilots.chunk_markdown`."""
        from qdrant_client.models import PointStruct

        if not chunks:
            return 0
        vecs = self.embedder.embed([f"{s}\n{b}" for _, s, b in chunks])
        self.client.upsert(
            self.collection,
            points=[
                PointStruct(
                    id=_point_id(d, s),
                    vector=v.tolist(),
                    payload={"doc_id": d, "section": s, "text": b},
                )
                for (d, s, b), v in zip(chunks, vecs, strict=True)
            ],
            wait=True,
        )
        return len(chunks)

    def delete_doc(self, doc_id: str) -> None:
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

        self.client.delete(
            self.collection,
            points_selector=FilterSelector(
                filter=Filter(must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))])
            ),
            wait=True,
        )

    def replace_doc(self, doc_id: str, markdown: str) -> int:
        """Re-ingest a document so removed sections do not linger as stale answers."""
        self.delete_doc(doc_id)
        return self.upsert(chunk_markdown(doc_id, markdown))

    def count(self) -> int:
        return int(self.client.count(self.collection, exact=True).count)

    # ---- query
    def best_hit(self, question: str) -> tuple[float, str | None]:
        """(top dense cosine score, its doc_id), before the refusal gate. For calibration."""
        if not question.strip() or self.count() == 0:
            return 0.0, None
        qv = self.embedder.embed([question])[0].tolist()
        hits = self.client.query_points(
            self.collection, query=qv, limit=1, with_payload=True
        ).points
        return (float(hits[0].score), hits[0].payload["doc_id"]) if hits else (0.0, None)

    def best_score(self, question: str) -> float:
        return self.best_hit(question)[0]

    def answer(self, question: str, k: int = 2) -> SopAnswer:
        refusal = SopAnswer(True, [], "No SOP source found for this question.")
        if not question.strip() or self.count() == 0:
            return refusal
        qv = self.embedder.embed([question])[0].tolist()
        hits = self.client.query_points(
            self.collection, query=qv, limit=max(self.candidates, k), with_payload=True
        ).points
        hits = [h for h in hits if h.score >= self.min_score]
        if not hits:
            return refusal
        if self.reranker is not None and len(hits) > 1:
            order = self.reranker.score(question, [h.payload["text"] for h in hits])
            hits = [h for _, h in sorted(zip(order, hits, strict=True), key=lambda t: -t[0])]
        cites = [
            Citation(h.payload["doc_id"], h.payload["section"], float(h.score), h.payload["text"])
            for h in hits[:k]
        ]
        return SopAnswer(False, cites, cites[0].text)
