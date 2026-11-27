import json

import pytest

pytest.importorskip("qdrant_client")

from fab_analytics.sop_qdrant import HashEmbedder  # noqa: E402

from eval.sop_calibrate import calibrate, choose_threshold, load_questions  # noqa: E402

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
