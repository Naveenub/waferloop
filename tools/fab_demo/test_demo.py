from tools.fab_demo.run_demo import run


def test_demo_finds_injected_fault_and_waits_for_human():
    r = run()
    top = r["excursion"]["root_cause"]["hypotheses"][0]
    assert (top["factor"], top["level"]) == ("etch_tool", r["expected_tool"])
    assert r["excursion"]["status"] == "hypotheses_ready" and r["excursion"]["confirmed_by"] is None
    assert r["spc"]["first_alarm_wafer"] >= r["spc"]["true_fault_start_wafer"]
    assert r["fdc"]["top_contributor"] == "rf_power_W" and r["ingest"]["rejected"] == 0


def test_demo_confirmation_records_the_human():
    e = run(confirm_as="j.doe")["excursion"]
    assert e["status"] == "confirmed" and e["confirmed_by"] == "j.doe"


def test_demo_over_real_hsms_matches_in_process():
    import pytest

    pytest.importorskip("secsgem")
    a, b = run(), run(hsms=True)
    assert b["ingest"]["rejected"] == 0 and b["ingest"]["published"] == a["ingest"]["published"]
    assert (
        b["excursion"]["root_cause"]["hypotheses"][0]
        == a["excursion"]["root_cause"]["hypotheses"][0]
    )
    assert b["spc"]["first_alarm_wafer"] == a["spc"]["first_alarm_wafer"]


def test_hsms_line_is_rebuilt_after_a_failed_start(monkeypatch):
    import pytest

    pytest.importorskip("secsgem")
    from fab_ingest.hsms import HsmsCollector

    start, calls = HsmsCollector.start, []

    def fail_once(self):
        calls.append(self)
        if len(calls) == 1:
            raise ConnectionError("HSMS session did not reach COMMUNICATING")
        start(self)

    monkeypatch.setattr(HsmsCollector, "start", fail_once)
    assert run(hsms=True)["ingest"]["rejected"] == 0
    assert len(calls) == 2
