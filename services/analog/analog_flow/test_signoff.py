"""Signoff chain with a fake sandbox: each way the P4 exit criterion can fail is a test."""

import re
import sys
from pathlib import Path

import pytest

from adapters.open.runner import DockerRunner, RunOutcome
from analog_flow.local import LocalNgspiceRunner
from analog_flow.signoff import mutate_reference, run_signoff
from analog_flow.spec import AnalogSpec

ROOT = Path(__file__).resolve().parents[3]
SKY = ROOT / "tools" / "analog" / "ldo_sky130.yaml"
PDK = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"
PINS = {
    "NGSPICE_APT_VERSION": "42+ds-3build1",
    "MAGIC_VERSION": "8.3.623",
    "NETGEN_VERSION": "1.5.316",
    "SKY130_PDK_HASH": PDK,
}
GOOD = {"vout_v": 1.2, "load_reg_mv": 5, "line_reg_mv_per_v": 1, "iq_ua": 10, "peaking_db": 1,
        "pm_deg": 60}  # fmt: skip


class FakeSandbox(DockerRunner):
    def __init__(
        self,
        magic="8.3.623",
        netgen="1.5.316",
        drc=0,
        lvs_ok=True,
        vacuous_lvs=False,
        pdk=PDK,
        ng_path="/usr/bin/ngspice",
        ng="42",
    ):
        super().__init__(image="fake", uid=1000, gid=1000)
        self.magic, self.netgen, self.drc = magic, netgen, drc
        self.lvs_ok, self.vacuous, self.pdk = lvs_ok, vacuous_lvs, pdk
        self.ng_path, self.ng = ng_path, ng

    def run(self, argv, workdir, timeout_s, log_name):
        a = list(argv)
        log = ""
        if a[0] == "ngspice":
            n = re.search(r"WL_MEAS_([a-f0-9]+)", (workdir / "deck.cir").read_text())[1]
            log = "\n".join(f"WL_MEAS_{n} {k} {v}" for k, v in GOOD.items())
        elif a[:3] == ["ll", "sh", "-c"]:
            log = f"{self.ng_path}\n" if self.ng_path else ""
        elif a[:3] == ["ll", "ngspice", "-v"]:
            log = f"ngspice-{self.ng} : Circuit level simulation program\n"
        elif a[:2] == ["ll", "cat"]:
            log = f"/opt/pdk/ciel/sky130/versions/{self.pdk}/sky130A\n" if self.pdk else ""
        elif a[:3] == ["ll", "magic", "--version"]:
            log = self.magic
        elif a[:2] == ["ll", "magic"] and (workdir / "drc.tcl").exists():
            log = f"WL_DRC_COUNT {self.drc}\n" + ("WL_DRC m1.2 | 1 2 3 4\n" if self.drc else "")
        elif a[:2] == ["ll", "magic"] and (workdir / "extract.tcl").exists():
            (workdir / "ldo_extracted.spice").write_text(".subckt ldo\n.ends\n")
        elif a[:2] == ["ll", "netgen"]:
            wrong = (
                "XM6 ibias ibias vss vss sky130_fd_pr__nfet_01v8 w=4 "
                in (workdir / "ref.spice").read_text()
            )  # doubled XM6/first MOS width
            same = (self.lvs_ok and not wrong) or self.vacuous
            (workdir / "lvs.rpt").write_text(
                "Circuits match uniquely.\n" if same else "Circuits do not match.\n"
            )
            log = f"Netgen {self.netgen} compiled on today\n"
        (workdir / log_name).write_text(log)
        return RunOutcome(0)


def layout_ok(d, runner):
    (d / "ldo.gds").write_bytes(b"gds")
    return d / "ldo.gds"


def go(tmp_path, runner=None, layout=layout_ok, pins=PINS):
    return run_signoff(
        AnalogSpec.from_yaml(SKY), runner or FakeSandbox(), tmp_path / "w", layout, pins
    )


def test_met_only_when_everything_holds(tmp_path):
    v = go(tmp_path)
    assert v.reasons == [] and v.exit_criterion_met
    assert v.stages["lvs_negative_control"].status == "ok"
    assert v.hashes["gds_sha256"] and v.environment["magic"] == "8.3.623"
    assert v.environment["pdk_revs"] == [PDK]


def test_mutation_changes_one_mos_width_only():
    t = (ROOT / "tools/analog/ldo/ldo.spice").read_text()
    m = mutate_reference(t)
    assert "XM6 ibias ibias vss vss sky130_fd_pr__nfet_01v8 w=4 l=1" in m
    assert m.replace("w=4 l=1 nf=1", "w=2 l=1 nf=1", 1) == t
    assert mutate_reference("XR1 a b c sky130_fd_pr__res_xhigh_po_0p69 w=0.69 l=1\n") is None


def test_surrogate_never_reaches_layout(tmp_path):
    called = []
    s = AnalogSpec.from_yaml(ROOT / "tools/analog/ldo_surrogate.yaml")
    v = run_signoff(s, FakeSandbox(), tmp_path / "w", lambda d, r: called.append(1), PINS)
    assert not v.exit_criterion_met and not called
    assert v.stages["layout"].status == "skipped"


def test_host_runner_is_refused_for_a_real_spec(tmp_path):
    v = go(tmp_path, runner=LocalNgspiceRunner())
    assert not v.exit_criterion_met and v.stages["layout"].status == "skipped"


def test_drc_violation_blocks(tmp_path):
    v = go(tmp_path, FakeSandbox(drc=3))
    assert not v.exit_criterion_met and v.stages["drc"].status == "fail"


def test_lvs_mismatch_blocks(tmp_path):
    assert not go(tmp_path, FakeSandbox(lvs_ok=False)).exit_criterion_met


def test_vacuous_lvs_is_caught_by_the_negative_control(tmp_path):
    v = go(tmp_path, FakeSandbox(vacuous_lvs=True))
    assert v.stages["lvs"].status == "ok" and not v.exit_criterion_met
    assert any("negative control" in r for r in v.reasons)


@pytest.mark.parametrize("kw", [{"magic": "8.3.709"}, {"netgen": "1.5.133"}, {"magic": ""}])
def test_unpinned_or_unreadable_tool_versions_block(tmp_path, kw):
    assert not go(tmp_path, FakeSandbox(**kw)).exit_criterion_met


@pytest.mark.parametrize(
    "kw", [{"ng_path": "/root/.nix/bin/ngspice"}, {"ng": "43"}, {"ng": ""}, {"ng_path": ""}]
)
def test_stand_in_ngspice_blocks(tmp_path, kw):
    v = go(tmp_path, FakeSandbox(**kw))
    assert not v.exit_criterion_met and any("ngspice" in r for r in v.reasons)


def test_missing_ngspice_pin_blocks(tmp_path):
    v = go(tmp_path, pins={k: x for k, x in PINS.items() if k != "NGSPICE_APT_VERSION"})
    assert not v.exit_criterion_met and any("ngspice" in r for r in v.reasons)


@pytest.mark.parametrize("pdk", ["1" * 40, "", PDK[:12]])
def test_other_unreadable_or_abbreviated_pdk_revision_blocks(tmp_path, pdk):
    v = go(tmp_path, FakeSandbox(pdk=pdk))
    assert not v.exit_criterion_met and any("PDK revision" in r for r in v.reasons)


def test_missing_pdk_pin_blocks(tmp_path):
    v = go(tmp_path, pins={k: x for k, x in PINS.items() if k != "SKY130_PDK_HASH"})
    assert not v.exit_criterion_met and any("PDK revision" in r for r in v.reasons)


def test_layout_failure_blocks_and_skips_checks(tmp_path):
    def boom(d, r):
        raise RuntimeError("magic exited 139")

    v = go(tmp_path, layout=boom)
    assert not v.exit_criterion_met and v.stages["drc"].status == "skipped"


def test_empty_gds_is_no_layout(tmp_path):
    def empty(d, r):
        (d / "ldo.gds").write_bytes(b"")
        return d / "ldo.gds"

    assert go(tmp_path, layout=empty).stages["layout"].status == "error"


def test_gen_layout_magic_runs_through_the_runner(tmp_path):
    sys.path.insert(0, str(ROOT / "tools/analog/ldo"))
    import gen_layout as gl

    class R:
        def __init__(self, code):
            self.code, self.argv = code, None

        def run(self, argv, workdir, t, log):
            self.argv = list(argv)
            return RunOutcome(self.code)

    ok = R(0)
    gl._magic("quit", tmp_path, ok)
    assert ok.argv[:3] == ["ll", "magic", "-dnull"] and ok.argv[-1] == "/work/s.tcl"
    with pytest.raises(RuntimeError):
        gl._magic("quit", tmp_path, R(139))
