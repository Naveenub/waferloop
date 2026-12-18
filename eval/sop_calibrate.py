"""Calibrate the SOP refusal threshold (`QdrantSopIndex.min_score`) on labelled questions.

Input: a directory of SOP .md files and a JSONL file, one question per line:
  {"question": "...", "answerable": true, "doc": "etch.md"}   # "doc" optional: expected source
  {"question": "...", "answerable": false}
For every question the top dense score is taken before any gate. The threshold is the lowest score at which no more than 
`--max-false-answer` of the unanswerable questions would be answered (default 0%), which keeps the most answerable 
questions. The report also lists the answerable questions that would be refused at that threshold, and the full 
precision/recall sweep.

    make sop-calibrate SOP_DIR=sops/ QUESTIONS=q.jsonl MODEL=/models/bge-m3

`--out` writes the record that `QdrantResource(calibration_file=...)` loads; it is written only when both classes have 
enough questions, and it is tied to `--model`.

Write at least ~50 answerable and ~50 unanswerable questions in your engineers' own words; with fewer the threshold is 
noise, and the report says so.
"""

import argparse
import json
import math
import sys
from pathlib import Path

from fab_analytics.copilots import chunk_markdown
from fab_analytics.sop_qdrant import Bgem3Embedder, Embedder, HashEmbedder, QdrantSopIndex, connect

MIN_PER_CLASS = 50


def load_questions(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for r in rows:
        if not isinstance(r.get("question"), str) or not isinstance(r.get("answerable"), bool):
            raise ValueError(f"bad row: {r}")
    return rows


def choose_threshold(pos: list[float], neg: list[float], max_false_answer: float = 0.0) -> float:
    """Lowest threshold whose false-answer rate on `neg` is <= max_false_answer."""
    if not pos or not neg:
        raise ValueError("need both answerable and unanswerable questions")
    for t in sorted(set(neg + pos)):  # lowest candidate that keeps false answers in budget
        if sum(s >= t for s in neg) / len(neg) <= max_false_answer:
            return float(t)
    return float(max(neg) + 1e-6)  # nothing qualifies: sit just above every unanswerable score


def calibration_record(rep: dict, embedder: str, model: str) -> dict:
    keys = ("min_score", "n_answerable", "n_unanswerable", "answerable_recall",
            "false_answer_rate", "enough_data")  # fmt: skip
    return {**{k: rep[k] for k in keys}, "embedder": embedder, "model": model}


def calibrate(
    sop_docs: dict[str, str], questions: list[dict], embedder: Embedder,
    max_false_answer: float = 0.0,
) -> dict:  # fmt: skip
    idx = QdrantSopIndex(connect(":memory:"), embedder, "calibration", min_score=0.0)
    for name, md in sop_docs.items():
        idx.upsert(chunk_markdown(name, md))
    scored = []
    for q in questions:
        score, top_doc = idx.best_hit(q["question"])
        scored.append({**q, "score": score, "top_doc": top_doc})
    pos = [q["score"] for q in scored if q["answerable"]]
    neg = [q["score"] for q in scored if not q["answerable"]]
    # Round UP: the record stores 4 decimals, and rounding down could land at or below the top unanswerable score, so the 
    # deployed gate would answer a question the calibration refused.
    t = math.ceil(choose_threshold(pos, neg, max_false_answer) * 1e4 - 1e-9) / 1e4
    sweep = [
        {
            "threshold": round(x, 4),
            "answered_answerable": sum(s >= x for s in pos) / len(pos),
            "false_answer_rate": sum(s >= x for s in neg) / len(neg),
        }
        for x in sorted({round(s, 4) for s in pos + neg})
    ]
    wrong_doc = [
        q["question"]
        for q in scored
        if q["answerable"] and q.get("doc") and q["score"] >= t and q["top_doc"] != q["doc"]
    ]
    return {
        "min_score": round(t, 4),
        "answerable_recall": sum(s >= t for s in pos) / len(pos),
        "false_answer_rate": sum(s >= t for s in neg) / len(neg),
        "refused_answerable": [q["question"] for q in scored if q["answerable"] and q["score"] < t],
        "n_answerable": len(pos),
        "n_unanswerable": len(neg),
        "enough_data": len(pos) >= MIN_PER_CLASS and len(neg) >= MIN_PER_CLASS,
        "wrong_doc": wrong_doc,
        "sweep": sweep,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sop-dir", type=Path, required=True)
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--embedder", choices=["bge-m3", "hash"], default="bge-m3")
    ap.add_argument("--model", default="BAAI/bge-m3", help="model id or local directory")
    ap.add_argument("--max-false-answer", type=float, default=0.0)
    ap.add_argument("--out", type=Path, help="write the calibration record QdrantResource loads")
    a = ap.parse_args()
    emb: Embedder = HashEmbedder() if a.embedder == "hash" else Bgem3Embedder(a.model)
    docs = {p.name: p.read_text() for p in sorted(a.sop_dir.glob("*.md"))}
    rep = calibrate(docs, load_questions(a.questions), emb, a.max_false_answer)
    print(json.dumps(rep, indent=2))
    if not rep["enough_data"]:
        print(f"WARNING: fewer than {MIN_PER_CLASS} questions per class; do not trust this.",
              file=sys.stderr)  # fmt: skip
        sys.exit(2)
    if a.out:
        model = "hash" if a.embedder == "hash" else a.model
        rec = calibration_record(rep, a.embedder, model)
        a.out.write_text(json.dumps(rec, indent=2) + "\n")
