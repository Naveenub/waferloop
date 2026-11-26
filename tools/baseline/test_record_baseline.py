"""Tests use a synthetic run directory. The numbers are fixtures, not a real baseline."""

import json
from pathlib import Path

import pytest

from tools.baseline import record_baseline as rb

LOCK = Path(__file__).resolve().parents[2] / "images" / "tools.lock.env"

GOOD = {
    "timing__setup__ws": 1.5,
    "timing__setup__tns": 0.0,
    "timing__hold__ws": 0.2,
    "design__instance__area": 100000.0,
    "design__core__area": 250000.0,
    "power__total": 0.01,
    "design__instance__utilization": 0.4,
    "magic__drc_error__count": 0,
    "klayout__drc_error__count": 0,
    "design__lvs_error__count": 0,
    "design__xor_difference__count": 0,
}


def make_run(tmp_path: Path, metrics: dict, gds: bool = True) -> Path:
    (tmp_path / "final" / "gds").mkdir(parents=True)
    (tmp_path / "final" / "metrics.json").write_text(json.dumps(metrics))
    if gds:
        (tmp_path / "final" / "gds" / "picorv32.gds").write_bytes(b"x")
    return tmp_path


def record(tmp_path: Path, metrics: dict, gds: bool = True) -> dict:
    run = make_run(tmp_path / "run", metrics, gds)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("DESIGN_NAME: picorv32\n")
    tv = tmp_path / "tv.txt"
    tv.write_text("librelane 3.0.17")
    return rb.build_record(run, cfg, tv, "ab" * 32, LOCK)


def test_lock_pins_present():
    lk = rb.read_lock(LOCK)
    assert len(lk["LIBRELANE_SHA"]) == 40 and len(lk["PICORV32_SHA"]) == 40
    assert len(lk["SKY130_PDK_HASH"]) == 40


def test_clean(tmp_path):
    r = record(tmp_path, GOOD)
    assert r["status"] == "gds_clean"
    assert r["ppa"]["power_mw"] == pytest.approx(10.0)


def test_violations_not_clean(tmp_path):
    r = record(tmp_path, {**GOOD, "magic__drc_error__count": 3})
    assert r["status"] == "gds_with_violations"


def test_missing_metric_is_null_not_zero(tmp_path):
    m = {k: v for k, v in GOOD.items() if k != "timing__setup__ws"}
    r = record(tmp_path, m)
    assert r["status"] == "incomplete" and r["ppa"]["wns_ns"] is None and "wns_ns" in r["missing"]


def test_no_gds_incomplete(tmp_path):
    assert record(tmp_path, GOOD, gds=False)["status"] == "incomplete"


def test_config_hash_changes_with_config(tmp_path):
    a = record(tmp_path, GOOD)["config_hash"]
    (tmp_path / "config.yaml").write_text("DESIGN_NAME: other\n")
    run = tmp_path / "run"
    b = rb.build_record(run, tmp_path / "config.yaml", tmp_path / "tv.txt", "ab" * 32, LOCK)
    assert a != b["config_hash"]


def test_md_block_replaced_in_place(tmp_path):
    md = tmp_path / "b.md"
    md.write_text("# t\n")
    r = record(tmp_path, GOOD)
    rb.update_md(md, rb.render_md(r))
    rb.update_md(md, rb.render_md(r))
    assert md.read_text().count(rb.BEGIN) == 1
