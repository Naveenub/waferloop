"""Partner-shaped CSVs generated from the simulator: a stand-in, NOT partner data."""

import csv
import json
from pathlib import Path
from uuid import UUID

import pytest
from fab_ingest import MemorySink, ingest
from fab_ingest.partner import METRO_COLS, TRACK_COLS, PartnerConfig, ingest_partner_dir, sha256
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

from tools.fab_pilot.run_pilot import analyze, confirm_file, main

CFG = PartnerConfig(tenant_id=TENANT_ID)


def _partner(d: Path, naive: bool = False) -> Path:
    ids = equipment_ids()
    names = {v: k for k, v in ids.items()}
    out = simulate_line(40, 5, Fault("ETCH-02", "B", 60), seed=11)
    sink = MemorySink()
    ingest(out.messages, out.measurements, sink, TENANT_ID, ids)
    cut = (lambda s: s.rstrip("Z")) if naive else (lambda s: s)
    with (d / "track.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(TRACK_COLS)
        for r in sink.topics["mes.track"]:
            w.writerow(
                [names[UUID(r["equipment_id"])], r["chamber"], r["lot_id"], r["wafer_id"]]
                + [r["step"], r["recipe_id"], cut(r["ts_in"]), cut(r["ts_out"])]
            )
    with (d / "metrology.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(METRO_COLS)
        for r in sink.topics["metrology.results"]:
            w.writerow([r[c] if c != "ts" else cut(r[c]) for c in METRO_COLS])
    return d


def test_partner_excursion_is_root_caused_and_waits_for_human(tmp_path):
    d = _partner(tmp_path)
    before = {p.name: sha256(p) for p in d.glob("*.csv")}
    rep = analyze(d, CFG)
    top = rep["excursion"]["root_cause"]["hypotheses"][0]
    assert (top["factor"], top["level"]) == (
        "etch_tool",
        f"{str(equipment_ids()['ETCH-02'])[-4:]}/B",
    )
    assert rep["excursion"]["status"] == "hypotheses_ready" and rep["provenance"]["rejected"] == 0
    assert (
        rep["provenance"]["inputs_sha256"] == before == {p.name: sha256(p) for p in d.glob("*.csv")}
    )


def test_cli_confirm_records_the_human_once(tmp_path):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    base = ["analyze", "--data", str(d), "--tenant-id", str(TENANT_ID), "--out", str(out)]
    assert main(base) == 0
    with pytest.raises(FileExistsError):
        main(base)
    with pytest.raises(PermissionError):
        confirm_file(out, "  ", 0)
    assert json.loads(out.read_text())["excursion"]["confirmed_by"] is None
    assert main(["confirm", "--file", str(out), "--user", "j.doe", "--rank", "0"]) == 0
    e = json.loads(out.read_text())["excursion"]
    assert e["status"] == "confirmed" and e["confirmed_by"] == "j.doe"
    with pytest.raises(ValueError):
        confirm_file(out, "j.doe", 0)


def test_bad_rows_are_returned_not_dropped_and_naive_time_needs_a_tz(tmp_path):
    d = _partner(tmp_path, naive=True)
    res = ingest_partner_dir(d, CFG, MemorySink()).result
    assert res.published == {} and len(res.rejected) > 0
    with pytest.raises(ValueError, match="rejected"):
        analyze(d, CFG)
    assert analyze(d, PartnerConfig(tenant_id=TENANT_ID, tz="UTC"))["provenance"]["rejected"] == 0


def test_column_map_and_nonfinite_value(tmp_path):
    d = _partner(tmp_path)
    m = (d / "metrology.csv").read_text().replace("value", "reading", 1).splitlines()
    m[1] = m[1].replace(m[1].split(",")[5], "nan")
    (d / "metrology.csv").write_text("\n".join(m) + "\n")
    cfg = PartnerConfig(tenant_id=TENANT_ID, columns={"value": "reading"})
    res = ingest_partner_dir(d, cfg, MemorySink()).result
    assert len(res.rejected) == 1 and res.rejected[0][0] == "metrology.csv:2"
  
