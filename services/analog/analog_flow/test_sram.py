import pytest

from adapters.open.runner import DockerRunner, RunOutcome
from analog_flow.openram_cfg import OpenRamCfg
from analog_flow.sram import SRAM_REV_FILE, compile_sram, run_sram_signoff


class FakeRunner:
    def __init__(self, outcome=0, files=None):
        self.calls, self.outcome, self.files = [], outcome, files or {}

    def run(self, argv, workdir, timeout_s, log_name):
        self.calls.append((list(argv), timeout_s))
        (workdir / log_name).write_text("")
        # the config the backend staged must be the rendered OpenRAM config
        self.staged = (workdir / "config.py").read_text()
        for rel, text in self.files.items():
            (workdir / rel).write_text(text)
        return RunOutcome(self.outcome)


CFG = OpenRamCfg(name="sram_16x16", word_size=16, num_words=16)


def test_compile_renders_config_and_runs_openram(tmp_path):
    r = FakeRunner(files={"out/sram_16x16.gds": "g", "out/sram_16x16.lef": "l"})
    res = compile_sram(CFG, r, tmp_path, timeout_s=120)
    assert res.status == "ok" and {"gds", "lef", "log"} <= set(res.artifacts)
    argv, timeout = r.calls[0]
    assert "/opt/openram/sram_compiler.py" in argv and timeout == 120
    assert 'output_name = "sram_16x16"' in r.staged and "word_size = 16" in r.staged


def test_compile_without_macro_is_a_failure(tmp_path):
    res = compile_sram(CFG, FakeRunner(), tmp_path)
    assert res.status == "fail"
    assert compile_sram(CFG, FakeRunner(outcome=127), tmp_path).status == "error"


PDK = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"
OPENRAM, CELLS = (
    "2f7b3866418ac1ce17ad959207a1489033d8c577",
    "fc63b12883b4bf458ee8c756ba64c37063e1ffb9",
)
PINS = {
    "MAGIC_VERSION": "8.3.623", "NETGEN_VERSION": "1.5.316", "SKY130_PDK_HASH": PDK,
    "OPENRAM_SHA": OPENRAM, "SRAM_LIB_SHA": CELLS,
}  # fmt: skip
STEPS = (
    "Finished reading gds sram_16x16.gds\nFinished loading cell sram_16x16\nFinished extract\n"
    "Finished ext2spice\nFinished loading cell sram_16x16\nFinished expanding\n"
    "Finished drc check\nFinished drc catchup\n"
)
CELL = "sky130_fd_bd_sram__cell"
SP = f".subckt sram_16x16 a b\nX1 a b {CELL}\nX2 a b {CELL}\n.ends\n"
LVS_CMD = (
    "lvs {sram_16x16.spice sram_16x16} {/work/out/sram_16x16.sp sram_16x16} "
    "setup.tcl sram_16x16.lvs.report -full -json\n"
)


class SignoffRunner(DockerRunner):
    """Fake image: OpenRAM run writes the macro and scripts; each script run writes output."""

    def __init__(
        self, drc=STEPS + "Total DRC errors found: 0\n", lvs="Circuits match uniquely.\n",
        scripts=True, mag=True, neg="reject", magic="8.3.623", netgen="1.5.316", pdk=PDK,
        revs=(OPENRAM, CELLS),
    ):  # fmt: skip
        super().__init__(image="fake", uid=1000, gid=1000)
        self.calls, self.drc, self.lvs, self.scripts, self.mag = [], drc, lvs, scripts, mag
        self.neg, self.magic, self.netgen, self.pdk, self.revs = neg, magic, netgen, pdk, revs
        self.neg_ref = None

    def run(self, argv, workdir, timeout_s, log_name):
        self.calls.append(list(argv))
        log = self.drc if log_name == "sram_drc.log" else ""
        out = workdir / "out"
        if "/opt/openram/sram_compiler.py" in argv:
            (out / "sram_16x16.gds").write_text("g")
            (out / "sram_16x16.sp").write_text(SP)
            (out / "setup.tcl").write_text("#")
            for s in ("ext", "drc", "lvs") if self.scripts else ():
                body = LVS_CMD if s == "lvs" else ""
                if s == "drc":
                    body = f"cp /opt/openram/technology/sky130/maglef_lib/{CELL}.mag .\n"
                (out / f"run_{s}.sh").write_text("#!/bin/sh\n" + body)
        elif argv[:3] == ["ll", "sh", "-c"] and "run_ext.sh" in argv[3]:
            if self.mag:
                (out / "sram_16x16.mag").write_text("m")
                (out / "sram_16x16.spice").write_text(".subckt sram_16x16\n.ends\n")
        elif argv[:3] == ["ll", "sh", "-c"] and "out_neg" in argv[3]:
            neg = workdir / "out_neg"
            assert "/work/out_neg/" in (neg / "run_lvs.sh").read_text()
            self.neg_ref = (neg / "sram_16x16.sp").read_text()
            reports = {
                "reject": "Final result: Netlists do not match.\n",
                "match": "Final result: Circuits match uniquely.\n",
                "crash": "",
            }
            rep = reports[self.neg]
            (neg / "sram_16x16.lvs.report").write_text(rep)
        elif log_name == "sram_lvs.log":
            log = f"Netgen {self.netgen} compiled on today\n"
            if self.lvs is not None:
                (out / "sram_16x16.lvs.report").write_text(self.lvs)
        elif argv[:3] == ["ll", "magic", "--version"]:
            log = self.magic
        elif argv[:3] == ["ll", "cat", SRAM_REV_FILE]:
            log = "\n".join(self.revs)
        elif argv[:2] == ["ll", "cat"]:
            log = f"/opt/pdk/ciel/sky130/versions/{self.pdk}/sky130A\n"
        (workdir / log_name).write_text(log)
        return RunOutcome(0)


def _signoff(tmp_path, **kw):
    r = SignoffRunner(**kw)
    return r, compile_sram(CFG, r, tmp_path, signoff=True)


def test_signoff_clean_needs_zero_drc_and_unique_lvs_match(tmp_path):
    r, res = _signoff(tmp_path)
    assert res.status == "ok" and res.metrics == {"sram_drc_count": 0.0, "sram_lvs_match": 1.0}
    assert {"sram_drc", "sram_lvs", "lvs_report", "gds"} <= set(res.artifacts)
    assert "check_lvsdrc = True" in (next(tmp_path.glob("openram-*/config.py"))).read_text()
    # `-n` would override check_lvsdrc = True and OpenRAM would write no scripts
    assert "-n" not in r.calls[0]
    # DRC runs in the sandbox via the image's `ll`, in the macro's out dir, ext before drc
    assert r.calls[1][:3] == ["ll", "sh", "-c"] and "run_ext.sh && sh ./run_drc.sh" in r.calls[1][3]


def test_signoff_drc_errors_or_lvs_mismatch_fail(tmp_path):
    _, res = _signoff(tmp_path / "a", drc=STEPS + "Total DRC errors found: 190500\n")
    assert res.status == "fail" and res.metrics["sram_drc_count"] == 190500.0
    _, res = _signoff(tmp_path / "b", lvs="Netlists do not match.\n")
    assert res.status == "fail" and res.metrics["sram_lvs_match"] == 0.0


def test_signoff_missing_evidence_is_an_error_never_clean(tmp_path):
    assert _signoff(tmp_path / "a", drc=STEPS)[1].status == "error"  # no total line
    assert _signoff(tmp_path / "b", lvs=None)[1].status == "error"  # no LVS report
    assert _signoff(tmp_path / "c", scripts=False)[1].status == "error"  # OpenRAM wrote no scripts


def test_a_zero_count_without_proof_the_macro_was_checked_is_not_clean(tmp_path):
    # run_drc.sh prints a total of 0 for a cell that never loaded (no .mag exists)
    zero = "Total DRC errors found: 0\n"
    for n, (kw, why) in enumerate(
        [
            ({"mag": False}, "sram_16x16.mag"),  # run_ext.sh wrote nothing
            ({"drc": zero}, "missing or out of order"),  # no step markers at all
            ({"drc": STEPS.replace("Finished drc catchup\n", "") + zero}, "drc catchup"),
            ({"drc": "Cannot open file x.gds\n" + STEPS + zero}, "Cannot open"),
            ({"drc": zero + STEPS}, "before the last drc catchup"),
            (
                {"drc": STEPS.replace("loading cell sram_16x16", "loading cell other") + zero},
                "never loaded",
            ),
        ]
    ):
        res = _signoff(tmp_path / str(n), **kw)[1]
        assert res.status == "error", kw
        assert why in res.violations[0]["message"], (kw, res.violations)
        assert "sram_drc_count" not in res.metrics


def test_no_signoff_leaves_check_off_and_runs_only_openram(tmp_path):
    r = SignoffRunner()
    res = compile_sram(CFG, r, tmp_path)
    assert res.status == "ok" and len(r.calls) == 1 and "sram_drc" not in res.artifacts
    assert "check_lvsdrc = False" in (next(tmp_path.glob("openram-*/config.py"))).read_text()
    assert r.calls[0][-1] == "-n"


def _verdict(tmp_path, **kw):
    r = SignoffRunner(**kw)
    return r, run_sram_signoff(CFG, r, tmp_path / "w", pins=PINS)


def test_verdict_met_only_when_everything_holds(tmp_path):
    r, v = _verdict(tmp_path)
    assert v.reasons == [] and v.exit_criterion_met
    assert {k: s.status for k, s in v.stages.items()} == {
        "compile": "ok", "drc": "ok", "lvs": "ok", "lvs_negative_control": "ok",
    }  # fmt: skip
    assert v.environment["blackbox_cells"] == ["sky130_fd_bd_sram__cell"]
    assert v.environment["magic"] == "8.3.623" and v.environment["netgen"] == "1.5.316"
    assert v.environment["pdk_revs"] == [PDK] and v.environment["sram_revs"] == [OPENRAM, CELLS]
    assert v.hashes["gds_sha256"]
    # the control reference lost exactly the first device of the macro and nothing else
    assert r.neg_ref == ".subckt sram_16x16 a b\nX2 a b sky130_fd_bd_sram__cell\n.ends\n"


def test_verdict_not_met_names_every_reason(tmp_path):
    _, v = _verdict(tmp_path / "a", drc=STEPS + "Total DRC errors found: 190500\n")
    assert not v.exit_criterion_met and v.stages["drc"].status == "fail"
    _, v = _verdict(tmp_path / "b", lvs="Netlists do not match.\n")
    assert not v.exit_criterion_met and v.stages["lvs"].status == "fail"
    _, v = _verdict(tmp_path / "c", mag=False)
    assert not v.exit_criterion_met and v.stages["drc"].status == "error"
    _, v = _verdict(tmp_path / "d", scripts=False)
    assert not v.exit_criterion_met and v.stages["compile"].status == "ok"


def test_vacuous_lvs_is_caught_by_the_negative_control(tmp_path):
    for neg in ("match", "crash"):  # wrong reference matched, or no comparison happened
        _, v = _verdict(tmp_path / neg, neg=neg)
        assert not v.exit_criterion_met and v.stages["lvs"].status == "ok"
        assert v.stages["lvs_negative_control"].status == "error"


@pytest.mark.parametrize(
    "kw",
    [
        {"magic": "8.3.709"}, {"magic": ""}, {"netgen": "1.5.133"}, {"netgen": ""},
        {"pdk": "0" * 40}, {"revs": ()}, {"revs": (OPENRAM,)}, {"revs": ("1" * 40, CELLS)},
    ],
)  # fmt: skip
def test_verdict_needs_pinned_tools_pdk_and_sources(tmp_path, kw):
    _, v = _verdict(tmp_path, **kw)
    assert not v.exit_criterion_met and v.reasons


def test_verdict_needs_every_pin_in_the_lock(tmp_path):
    for k in PINS:
        r = SignoffRunner()
        v = run_sram_signoff(CFG, r, tmp_path / k, pins={x: y for x, y in PINS.items() if x != k})
        assert not v.exit_criterion_met, k


def test_verdict_refuses_an_unsandboxed_runner(tmp_path):
    class Plain:  # satisfies the Runner protocol but is not the DockerRunner sandbox
        def __init__(self):
            self.inner = SignoffRunner()

        def run(self, *a):
            return self.inner.run(*a)

    v = run_sram_signoff(CFG, Plain(), tmp_path, pins=PINS)
    assert not v.exit_criterion_met and "runner is not the sandboxed DockerRunner" in v.reasons


def test_drop_first_device_keeps_continuations_and_other_subckts():
    from adapters.open.analog import drop_first_device

    sp = ".subckt a\nM1 x\n.ends\n.subckt top p\nX1 p\n+ more\nX2 p\n.ends\n"
    assert drop_first_device(sp) == ".subckt a\nM1 x\n.ends\n.subckt top p\nX2 p\n.ends\n"
    assert drop_first_device(".subckt top\n.ends\n") is None
