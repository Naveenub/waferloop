"""Synthetic reports; the numbers are fixtures, not a real baseline."""

import json

import pytest

from eval import p1_baseline as pb

MD = f"intro\n{pb.BEGIN}\nNot recorded yet.\n{pb.END}\noutro\n"


def report(tmp_path, name, clean_by_pdk, n=2, partial=False, llm=False):
    results = [
        {
            "name": f"b{i}",
            "stop_reason": "tune_exhausted",
            "pdk": p,
            "flow_ok": i < c,
            "drc_clean": i < c,
            "lvs_clean": i < c,
        }
        for p, c in clean_by_pdk.items()
        for i in range(n)
    ]
    s = {
        "runs": len(results),
        "threshold": 0.7 if n >= 20 else 0.5,
        "suite_sha256": "a" * 64,
        "partial": partial,
        "llm": llm,
    }
    f = tmp_path / name
    f.write_text(json.dumps({"summary": s, "results": results}))
    return f


def test_renders_both_arms_and_keeps_surroundings(tmp_path):
    a = report(tmp_path, "a.json", {"sky130": 2, "gf180": 0})
    b = report(tmp_path, "b.json", {"sky130": 2, "gf180": 1}, llm=True)
    md = tmp_path / "baseline.md"
    md.write_text(MD)
    assert pb.main(["--no-llm", str(a), "--llm", str(b), "--md", str(md)]) == 0
    out = md.read_text()
    assert "| gf180 | 0/2 = 0% (FAIL) | 1/2 = 50% (pass) |" in out
    assert out.startswith("intro\n") and out.endswith("outro\n")


def test_missing_llm_arm_is_not_run(tmp_path):
    a = report(tmp_path, "a.json", {"sky130": 1})
    assert "| sky130 | 1/2 = 50% (pass) | not run |" in pb.render(pb.load(a), None)


def test_load_rejects_wrong_arm(tmp_path):
    with pytest.raises(ValueError, match="without an LLM"):
        pb.load(report(tmp_path, "a.json", {"sky130": 2}, llm=True))
    with pytest.raises(ValueError, match="with an LLM"):
        pb.load(report(tmp_path, "b.json", {"sky130": 2}), llm=True)


def test_report_without_llm_field_rejected(tmp_path):
    f = report(tmp_path, "a.json", {"sky130": 2})
    doc = json.loads(f.read_text())
    del doc["summary"]["llm"]
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="unknown LLM state"):
        pb.load(f)


def test_partial_report_rejected(tmp_path):
    with pytest.raises(ValueError, match="partial"):
        pb.load(report(tmp_path, "a.json", {"sky130": 2}, partial=True))


def test_markers_required():
    with pytest.raises(ValueError, match="marker"):
        pb.update("no markers", "x")


def test_verdict_unmeasured_below_20_blocks(tmp_path):
    a = report(tmp_path, "a.json", {"sky130": 2}, n=2)
    assert "unmeasured" in pb.verdict(pb.load(a), None)


def test_verdict_met_and_not_met(tmp_path):
    ok = report(tmp_path, "a.json", {"sky130": 14, "gf180": 20}, n=20)
    bad = report(tmp_path, "b.json", {"sky130": 13, "gf180": 20}, n=20)
    assert "MET (no LLM)" in pb.verdict(pb.load(ok), None)
    assert "NOT MET" in pb.verdict(pb.load(bad), None)


def test_cause_breakdown_in_render(tmp_path):
    a = report(tmp_path, "a.json", {"sky130": 1})
    out = pb.render(pb.load(a), None)
    assert "- sky130: no GDS (tune_exhausted): 1 (b1)" in out
    base = {"flow_ok": True, "drc_clean": True, "lvs_clean": True}
    assert pb.cause(base) == "clean"
    assert pb.cause({**base, "drc_clean": False, "lvs_clean": False}) == "drc+lvs"
    assert pb.cause({**base, "lvs_clean": False}) == "lvs"
