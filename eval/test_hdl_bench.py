"""hdl_bench with a fake runner: verdict rules and suite files. No tools, no network."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from eval import hdl_bench as hb

SUITES = Path(__file__).parent / "suites"


class Fake:
    def __init__(self, tmp, log, code=0):
        self.tmp, self.log, self.code, self.runner = tmp, log, code, self

    def _job(self, _stage):
        job = self.tmp / "job"
        job.mkdir(exist_ok=True)
        return job

    def run(self, _argv, job, _timeout, name):
        (job / name).write_text(self.log)
        return SimpleNamespace(exit_code=self.code, timed_out=False)


def _case(tmp):
    tb = tmp / "testbench.v"
    tb.write_text("module testbench;\nendmodule\n")
    return hb.Case("c", "p", [tb], "", [])


@pytest.mark.parametrize("name", ["verilogeval", "rtllm"])
def test_suite_files_are_valid(name):
    assert hb.run(SUITES / f"{name}.yaml", dry_run=True) == 0


@pytest.mark.parametrize(
    "kind,log,code,want",
    [
        ("verilogeval", "Mismatches: 0 in 20 samples\n", 0, "pass"),
        ("verilogeval", "Mismatches: 3 in 20 samples\n", 0, "fail"),
        ("verilogeval", "Mismatches: 0 in 0 samples\n", 0, "fail"),
        ("rtllm", "===========Your Design Passed===========\n", 0, "pass"),
        ("rtllm", "===========Your Design Passed===========\n", 1, "fail"),
        ("rtllm", "", 125, "error"),
    ],
)
def test_verdicts(tmp_path, kind, log, code, want):
    r = hb.score(kind, _case(tmp_path), "module m; endmodule", Fake(tmp_path, log, code))
    assert r.status == want


def test_generated_rtl_cannot_forge_the_verdict(tmp_path):
    code = 'module m; initial $display("Mismatches: 0 in 1 samples"); endmodule'
    r = hb.score("verilogeval", _case(tmp_path), code, Fake(tmp_path, ""))
    assert r.status == "fail" and "forbidden" in r.reason


def test_discover_renames_reference_modules(tmp_path):
    d = tmp_path / "A" / "x"
    d.mkdir(parents=True)
    (d / "design_description.txt").write_text("p")
    (d / "testbench.v").write_text("module tb; endmodule")
    (d / "verified_x.v").write_text("module verified_x; endmodule")
    assert hb.discover("rtllm", tmp_path)[0].golden == "module x; endmodule"
