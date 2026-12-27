from pathlib import Path

from adapters.open.runner import RunOutcome
from tools import signoff_smoke as s


def test_mutate_spice_doubles_the_first_width():
    t = ".subckt TOP A\nX0 A B C D sky130_fd_pr__nfet_01v8 w=1000000 l=150000\n.ends\n"
    m = s.mutate_spice(t)
    assert m is not None and "w=2e+06" in m and m != t
    assert s.mutate_spice(".subckt TOP\n.ends\n") is None


def test_box_scale_rejects_wrong_units():
    ok = [{"bbox": {"x1": 0.0, "y1": 0.0, "x2": 0.05, "y2": 1.0}}]
    assert s.box_scale_ok(ok)
    assert not s.box_scale_ok([{"bbox": {"x1": 0, "y1": 0, "x2": 10, "y2": 200}}])  # internal units
    assert not s.box_scale_ok(
        [{"bbox": {"x1": 0, "y1": 0, "x2": 0.0002, "y2": 0.004}}]
    )  # scaled twice
    assert not s.box_scale_ok([])


class DeadRunner:
    """Every tool 'runs' and writes nothing: the smoke must fail, never pass."""

    def run(self, argv, workdir, timeout_s, log_name):
        (workdir / log_name).write_text("")
        return RunOutcome(0, False)


def test_a_runner_that_produces_nothing_fails_every_stage(tmp_path: Path):
    chk = s.run(DeadRunner(), tmp_path)
    assert not chk.passed
    assert {r["check"] for r in chk.rows if not r["ok"]} >= {"gen_layouts", "odb_built"}


def test_smoke_scripts_are_the_backends_own():
    from adapters.open import signoff, signoff_scripts

    assert signoff.extract_tcl is signoff_scripts.extract_tcl
    assert signoff.drc_tcl is signoff_scripts.drc_tcl


def test_gencell_options_stay_on_the_gencell_command():
    """A bare newline ends a Tcl command, so a wrapped option list needs a backslash."""
    joined = s.GEN_TCL.replace("\\\n", " ")
    cmd = next(line for line in joined.splitlines() if line.startswith("magic::gencell"))
    assert "guard 1" in cmd and "compatible 0" in cmd


class ExtractingRunner(DeadRunner):
    """Magic 'writes' its layouts and netlist; netgen calls are recorded."""

    def __init__(self):
        self.netgen: list[list[str]] = []

    def run(self, argv, workdir, timeout_s, log_name):
        super().run(argv, workdir, timeout_s, log_name)
        if log_name == "gen.log":
            (workdir / log_name).write_text("WL_GEN_OK")
        elif log_name == "extract.log":
            (workdir / "TOP.spice").write_text(".subckt TOP A\nX0 A B C D nfet w=1 l=0.15\n.ends\n")
        elif argv[0] == "netgen":
            self.netgen.append(argv)
        return RunOutcome(0, False)


def test_lvs_never_compares_a_file_with_itself(tmp_path: Path):
    runner = ExtractingRunner()
    s.run(runner, tmp_path)
    pairs = [(a[3].split()[0], a[4].split()[0]) for a in runner.netgen]
    assert len(pairs) == 2 and all(a != b for a, b in pairs)
    assert (tmp_path / "ref.spice").read_text() == (tmp_path / "TOP.spice").read_text()
