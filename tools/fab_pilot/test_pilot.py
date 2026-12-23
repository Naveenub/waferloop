"""Partner-shaped CSVs generated from the simulator: a stand-in, NOT partner data."""

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from fab_analytics.tables import build_wafer_table
from fab_ingest import MemorySink, ingest
from fab_ingest.partner import METRO_COLS, TRACK_COLS, PartnerConfig, ingest_partner_dir, sha256
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

from tools.fab_pilot import run_pilot
from tools.fab_pilot.run_pilot import confirm_file, main

VETTER = "j.doe"


def analyze(*a, **k):  # every run needs a named human to vet the baseline window
    k.setdefault("baseline_vetted_by", VETTER)
    return run_pilot.analyze(*a, **k)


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
    base = [
        "analyze",
        "--data",
        str(d),
        "--tenant-id",
        str(TENANT_ID),
        "--out",
        str(out),
        "--agreement-ref",
        "DA-001",
        "--baseline-vetted-by",
        "j.doe",
    ]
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


def _wide(d: Path, site: bool = True) -> PartnerConfig:
    rows = list(csv.DictReader((d / "metrology.csv").open()))
    cd = [r for r in rows if r["param"] == "CD_nm"]
    with (d / "metrology.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["lot_id", "wafer_id", "step", *(["site"] if site else []), "ts", "CD"])
        for r in cd:
            w.writerow(
                [
                    r["lot_id"],
                    r["wafer_id"],
                    r["step"],
                    *([r["site"]] if site else []),
                    r["ts"],
                    r["value"],
                ]
            )
    return PartnerConfig(tenant_id=TENANT_ID, wide_params={"CD_nm": "CD"}, units={"CD_nm": "nm"})


def test_wide_metrology_matches_long(tmp_path):
    d = _partner(tmp_path)
    long = analyze(d, CFG)["spc"]
    assert analyze(d, _wide(d))["spc"] == long


def test_wide_without_site_column(tmp_path):
    d = _partner(tmp_path)
    cfg = _wide(d, site=False)
    res = ingest_partner_dir(d, cfg, MemorySink()).result
    assert res.rejected == [] and res.published["metrology.results"] > 0


def test_rework_visit_is_superseded_not_fatal(tmp_path):
    d = _partner(tmp_path)
    lines = (d / "track.csv").read_text().splitlines()
    first = lines[1].split(",")
    first[6], first[7] = (
        "2020-01-01T00:00:00Z",
        "2020-01-01T01:00:00Z",
    )  # earlier visit, same wafer/step
    (d / "track.csv").write_text("\n".join([*lines, ",".join(first)]) + "\n")
    pi = ingest_partner_dir(d, CFG, MemorySink())
    assert [r for _, r in pi.superseded] == ["superseded by a later visit"]
    assert analyze(d, CFG)["provenance"]["superseded_rework_rows"] == 1


def test_timestamp_format_and_dst(tmp_path):
    from fab_ingest.partner import _ts

    c = PartnerConfig(tenant_id=TENANT_ID, tz="America/New_York", ts_format="%m/%d/%Y %H:%M")
    assert _ts("01/05/2026 14:03", c).utcoffset().total_seconds() == -5 * 3600
    with pytest.raises(ValueError, match="ambiguous"):
        _ts("11/01/2026 01:30", c)
    with pytest.raises(ValueError, match="nonexistent"):
        _ts("03/08/2026 02:30", c)
    with pytest.raises(ValueError):
        PartnerConfig(tenant_id=TENANT_ID, tz="Mars/Base")


def test_baseline_needs_a_named_human_even_when_the_screen_passes(tmp_path):
    d = _partner(tmp_path)
    for who in (None, "", "  ", "TBD"):
        with pytest.raises(ValueError, match="vetted by a named partner engineer"):
            run_pilot.analyze(d, CFG, baseline_vetted_by=who)
    ok = analyze(d, CFG)["baseline"]
    assert ok["status"] == "vetted_by_human" and ok["vetted_by"] == VETTER
    assert not ok["screen_findings"]
    # the fault starts near wafer 60; a 90-wafer "baseline" contains the excursion: findings are recorded
    b = analyze(d, CFG, baseline_n=90, baseline_vetted_by="a.smith")["baseline"]
    assert b["vetted_by"] == "a.smith" and b["screen_findings"]


def test_cli_analyze_and_confirm_refuse_an_unvetted_baseline(tmp_path):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    base = [
        "analyze",
        "--data",
        str(d),
        "--tenant-id",
        str(TENANT_ID),
        "--out",
        str(out),
        "--agreement-ref",
        "DA-001",
    ]
    for extra in ([], ["--baseline-vetted-by", " "], ["--baseline-vetted-by", "TBD"]):
        with pytest.raises(SystemExit):
            main([*base, *extra])
        assert not out.exists()
    main([*base, "--baseline-vetted-by", "j.doe"])
    doc = json.loads(out.read_text())
    doc["baseline"]["status"] = (
        "screen_passed_pending_human_vetting"  # e.g. a report from before this rule
    )
    doc["baseline"]["vetted_by"] = None
    out.write_text(json.dumps(doc))
    with pytest.raises(PermissionError, match="baseline"):
        confirm_file(out, "j.doe", 0)
    assert json.loads(out.read_text())["excursion"]["confirmed_by"] is None


class _Cur:
    def __init__(self, db):
        self.db, self.rowcount = db, 1

    def execute(self, sql, params=()):
        self.db.calls.append((sql, params))
        self.rowcount = self.db.rowcounts.pop(0) if self.db.rowcounts else 1


class _FakeDb:
    def __init__(self, rowcounts=()):
        self.calls, self.rowcounts = [], list(rowcounts)

    def cursor(self):
        return _Cur(self)

    def transaction(self):
        import contextlib

        return contextlib.nullcontext()


def _rec(tmp_path):
    from fab_analytics.excursion import ExcursionRecord

    d = _partner(tmp_path)
    return ExcursionRecord.model_validate(analyze(d, CFG)["excursion"])


def test_persist_binds_tenant_and_inserts_once(tmp_path):
    from tools.fab_pilot import persist

    rec, db = _rec(tmp_path), _FakeDb([1, 1])
    persist.persist_excursion(db, TENANT_ID, rec)
    assert "set_config('app.tenant_id'" in db.calls[0][0] and db.calls[0][1] == (str(TENANT_ID),)
    assert "insert into excursion" in db.calls[2][0] and db.calls[2][1][4] == "hypotheses_ready"
    with pytest.raises(ValueError, match="already stored"):
        persist.persist_excursion(_FakeDb([1, 1, 0]), TENANT_ID, rec)


def test_persist_decision_needs_a_human_and_a_pending_row(tmp_path):
    from fab_analytics import excursion

    from tools.fab_pilot import persist

    rec = _rec(tmp_path)
    with pytest.raises(ValueError, match="named human"):
        persist.persist_decision(_FakeDb(), TENANT_ID, rec)
    done = excursion.confirm(rec, "j.doe", 0)
    db = _FakeDb()
    persist.persist_decision(db, TENANT_ID, done)
    assert "status = 'hypotheses_ready'" in db.calls[1][0] and db.calls[1][1][2] == "j.doe"
    with pytest.raises(ValueError, match="already decided"):
        persist.persist_decision(_FakeDb([1, 0]), TENANT_ID, done)


def test_analyze_needs_a_real_agreement_ref(tmp_path):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    base = ["analyze", "--data", str(d), "--tenant-id", str(TENANT_ID), "--out", str(out)]
    for extra in ([], ["--persist"], ["--agreement-ref", " "], ["--agreement-ref", "TBD"]):
        with pytest.raises(SystemExit):
            main([*base, *extra])
        assert not out.exists()
    main([*base, "--agreement-ref", "DA-001", "--baseline-vetted-by", "j.doe"])
    assert json.loads(out.read_text())["provenance"]["agreement_ref"] == "DA-001"


def test_failed_db_write_leaves_file_undecided(tmp_path):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    base = ["analyze", "--data", str(d), "--tenant-id", str(TENANT_ID), "--out", str(out)]
    main([*base, "--agreement-ref", "DA-001", "--baseline-vetted-by", "j.doe"])
    with pytest.raises(ValueError, match="already decided"):
        confirm_file(out, "j.doe", 0, _FakeDb([1, 0]), TENANT_ID)
    assert json.loads(out.read_text())["excursion"]["confirmed_by"] is None


class _GuardCur:
    def __init__(self, superuser):
        self.superuser, self.rows = superuser, []

    def execute(self, sql, params=None):
        from rls_guard import RLS_TABLES

        if "pg_roles" in sql:
            self.rows = [(self.superuser, False, "wl_app")]
        else:
            self.rows = [(t, True, True, False) for t in RLS_TABLES]

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows


class _GuardConn:
    def __init__(self, superuser):
        self.superuser, self.closed = superuser, False

    def cursor(self):
        return _GuardCur(self.superuser)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("superuser", [True, False])
def test_connect_runs_the_rls_guard(monkeypatch, superuser):
    import sys
    import types

    from rls_guard import RlsNotEnforced

    from tools.fab_pilot import persist

    conn = _GuardConn(superuser)
    stub = types.SimpleNamespace(connect=lambda url, autocommit: conn)
    monkeypatch.setitem(sys.modules, "psycopg", stub)
    if superuser:
        with pytest.raises(RlsNotEnforced, match="superuser"):
            persist.connect("postgresql://x")
        assert conn.closed
    else:
        assert persist.connect("postgresql://x") is conn and not conn.closed


# ---------------------------------------------------------------- audit events (P5)


def _audit():
    calls = []

    def audit(**kw):
        calls.append(kw)
        return kw

    audit.calls = calls
    return audit


def _broken_audit(**_):
    raise OSError("audit log unavailable")


def test_persist_records_the_insert_inside_the_transaction(tmp_path):
    from tools.fab_pilot import persist

    rec, audit = _rec(tmp_path), _audit()
    persist.persist_excursion(_FakeDb([1, 1]), TENANT_ID, rec, audit=audit)
    (ev,) = audit.calls
    assert ev["action"] == "data.insert" and ev["resource"] == f"excursion:{rec.id}"
    assert ev["tenant_id"] == str(TENANT_ID) and ev["detail"]["status"] == "hypotheses_ready"
    audit.calls.clear()
    with pytest.raises(ValueError, match="already stored"):
        persist.persist_excursion(_FakeDb([1, 1, 0]), TENANT_ID, rec, audit=audit)
    assert audit.calls == []  # a refused write is not recorded as done
    with pytest.raises(OSError):  # no record, no stored row (the transaction rolls back)
        persist.persist_excursion(_FakeDb([1, 1]), TENANT_ID, rec, audit=_broken_audit)


def test_persist_decision_records_the_human_approval(tmp_path):
    from fab_analytics import excursion

    from tools.fab_pilot import persist

    rec, audit = _rec(tmp_path), _audit()
    done = excursion.confirm(rec, "j.doe", 0)
    persist.persist_decision(_FakeDb(), TENANT_ID, done, audit=audit)
    (ev,) = audit.calls
    assert (ev["actor"], ev["action"], ev["outcome"]) == (
        "user:j.doe",
        "approval.excursion",
        "confirmed",
    )
    rejected = excursion.confirm(rec, "j.doe", None)
    persist.persist_decision(_FakeDb(), TENANT_ID, rejected, audit=audit)
    assert audit.calls[-1]["outcome"] == "rejected"
    with pytest.raises(OSError):
        persist.persist_decision(_FakeDb(), TENANT_ID, done, audit=_broken_audit)


def test_confirm_file_audits_without_a_database_and_leaves_the_file_if_audit_fails(tmp_path):
    d = _partner(tmp_path)
    out, audit = tmp_path / "exc.json", _audit()
    main(
        [
            "analyze",
            "--data",
            str(d),
            "--tenant-id",
            str(TENANT_ID),
            "--out",
            str(out),
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "j.doe",
        ]
    )
    before = out.read_text()
    with pytest.raises(OSError):
        confirm_file(out, "j.doe", 0, audit=_broken_audit)
    assert out.read_text() == before  # undecided and retryable
    confirm_file(out, "j.doe", 0, tenant_id=TENANT_ID, audit=audit)
    (ev,) = audit.calls
    assert ev["action"] == "approval.excursion" and ev["actor"] == "user:j.doe"
    assert json.loads(out.read_text())["excursion"]["confirmed_by"] == "j.doe"


def _append_metrology(d: Path, rows: list[dict]) -> None:
    with (d / "metrology.csv").open("a", newline="") as f:
        w = csv.writer(f)
        for r in rows:
            w.writerow([r[c] for c in METRO_COLS])


def test_param_read_at_several_steps_must_name_the_step(tmp_path):
    d = _partner(tmp_path)
    base = analyze(d, CFG)["spc"]
    cd = [r for r in csv.DictReader((d / "metrology.csv").open()) if r["param"] == "CD_nm"]
    _append_metrology(d, [r | {"step": "litho", "value": float(r["value"]) + 50} for r in cd])
    with pytest.raises(ValueError, match="several steps"):
        analyze(d, CFG)
    rep = analyze(d, CFG, metro_step="etch")
    assert rep["spc"] == base and rep["provenance"]["metro_step"] == "etch"


def test_sites_average_per_wafer_and_a_reread_site_counts_once(tmp_path):
    d = _partner(tmp_path)
    base = analyze(d, CFG)["spc"]
    cd = [r for r in csv.DictReader((d / "metrology.csv").open()) if r["param"] == "CD_nm"]
    extra = []
    for r in cd:
        v, ts = float(r["value"]), datetime.fromisoformat(r["ts"])
        # two more sites that average back to v, and an earlier bad read of site 0
        extra += [r | {"site": 1, "value": v - 1}, r | {"site": 2, "value": v + 1}]
        extra.append(r | {"value": 999.0, "ts": (ts - timedelta(minutes=1)).isoformat()})
    _append_metrology(d, extra)
    assert analyze(d, CFG)["spc"] == pytest.approx(base)


def test_local_time_export_across_a_dst_change_builds_a_utc_table(tmp_path):
    with (tmp_path / "track.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(TRACK_COLS)
        day = "2026-03-08T"
        w.writerow(["ETCH-01", "A", "L1", "W1", "etch", "R", day + "01:10", day + "01:30"])
        day = "2026-03-08T"
        w.writerow(["ETCH-01", "A", "L1", "W2", "etch", "R", day + "03:10", day + "03:30"])
    with (tmp_path / "metrology.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(METRO_COLS)
        w.writerow(["L1", "W1", "etch", "CD_nm", 0, 30.0, "nm", "2026-03-08T01:40:00"])
        w.writerow(["L1", "W2", "etch", "CD_nm", 0, 31.0, "nm", "2026-03-08T03:40:00"])
    cfg = PartnerConfig(tenant_id=TENANT_ID, tz="America/New_York")
    sink = MemorySink()
    assert ingest_partner_dir(tmp_path, cfg, sink).result.rejected == []
    t = build_wafer_table(sink.topics)  # offsets -05:00 and -04:00 in one column
    assert list(t["wafer_id"]) == ["W1", "W2"] and str(t["ts"].dt.tz) == "UTC"
    assert (t["ts"].iloc[1] - t["ts"].iloc[0]).total_seconds() == 3600  # 01:30 EST -> 03:30 EDT


def test_confirm_on_a_report_without_an_excursion_says_so(tmp_path):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    main(
        [
            "analyze",
            "--data",
            str(d),
            "--tenant-id",
            str(TENANT_ID),
            "--out",
            str(out),
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "j.doe",
            "--sigma-k",
            "2.5",
        ]
    )
    doc = json.loads(out.read_text())
    doc["excursion"] = None
    out.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="no excursion"):
        confirm_file(out, "j.doe", 0)


def test_cli_confirm_prints_the_closeout_line(tmp_path, capsys):
    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    main(
        [
            "analyze",
            "--data",
            str(d),
            "--tenant-id",
            str(TENANT_ID),
            "--out",
            str(out),
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "v.engineer",
        ]
    )
    capsys.readouterr()
    main(["confirm", "--file", str(out), "--user", "p.engineer", "--rank", "0"])
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith("PILOT-DECISION ")]
    c = json.loads(line[0].split(" ", 1)[1])
    assert c["status"] == "confirmed" and c["confirmed_by"] == "p.engineer"
    assert c["baseline_vetted_by"] == "v.engineer" and c["agreement_ref"] == "DA-001"
    assert c["hypothesis"]["factor"] == "etch_tool" and 0 <= c["hypothesis"]["p_adjusted"] <= 1


def _mk(tmp_path):
    p = tmp_path / "x"
    p.mkdir()
    return p


def test_confirm_persist_inserts_a_missing_row_once_then_decides(tmp_path):
    from tools.fab_pilot import persist

    d = _partner(tmp_path)
    out = tmp_path / "exc.json"
    main(
        [
            "analyze",
            "--data",
            str(d),
            "--tenant-id",
            str(TENANT_ID),
            "--out",
            str(out),
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "j.doe",
        ]
    )  # no --persist
    db = _FakeDb()
    confirm_file(out, "j.doe", 0, db, TENANT_ID, ensure_row=True)
    sql = [c[0] for c in db.calls]
    assert any("insert into excursion" in q for q in sql) and any(
        "update excursion" in q for q in sql
    )
    assert sql.index(next(q for q in sql if "insert into excursion" in q)) < sql.index(
        next(q for q in sql if "update excursion" in q)
    )
    rec = _rec(_mk(tmp_path))  # an already stored row is left alone, with no error
    persist.persist_excursion(_FakeDb([1, 1, 0]), TENANT_ID, rec, exist_ok=True)
