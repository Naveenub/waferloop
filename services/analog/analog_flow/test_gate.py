import re
import shutil
from pathlib import Path

import pytest
import yaml

from adapters.open.runner import RunOutcome
from analog_flow.deck import NetlistLintError, lint_netlist
from analog_flow.gate import GateError, require_gate_pass, run_gate
from analog_flow.local import LocalNgspiceRunner
from analog_flow.spec import AnalogSpec

ROOT = Path(__file__).resolve().parents[3]
SURR = ROOT / "tools" / "analog" / "ldo_surrogate.yaml"
SKY = ROOT / "tools" / "analog" / "ldo_sky130.yaml"
needs_ngspice = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")


class FakeRunner:
    """Writes a canned log carrying the run's own nonce, read back from the generated deck."""

    def __init__(self, values=None, fail_corner=None, skip=()):
        self.values, self.fail_corner, self.skip = values or {}, fail_corner, set(skip)

    def run(self, argv, workdir, timeout_s, log_name):
        if self.fail_corner and self.fail_corner in str(workdir):
            return RunOutcome(124, timed_out=True)
        nonce = re.search(r"WL_MEAS_([a-f0-9]+)", (workdir / "deck.cir").read_text())[1]
        good = {
            "vout_v": 1.2,
            "load_reg_mv": 5,
            "line_reg_mv_per_v": 1,
            "iq_ua": 10,
            "peaking_db": 1,
            "pm_deg": 60,
        }
        good.update(self.values)
        lines = [f"WL_MEAS_{nonce} {k} {v}" for k, v in good.items() if k not in self.skip]
        (workdir / log_name).write_text("\n".join(lines))
        return RunOutcome(0)


def spec(tmp_path, **over):
    d = yaml.safe_load(SURR.read_text()) | over
    p = tmp_path / "s.yaml"
    for rel in ("ldo", "surrogate"):
        shutil.copytree(ROOT / "tools" / "analog" / rel, tmp_path / rel, dirs_exist_ok=True)
    p.write_text(yaml.safe_dump(d))
    return AnalogSpec.from_yaml(p)


def test_corner_grid_is_full():
    s = AnalogSpec.from_yaml(SURR)
    assert len(s.corners()) == 5 * 3 * 3
    assert len({c.name for c in s.corners()}) == 45


@needs_ngspice
def test_ldo_passes_all_corners_on_surrogate(tmp_path):
    r = run_gate(AnalogSpec.from_yaml(SURR), LocalNgspiceRunner(), tmp_path)
    assert r.passed, r.failures[:3]
    assert r.corners_run == r.corners_total == 45
    assert all(w["margin"] > 0 for w in r.worst.values())


@needs_ngspice
def test_surrogate_pass_never_unlocks_layout(tmp_path):
    r = run_gate(AnalogSpec.from_yaml(SURR), LocalNgspiceRunner(), tmp_path)
    assert r.passed and not r.layout_allowed
    with pytest.raises(GateError, match="surrogate"):
        require_gate_pass(r)


@needs_ngspice
def test_tight_limit_fails_real_simulation(tmp_path):
    s = spec(tmp_path, limits={"vout_v": {"min": 1.21, "max": 1.22}})
    r = run_gate(s, LocalNgspiceRunner(), tmp_path / "w")
    assert not r.passed and any(f["reason"] == "out_of_spec" for f in r.failures)


def test_fake_pass_and_layout_blocked_for_surrogate(tmp_path):
    r = run_gate(spec(tmp_path), FakeRunner(), tmp_path / "w")
    assert r.passed and r.layout_allowed is False


def test_out_of_spec_and_missing_and_nan_fail_closed(tmp_path):
    s = spec(tmp_path)
    assert not run_gate(s, FakeRunner({"iq_ua": 99}), tmp_path / "a").passed
    r = run_gate(s, FakeRunner(skip=["peaking_db"]), tmp_path / "b")
    assert not r.passed and {f["reason"] for f in r.failures} == {"missing"}
    r = run_gate(s, FakeRunner({"vout_v": "nan"}), tmp_path / "c")
    assert not r.passed and r.failures[0]["reason"] == "nonfinite"


def test_low_or_missing_phase_margin_fails_the_gate(tmp_path):
    s = spec(tmp_path)
    r = run_gate(s, FakeRunner({"pm_deg": 30}), tmp_path / "a")
    assert not r.passed and {f["reason"] for f in r.failures} == {"out_of_spec"}
    assert {f["metric"] for f in r.failures} == {"pm_deg"}
    r = run_gate(s, FakeRunner(skip=["pm_deg"]), tmp_path / "b")
    assert not r.passed and {(f["metric"], f["reason"]) for f in r.failures} == {
        ("pm_deg", "missing")
    }


def test_one_corner_that_did_not_run_fails_the_gate(tmp_path):
    r = run_gate(spec(tmp_path), FakeRunner(fail_corner="ss_m40c_162v"), tmp_path / "w")
    assert not r.passed and r.corners_run == r.corners_total - 1
    assert r.failures[0]["reason"] == "timeout"


def test_forged_measurement_without_nonce_is_ignored(tmp_path):
    class Forger(FakeRunner):
        def run(self, argv, workdir, timeout_s, log_name):
            (workdir / log_name).write_text("WL_MEAS vout_v 1.2")
            return RunOutcome(0)

    r = run_gate(spec(tmp_path), Forger(), tmp_path / "w")
    assert not r.passed and all(f["reason"] == "missing" for f in r.failures)


class Tamperer(FakeRunner):
    """Runs the canned good sim, then misbehaves the way a netlist that beat the lint could."""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode

    def run(self, argv, workdir, timeout_s, log_name):
        out = super().run(argv, workdir, timeout_s, log_name)
        deck = (workdir / "deck.cir").read_text()
        nonce = re.search(r"WL_MEAS_([a-f0-9]+)", deck)[1]
        log = workdir / log_name
        if self.mode == "foreign":
            log.write_text(log.read_text() + "\nWL_MEAS_deadbeefdeadbeef vout_v 1.2")
        elif self.mode == "duplicate_same_value":
            log.write_text(log.read_text() + f"\nWL_MEAS_{nonce} vout_v 1.2")
        elif self.mode == "undeclared":
            log.write_text(log.read_text() + f"\nWL_MEAS_{nonce} extra_metric 1")
        elif self.mode == "leak":
            (workdir / "stolen.txt").write_text(nonce)
        return out


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("foreign", "foreign_nonce"),
        ("duplicate_same_value", "duplicate_metric"),
        ("undeclared", "undeclared_metric"),
        ("leak", "nonce_in_stolen.txt"),
    ],
)
def test_tampering_fails_every_corner_closed(tmp_path, mode, reason):
    r = run_gate(spec(tmp_path), Tamperer(mode), tmp_path / "w")
    assert not r.passed and r.corners_run == 0
    assert all(reason in f["reason"] and f["reason"].startswith("tamper:") for f in r.failures)


def test_work_dir_keeps_no_live_nonce(tmp_path):
    r = run_gate(spec(tmp_path), FakeRunner(), tmp_path / "w")
    for deck in Path(r.work_dir).glob("*/deck.cir"):
        assert "WL_MEAS_" + "0" * 32 in deck.read_text()
        assert len(set(re.findall(r"WL_MEAS_([a-f0-9]{32})", deck.read_text()))) == 1


def test_local_runner_refused_for_pdk_spec():
    with pytest.raises(GateError):
        run_gate(AnalogSpec.from_yaml(SKY), LocalNgspiceRunner(), "/tmp/x")


def test_pdk_spec_not_surrogate_and_unlocks_layout_only_when_passed(tmp_path):
    s = AnalogSpec.from_yaml(SKY)
    assert not s.surrogate and s.spiceinit == "sky130" and s.lib.startswith("/opt/pdk/")
    r = run_gate(s, FakeRunner(), tmp_path)
    assert r.passed and r.layout_allowed
    require_gate_pass(r)
    bad = run_gate(s, FakeRunner({"vout_v": 0.0}), tmp_path)
    with pytest.raises(GateError):
        require_gate_pass(bad)


@pytest.mark.parametrize(
    "line",
    [
        ".control",
        ".endc",
        ".include /etc/passwd",
        ".lib x tt",
        ".end",
        "shell rm -rf /",
        "x1 a b c; ls",
    ],
)
def test_lint_rejects_directives_and_shell(line):
    with pytest.raises(NetlistLintError):
        lint_netlist(f".subckt t a b\n{line}\n.ends\n")


def test_lint_accepts_the_ldo_netlist():
    lint_netlist((ROOT / "tools/analog/ldo/ldo.spice").read_text())


def test_spec_rejects_path_escape_and_unsafe_lib(tmp_path):
    d = yaml.safe_load(SURR.read_text())
    with pytest.raises(ValueError):
        AnalogSpec(**(d | {"netlist": "../x.spice"}))
    with pytest.raises(ValueError):
        AnalogSpec(**(d | {"surrogate": False}))
    with pytest.raises(ValueError):
        AnalogSpec(**(d | {"lib": "/etc/passwd"}))
