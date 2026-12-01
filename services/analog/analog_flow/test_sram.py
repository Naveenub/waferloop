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
