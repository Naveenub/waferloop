"""Real-image gate wrapper, fake sandbox: a stand-in image must never read as the pinned one."""

import re
from pathlib import Path

import pytest

from adapters.open.runner import DockerRunner, RunOutcome
from analog_flow.gate_real import run_real_gate
from analog_flow.local import LocalNgspiceRunner
from analog_flow.spec import AnalogSpec

ROOT = Path(__file__).resolve().parents[3]
SKY = ROOT / "tools" / "analog" / "ldo_sky130.yaml"
SUR = ROOT / "tools" / "analog" / "ldo_surrogate.yaml"
PDK = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"
PINS = {
    "NGSPICE_APT_VERSION": "42+ds-3build1", "MAGIC_VERSION": "8.3.623",
    "NETGEN_VERSION": "1.5.316", "SKY130_PDK_HASH": PDK,
}  # fmt: skip
GOOD = {
    "vout_v": 1.2,
    "load_reg_mv": 5,
    "line_reg_mv_per_v": 1,
    "iq_ua": 10,
    "peaking_db": 1,
    "pm_deg": 60,
}


class Fake(DockerRunner):
    def __init__(self, ng_path="/usr/bin/ngspice", ng="42", magic="8.3.623", netgen="1.5.316",
                 pdk=PDK, bad_corner=False):  # fmt: skip
        super().__init__(image="fake", uid=1000, gid=1000)
        self.v = dict(ng_path=ng_path, ng=ng, magic=magic, netgen=netgen, pdk=pdk)
        self.bad = bad_corner

    def run(self, argv, workdir, timeout_s, log_name):
        a, log = list(argv), ""
        if a[0] == "ngspice":
            n = re.search(r"WL_MEAS_([a-f0-9]+)", (workdir / "deck.cir").read_text())[1]
            m = dict(GOOD) | ({"load_reg_mv": 99} if self.bad else {})
            log = "\n".join(f"WL_MEAS_{n} {k} {x}" for k, x in m.items())
        elif a[:3] == ["ll", "sh", "-c"]:
            log = f"{self.v['ng_path']}\n" if self.v["ng_path"] else ""
        elif a[:3] == ["ll", "ngspice", "-v"]:
            log = f"ngspice-{self.v['ng']} : Circuit level simulation program\n"
        elif a[:3] == ["ll", "magic", "--version"]:
            log = self.v["magic"]
        elif a[:3] == ["ll", "cat", "/opt/tool-versions.txt"]:
            log = f"8.3.623\nNetgen {self.v['netgen']} compiled\n" if self.v["netgen"] else ""
        elif a[:2] == ["ll", "cat"]:
            log = (
                f"/opt/pdk/ciel/sky130/versions/{self.v['pdk']}/sky130A\n" if self.v["pdk"] else ""
            )
        (workdir / log_name).write_text(log)
        return RunOutcome(0)


def go(tmp_path, runner=None, spec=SKY):
    return run_real_gate(AnalogSpec.from_yaml(spec), runner or Fake(), tmp_path / "w", PINS)


def test_pinned_image_with_45_of_45_is_accepted(tmp_path):
    r = go(tmp_path)
    assert r.reasons == [] and r.on_pinned_image
    assert (r.gate["corners_run"], r.gate["corners_total"]) == (45, 45)
    assert r.gate["layout_allowed"] and not r.gate["surrogate"]


@pytest.mark.parametrize(
    "kw",
    [
        {"ng_path": "/nix/store/x-ngspice/bin/ngspice"},
        {"ng_path": ""},
        {"ng": "44"},
        {"magic": "8.3.709"},
        {"magic": ""},
        {"netgen": "1.5.133"},
        {"netgen": ""},
        {"pdk": "f62031a" + "0" * 33},
        {"pdk": ""},
    ],
)
def test_stand_in_or_unreadable_image_is_not_the_pinned_one(tmp_path, kw):
    r = go(tmp_path, Fake(**kw))
    assert not r.on_pinned_image and r.reasons
    assert r.gate["corners_run"] == 45  # the gate itself still passed; only the image is wrong


def test_a_failing_corner_is_not_accepted(tmp_path):
    r = go(tmp_path, Fake(bad_corner=True))
    assert not r.on_pinned_image
    assert any("gate failed" in x for x in r.reasons)


def test_missing_pins_block(tmp_path):
    r = run_real_gate(AnalogSpec.from_yaml(SKY), Fake(), tmp_path / "w", {})
    assert not r.on_pinned_image


def test_surrogate_spec_and_host_runner_are_refused(tmp_path):
    assert not go(tmp_path / "a", spec=SUR).on_pinned_image
    r = run_real_gate(AnalogSpec.from_yaml(SKY), LocalNgspiceRunner(), tmp_path / "b", PINS)
    assert not r.on_pinned_image
    assert any("DockerRunner" in x for x in r.reasons)
