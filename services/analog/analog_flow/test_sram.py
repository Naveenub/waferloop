from adapters.open.runner import RunOutcome
from analog_flow.openram_cfg import OpenRamCfg
from analog_flow.sram import compile_sram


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


class SignoffRunner:
    """Fake image: OpenRAM run writes the macro and scripts; each script run writes output."""

    def __init__(
        self, drc="Total DRC errors found: 0\n", lvs="Circuits match uniquely.\n", scripts=True
    ):
        self.calls, self.drc, self.lvs, self.scripts = [], drc, lvs, scripts

    def run(self, argv, workdir, timeout_s, log_name):
        self.calls.append(list(argv))
        (workdir / log_name).write_text(self.drc if log_name == "sram_drc.log" else "")
        out = workdir / "out"
        if "/opt/openram/sram_compiler.py" in argv:
            (out / "sram_16x16.gds").write_text("g")
            for s in ("ext", "drc", "lvs") if self.scripts else ():
                (out / f"run_{s}.sh").write_text("#!/bin/sh\n")
        elif log_name == "sram_lvs.log" and self.lvs is not None:
            (out / "sram_16x16.lvs.report").write_text(self.lvs)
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
    _, res = _signoff(tmp_path / "a", drc="Total DRC errors found: 190500\n")
    assert res.status == "fail" and res.metrics["sram_drc_count"] == 190500.0
    _, res = _signoff(tmp_path / "b", lvs="Netlists do not match.\n")
    assert res.status == "fail" and res.metrics["sram_lvs_match"] == 0.0


def test_signoff_missing_evidence_is_an_error_never_clean(tmp_path):
    assert _signoff(tmp_path / "a", drc="Finished DRC\n")[1].status == "error"  # no total line
    assert _signoff(tmp_path / "b", lvs=None)[1].status == "error"  # no LVS report
    assert _signoff(tmp_path / "c", scripts=False)[1].status == "error"  # OpenRAM wrote no scripts


def test_no_signoff_leaves_check_off_and_runs_only_openram(tmp_path):
    r = SignoffRunner()
    res = compile_sram(CFG, r, tmp_path)
    assert res.status == "ok" and len(r.calls) == 1 and "sram_drc" not in res.artifacts
    assert "check_lvsdrc = False" in (next(tmp_path.glob("openram-*/config.py"))).read_text()
    assert r.calls[0][-1] == "-n"
