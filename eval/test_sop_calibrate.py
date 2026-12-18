import json
from pathlib import Path

import pytest

pytest.importorskip("qdrant_client")

from fab_analytics.sop_qdrant import HashEmbedder, load_calibrated_min_score  # noqa: E402

from eval.sop_calibrate import (  # noqa: E402
    calibrate,
    calibration_record,
    choose_threshold,
    load_questions,
)

DOCS = {
    "etch.md": "# Seasoning\nAfter a wet clean run SEASON-03 for 25 wafers.\n"
    "# Pressure alarm\nIf chamber pressure exceeds 20.5 mTorr stop the lot.\n",
    "litho.md": "# Overlay\nOverlay above 6 nm triggers rework of the lot at the litho track.\n",
}
QS = [
    {
        "question": "how many wafers to season after a wet clean",
        "answerable": True,
        "doc": "etch.md",
    },
    {"question": "what pressure stops the lot", "answerable": True, "doc": "etch.md"},
    {"question": "overlay rework limit", "answerable": True, "doc": "litho.md"},
    {"question": "cafeteria menu friday", "answerable": False},
    {"question": "who won the cricket match", "answerable": False},
]


def test_threshold_keeps_every_unanswerable_question_refused():
    r = calibrate(DOCS, QS, HashEmbedder())
    neg = [x for x in r["sweep"] if x["threshold"] <= r["min_score"]]
    assert r["false_answer_rate"] == 0.0 and r["answerable_recall"] == 1.0
    assert r["min_score"] > 0 and not r["enough_data"] and r["wrong_doc"] == []
    assert neg  # sweep is reported


def test_choose_threshold_rules():
    assert choose_threshold([0.8, 0.7, 0.5], [0.4, 0.3]) == 0.5
    assert choose_threshold([0.8, 0.7], [0.75]) > 0.75  # overlap: refuse the overlapping answerable
    assert choose_threshold([0.8, 0.7], [0.75], max_false_answer=1.0) == 0.7
    with pytest.raises(ValueError):
        choose_threshold([], [0.1])


def test_load_questions_validates(tmp_path):
    p = tmp_path / "q.jsonl"
    p.write_text(json.dumps(QS[0]) + "\n\n")
    assert len(load_questions(p)) == 1
    p.write_text('{"question": "x"}\n')
    with pytest.raises(ValueError):
        load_questions(p)


def _record(tmp_path, **over):
    rep = calibrate(DOCS, QS, HashEmbedder()) | {"enough_data": True, **over}
    p = tmp_path / "cal.json"
    p.write_text(json.dumps(calibration_record(rep, "bge-m3", "/models/bge-m3")))
    return p, rep


def test_calibration_record_roundtrips_for_the_same_model(tmp_path):
    p, rep = _record(tmp_path)
    assert load_calibrated_min_score(p, "/models/bge-m3") == rep["min_score"]


def test_calibration_for_another_model_or_too_little_data_is_refused(tmp_path):
    p, _ = _record(tmp_path)
    with pytest.raises(ValueError, match="not 'BAAI/bge-m3'"):
        load_calibrated_min_score(p, "BAAI/bge-m3")
    p, _ = _record(tmp_path, enough_data=False)
    with pytest.raises(ValueError, match="too few"):
        load_calibrated_min_score(p, "/models/bge-m3")


def test_seed_set_has_enough_questions_and_calibrates():
    d = Path(__file__).parent / "sop_calibration"
    qs = load_questions(d / "questions.jsonl")
    docs = {p.name: p.read_text() for p in sorted((d / "sops").glob("*.md"))}
    r = calibrate(docs, qs, HashEmbedder())
    assert r["n_answerable"] >= 50 and r["n_unanswerable"] >= 50 and r["enough_data"]
    assert r["false_answer_rate"] == 0.0 and r["wrong_doc"] == []


def test_recorded_min_score_never_rounds_below_the_unanswerable_scores(monkeypatch):
    import eval.sop_calibrate as sc

    monkeypatch.setattr(sc, "choose_threshold", lambda pos, neg, m=0.0: 0.41231)
    r = calibrate(DOCS, QS, HashEmbedder())
    assert r["min_score"] >= 0.41231  # round(0.41231, 4) == 0.4123 would sit below it
