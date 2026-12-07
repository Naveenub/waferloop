import pytest

from adapters.open.analog import AnalogBackend
from adapters.open.parsers import parse_wl_drc, parse_wl_meas
from adapters.open.runner import RunOutcome

NONCE = "a1b2c3d4e5f60718"


class FakeRunner:
    def __init__(self, outcomes=None, logs=None, files=None):
        self.calls, self.outcomes, self.logs, self.files = (
            [],
            list(outcomes or []),
            logs or {},
            files or {},
        )

    def run(self, argv, workdir, timeout_s, log_name):
        self.calls.append(list(argv))
        (workdir / log_name).write_text(self.logs.get(log_name, ""))
        for rel, text in self.files.items():
            (workdir / rel).write_text(text)
        return self.outcomes.pop(0) if self.outcomes else RunOutcome(0)


@pytest.fixture
def f(tmp_path):
    def mk(name, text="x"):
        p = tmp_path / name
        p.write_text(text)
        return str(p)

    return mk


def test_meas_parser_needs_nonce_and_keeps_nan():
    t = f"WL_MEAS_{NONCE} a 1.5\nWL_MEAS_{NONCE} b nan\nWL_MEAS_ffffffffffffffff c 2\nWL_MEAS d 3\n"
    assert parse_wl_meas(t, NONCE)["a"] == 1.5
    m = parse_wl_meas(t, NONCE)
    assert set(m) == {"a", "b"} and m["b"] != m["b"]


def test_drc_parser():
    c, v = parse_wl_drc(
        "WL_DRC_COUNT 2\nWL_DRC met1 spacing < 0.14um | 10 20 30 40\nWL_DRC bad | 1 2\n"
    )
    assert c == 2 and len(v) == 1 and v[0]["bbox"]["x2"] == 30
    assert parse_wl_drc("nothing")[0] is None


def test_spice_ok_and_nonce_enforced(tmp_path, f):
    r = FakeRunner(logs={"sim.log": f"WL_MEAS_{NONCE} vout_v 1.2\n"})
    res = AnalogBackend(r, tmp_path / "w").spice(f("d.cir"), {"nonce": NONCE})
    assert res.status == "ok" and res.metrics == {"vout_v": 1.2}
    assert r.calls[0][:2] == ["ngspice", "-b"]
    r2 = FakeRunner(logs={"sim.log": "WL_MEAS vout_v 1.2\n"})
    assert AnalogBackend(r2, tmp_path / "w2").spice(f("d.cir"), {"nonce": NONCE}).status == "fail"


def test_spice_tamper_is_a_fail_not_a_merge(tmp_path, f):
    for i, extra in enumerate(
        [f"WL_MEAS_{NONCE} vout_v 1.2", "WL_MEAS_ffffffffffffffff vout_v 1.2", "WL_MEAS_x y"]
    ):
        r = FakeRunner(logs={"sim.log": f"WL_MEAS_{NONCE} vout_v 1.2\n{extra}\n"})
        res = AnalogBackend(r, tmp_path / f"w{i}").spice(f("d.cir"), {"nonce": NONCE})
        assert res.status == "fail" and res.violations[0]["kind"] == "tamper"


def test_spice_infra_error_and_bad_cfg(tmp_path, f):
    r = FakeRunner(outcomes=[RunOutcome(125)])
    assert AnalogBackend(r, tmp_path / "w").spice(f("d.cir"), {"nonce": NONCE}).status == "error"
    b = AnalogBackend(FakeRunner(), tmp_path / "w2")
    assert b.spice(f("d.cir"), {"nonce": "x"}).violations[0]["kind"] == "bad_input"
    assert b.spice(str(tmp_path / "nope"), {"nonce": NONCE}).violations[0]["kind"] == "bad_input"


def test_drc_clean_dirty_and_no_count_is_error(tmp_path, f):
    clean = FakeRunner(logs={"drc.log": "WL_DRC_COUNT 0\n"})
    assert AnalogBackend(clean, tmp_path / "a").drc(f("t.gds"), {"top": "ldo"}).status == "ok"
    dirty = FakeRunner(logs={"drc.log": "WL_DRC_COUNT 1\nWL_DRC m1.2 | 1 2 3 4\n"})
    r = AnalogBackend(dirty, tmp_path / "b").drc(f("t.gds"), {"top": "ldo"})
    assert r.status == "fail" and r.metrics["drc_count"] == 1 and r.violations[0]["rule"] == "m1.2"
    silent = FakeRunner(logs={"drc.log": "Magic crashed\n"})
    assert AnalogBackend(silent, tmp_path / "c").drc(f("t.gds"), {"top": "ldo"}).status == "error"


def test_drc_rejects_tcl_injection_in_top(tmp_path, f):
    r = FakeRunner()
    res = AnalogBackend(r, tmp_path / "w").drc(f("t.gds"), {"top": "x; exec rm -rf /"})
    assert res.status == "error" and r.calls == []


def test_lvs_match_mismatch_and_extract_failure(tmp_path, f):
    ext = {"ldo_extracted.spice": ".subckt ldo\n.ends\n"}
    ok = FakeRunner(logs={}, files=ext)
    b = AnalogBackend(ok, tmp_path / "a")
    # netgen writes the report; emulate by pre-seeding it through the fake's files
    ok.files["lvs.rpt"] = "Circuits match uniquely.\n"
    res = b.lvs(f("t.gds"), f("r.spice"), {"top": "ldo"})
    assert res.status == "ok" and res.metrics["lvs_match"] == 1.0
    assert ok.calls[0][:2] == ["ll", "magic"] and ok.calls[1][:4] == [
        "ll",
        "netgen",
        "-batch",
        "lvs",
    ]
    bad = FakeRunner(files={**ext, "lvs.rpt": "Netlists do not match.\n"})
    r = AnalogBackend(bad, tmp_path / "b").lvs(f("t.gds"), f("r.spice"), {"top": "ldo"})
    assert r.status == "fail" and r.violations[0]["kind"] == "lvs"
    none = FakeRunner()
    assert (
        AnalogBackend(none, tmp_path / "c").lvs(f("t.gds"), f("r.spice"), {"top": "ldo"}).status
        == "error"
    )


def test_xschem_and_openram(tmp_path, f):
    x = FakeRunner(files={"top.spice": ".subckt t\n.ends\n"})
    assert AnalogBackend(x, tmp_path / "a").xschem_netlist(f("a.sch"), {}).status == "ok"
    o = FakeRunner(files={})
    res = AnalogBackend(o, tmp_path / "b").openram(f("c.py"), {})
    assert res.status == "fail"
    assert o.calls[0][:2] == ["ll", "env"] and "/opt/openram/sram_compiler.py" in o.calls[0]


def test_lvs_property_errors_are_a_failure():
    from adapters.open.parsers import parse_netgen_lvs

    assert parse_netgen_lvs("Circuits match uniquely.\nNetlists match uniquely.\n")
    assert not parse_netgen_lvs(
        "Circuits match uniquely.\nThere were property errors.\nCells had property errors: x"
    )
    assert not parse_netgen_lvs("Circuits match uniquely.\nCircuit 1 contains 2 devices mismatch")


def test_lvs_hierarchical_report_is_judged_by_its_final_result():
    from adapters.open.parsers import parse_netgen_lvs

    # netgen 1.5.271 on an OpenRAM macro: subcells mismatch, get flattened, the top matches
    sub = "Subcircuit summary:\nNumber of nets: 687 **Mismatch**\nNetlists do not match.\n"
    top = "Subcircuit summary:\nCell pin lists are equivalent.\n\nFinal result: Circuits match uniquely.\n.\n"
    assert parse_netgen_lvs(sub + top)
    assert not parse_netgen_lvs(top + sub + "\nFinal result: Top level cell failed pin matching.\n")
    assert not parse_netgen_lvs(sub + top + "There were property errors.\n")

def test_lvs_hierarchical_report_is_judged_by_its_final_result():
    from adapters.open.parsers import parse_netgen_lvs

    # netgen 1.5.271 on an OpenRAM macro: subcells mismatch, get flattened, the top matches
    sub = "Subcircuit summary:\nNumber of nets: 687 **Mismatch**\nNetlists do not match.\n"
    top = "Subcircuit summary:\nCell pin lists are equivalent.\n\nFinal result: Circuits match uniquely.\n.\n"
    assert parse_netgen_lvs(sub + top)
    assert not parse_netgen_lvs(top + sub + "\nFinal result: Top level cell failed pin matching.\n")
    assert not parse_netgen_lvs(sub + top + "There were property errors.\n")


def test_drc_violation_list_is_capped_but_count_is_true(tmp_path, f):
    log = "\n".join(f"WL_DRC r | {i} 0 1 1" for i in range(500)) + "\nWL_DRC_COUNT 500\n"
    r = AnalogBackend(FakeRunner(logs={"drc.log": log}), tmp_path / "w").drc(
        f("t.gds"), {"top": "t"}
    )
    assert r.metrics["drc_count"] == 500 and len(r.violations) == 200


def test_conflicting_duplicate_measurement_is_nan_but_identical_repeat_is_fine():
    both = f"WL_MEAS_{NONCE} a 1\nWL_MEAS_{NONCE} a 2\n"
    assert parse_wl_meas(both, NONCE)["a"] != parse_wl_meas(both, NONCE)["a"]
    assert parse_wl_meas(f"WL_MEAS_{NONCE} a 1\nWL_MEAS_{NONCE} a 1\n", NONCE) == {"a": 1.0}
