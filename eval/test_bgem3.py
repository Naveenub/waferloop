"""`Bgem3Embedder` (fab_analytics.sop_qdrant): wrapper contract, plus a live run on the real model.

The contract tests replace `sentence_transformers` with a stub, so they run in CI without the model
and pin what the wrapper itself does: constructor arguments, `normalize_embeddings=True`, float32
output, row order, the `vec` extra in the ImportError, and that the 1024-d `dim` fits a Qdrant
collection end to end. They cannot say anything about the model's vectors.

The live test is skipped unless WL_BGEM3_MODEL is set, because the model download is blocked in the
CI/dev sandbox:

    WL_BGEM3_MODEL=/models/bge-m3 make bgem3-live   (BAAI/bge-m3 where huggingface.co is reachable)
    WL_BGEM3_DEVICE=cuda                            optional, default cpu

It checks the real output width against `Bgem3Embedder.dim`, unit norm, batch invariance and a
relevant-vs-irrelevant ordering, then scores the seed SOP set in `eval/sop_calibration/`. It prints
a `BGEM3-LIVE {...}` line before asserting; paste that line into docs/phase-3-checklist.md.
"""

import hashlib
import json
import os
import statistics
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from fab_analytics.copilots import chunk_markdown
from fab_analytics.sop_qdrant import Bgem3Embedder, QdrantSopIndex, connect

from eval.sop_calibrate import choose_threshold, load_questions

SEED = Path(__file__).parent / "sop_calibration"
LIVE_MODEL = os.environ.get("WL_BGEM3_MODEL")


class _StubSentenceTransformer:
    """Deterministic 1024-d vectors per text. Returns float64 and unnormalised unless asked, so the
    wrapper's `normalize_embeddings=True` and its float32 cast are both observable."""

    def __init__(self, model, device=None):
        self.model, self.device, self.encode_kwargs = model, device, []

    def encode(self, texts, **kw):
        self.encode_kwargs.append(kw)
        rows = []
        for t in texts:
            seed = int.from_bytes(hashlib.blake2b(t.encode(), digest_size=8).digest(), "big")
            rows.append(np.random.default_rng(seed).normal(size=1024) * 3.0)
        out = np.array(rows, dtype=np.float64)
        if kw.get("normalize_embeddings"):
            out /= np.linalg.norm(out, axis=1, keepdims=True)
        return out


@pytest.fixture
def stub_st(monkeypatch):
    mod = types.ModuleType("sentence_transformers")
    mod.SentenceTransformer = _StubSentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)


def test_defaults_to_bge_m3_on_cpu_and_forwards_model_and_device(stub_st):
    assert (Bgem3Embedder()._m.model, Bgem3Embedder()._m.device) == ("BAAI/bge-m3", "cpu")
    e = Bgem3Embedder("/models/bge-m3", device="cuda:1")
    assert (e._m.model, e._m.device) == ("/models/bge-m3", "cuda:1")


def test_embed_is_float32_unit_norm_and_keeps_row_order(stub_st):
    e = Bgem3Embedder("/m")
    v = e.embed(["alpha", "beta", "alpha"])
    assert v.shape == (3, e.dim) and e.dim == 1024 and v.dtype == np.float32
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-5)
    assert np.array_equal(v[0], v[2]) and not np.allclose(v[0], v[1])
    assert e._m.encode_kwargs == [{"normalize_embeddings": True}]


def test_missing_sentence_transformers_names_the_vec_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(ImportError, match="`vec` extra"):
        Bgem3Embedder("/m")


def test_dim_fits_a_qdrant_collection_and_retrieval_works_through_the_wrapper(stub_st):
    pytest.importorskip("qdrant_client")
    md = (
        "# Etch seasoning\nRun SEASON-03 after a wet clean.\n# Pressure alarm\nStop above 20 mTorr."
    )
    idx = QdrantSopIndex(connect(":memory:"), Bgem3Embedder("/m"), "t", min_score=0.9)
    assert idx.replace_doc("etch.md", md) == 2
    assert idx.client.get_collection(idx.collection).config.params.vectors.size == 1024
    _, sec, body = chunk_markdown("etch.md", md)[1]
    a = idx.answer(f"{sec}\n{body}", k=1)  # the text that was indexed, so the same vector
    assert not a.refused and a.citations[0].section == "Pressure alarm"
    assert a.citations[0].score == pytest.approx(1.0, abs=1e-4)
    assert idx.answer("cafeteria menu on friday").refused  # random 1024-d vectors: cosine ~ 0


@pytest.mark.skipif(not LIVE_MODEL, reason="set WL_BGEM3_MODEL=<bge-m3 dir or BAAI/bge-m3>")
def test_live_bgem3_embeddings_and_seed_sop_set():
    # No importorskip here: with WL_BGEM3_MODEL set, a missing `vec` extra must fail, not skip.
    emb = Bgem3Embedder(LIVE_MODEL, device=os.environ.get("WL_BGEM3_DEVICE", "cpu"))
    question = "what recipe do I run for chamber seasoning after a wet clean?"
    other = "what is the cafeteria menu on friday"
    section = "Etch chamber seasoning\nAfter a wet clean run the seasoning recipe SEASON-03 first."
    v = emb.embed([question, other, section])

    docs = {p.name: p.read_text() for p in sorted((SEED / "sops").glob("*.md"))}
    qs = load_questions(SEED / "questions.jsonl")
    idx = QdrantSopIndex(connect(":memory:"), emb, "live", min_score=0.0)
    for name, md in docs.items():
        idx.upsert(chunk_markdown(name, md))
    best = [(q, *idx.best_hit(q["question"])) for q in qs]
    pos = [s for q, s, _ in best if q["answerable"]]
    neg = [s for q, s, _ in best if not q["answerable"]]
    labelled = [(q["doc"], d) for q, _, d in best if q["answerable"] and q.get("doc")]
    top_doc = sum(want == got for want, got in labelled) / len(labelled)
    t = choose_threshold(pos, neg)
    rec = {
        "model": LIVE_MODEL,
        "dim_returned": int(v.shape[1]),
        "dim_declared": emb.dim,
        "min_score": round(t, 4),
        "answerable_recall": sum(s >= t for s in pos) / len(pos),
        "false_answer_rate": sum(s >= t for s in neg) / len(neg),
        "mean_answerable": round(statistics.fmean(pos), 4),
        "mean_unanswerable": round(statistics.fmean(neg), 4),
        "top_doc_accuracy": round(top_doc, 4),
        "n_answerable": len(pos),
        "n_unanswerable": len(neg),
    }
    print("BGEM3-LIVE " + json.dumps(rec))

    assert v.shape == (3, emb.dim), "Bgem3Embedder.dim does not match the model's output width"
    assert v.dtype == np.float32 and np.isfinite(v).all()
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-3)
    assert float(emb.embed([question])[0] @ v[0]) > 0.999  # batch size must not change the vector
    assert float(v[0] @ v[2]) > float(v[1] @ v[2])  # relevant beats irrelevant
    assert statistics.fmean(pos) > statistics.fmean(neg)
    # Chance is 0.25 with four SOP files: this catches a wrong model dir or pooling, not quality.
    assert top_doc >= 0.8
