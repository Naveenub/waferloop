"""`make analog-gate-sky130`: the 45-corner gate, accepted only on the pinned tool image.

The gate (`gate.run_gate`) cannot tell which image it ran on, so a 45/45 on a stand-in image
(Ubuntu + apt ngspice + loose fd_pr models) looks like one on the real image. This wrapper runs the
gate through the sandboxed `DockerRunner`, then probes the image the corners ran on and reports
`on_pinned_image` only when all of these hold (every reason is listed otherwise):

* the real (non-surrogate) spec ran all 45 corners and the gate unlocked layout;
* the runner is the sandboxed `DockerRunner`;
* ngspice under `ll` is `/usr/bin/ngspice` 42 (`NGSPICE_APT_VERSION`);
* Magic and Netgen are the pinned versions and the baked sky130A is the pinned open_pdks revision
  (`SKY130_PDK_HASH` in `/opt/pdk/wl-pdk-rev.txt`): the LibreLane/ciel build, not a stand-in.

An unreadable probe counts as a mismatch. Exit 0 met, 1 ran but not met, 2 preflight failed
(image not built; nothing recorded). The record (`analog_gate_sky130.json`) is what the P4
checklist cites.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from adapters.open.runner import DockerRunner, Runner
from analog_flow.gate import GateError, GateResult, run_gate
from analog_flow.signoff import (
    _NETGEN,
    _VERSION,
    LOCK,
    ROOT,
    _pdk_revs,
    _probe,
    read_lock,
)
from analog_flow.spec import AnalogSpec

TOOL_VERSIONS_FILE = "/opt/tool-versions.txt"
EXPECTED_CORNERS = 45  # 5 process x 3 temp x 3 supply
_NGSPICE = re.compile(r"ngspice-(\d+)")


class GateRecord(BaseModel):
    block: str
    on_pinned_image: bool = False
    reasons: list[str] = Field(default_factory=list)
    gate: dict = Field(default_factory=dict)
    environment: dict = Field(default_factory=dict)


def probe_image(runner: Runner, root: Path, pins: dict[str, str]) -> tuple[dict, list[str]]:
    """What the image really is, and why it is not the pinned one (empty list = pinned)."""
    why: list[str] = []
    env: dict = {}
    ng_path = _probe(
        runner, root / "p_ngpath", ["ll", "sh", "-c", "command -v ngspice"], "ngspice.path",
        re.compile(r"(/\S+/ngspice)\s*$", re.M),
    )  # fmt: skip
    ng_ver = _probe(runner, root / "p_ngver", ["ll", "ngspice", "-v"], "ngspice.ver", _NGSPICE)
    magic = _probe(runner, root / "p_magic", ["ll", "magic", "--version"], "magic.ver", _VERSION)
    netgen = _probe(
        runner, root / "p_tv", ["ll", "cat", TOOL_VERSIONS_FILE], "tool-versions.txt", _NETGEN
    )
    pdk = _pdk_revs(runner, root / "p_pdk")
    env |= {
        "ngspice_path": ng_path, "ngspice_major": ng_ver, "magic": magic, "netgen": netgen,
        "pdk_revs": pdk,
    }  # fmt: skip
    if ng_path != "/usr/bin/ngspice":
        why.append(f"ngspice resolves to {ng_path!r}, not /usr/bin/ngspice")
    apt = pins.get("NGSPICE_APT_VERSION", "")
    want = apt.split("+", 1)[0] if apt else ""
    if not want or ng_ver != want:
        why.append(f"ngspice major {ng_ver!r} != pinned {want!r}")
    for key, got, label in (
        ("MAGIC_VERSION", magic, "magic"),
        ("NETGEN_VERSION", netgen, "netgen"),
    ):
        if not pins.get(key) or got != pins[key]:
            why.append(f"{label} {got!r} != pinned {pins.get(key)!r}")
    if not pins.get("SKY130_PDK_HASH") or pins["SKY130_PDK_HASH"] not in pdk:
        why.append(
            f"sky130A PDK revision {pdk!r} does not include pinned {pins.get('SKY130_PDK_HASH')!r}"
        )
    return env, why


def run_real_gate(
    spec: AnalogSpec, runner: Runner, work_root: Path | str, pins: dict[str, str] | None = None
) -> GateRecord:
    pins = read_lock() if pins is None else pins
    root = Path(work_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    rec = GateRecord(block=spec.block)
    why = rec.reasons
    rec.environment = {"runner": type(runner).__name__, "image": getattr(runner, "image", None)}
    if spec.surrogate:
        why.append("spec is a surrogate, not the SKY130 PDK spec")
    if not isinstance(runner, DockerRunner):
        why.append("runner is not the sandboxed DockerRunner")
    try:
        gate: GateResult = run_gate(spec, runner, root / "gate")
    except GateError as e:
        why.append(f"gate: {e}")
        return rec
    rec.gate = {
        "passed": gate.passed, "layout_allowed": gate.layout_allowed, "surrogate": gate.surrogate,
        "corners_run": gate.corners_run, "corners_total": gate.corners_total,
        "failures": gate.failures[:20], "worst": gate.worst, "config_hash": gate.config_hash,
    }  # fmt: skip
    if gate.corners_total != EXPECTED_CORNERS or gate.corners_run != gate.corners_total:
        n = EXPECTED_CORNERS
        why.append(f"corners run {gate.corners_run}/{gate.corners_total}, expected {n}/{n}")
    if not gate.passed:
        why.append(f"gate failed: {len(gate.failures)} failure(s)")
    if not gate.layout_allowed or gate.surrogate:
        why.append("gate did not unlock layout on a real (non-surrogate) spec")
    # probe after the sweep: the corners and the probes run on the same image tag
    env, env_why = probe_image(runner, root, pins)
    rec.environment |= env | {"pins": {k: pins.get(k) for k in (
        "BASE_IMAGE_DIGEST", "NGSPICE_APT_VERSION", "MAGIC_VERSION", "NETGEN_VERSION",
        "SKY130_PDK_HASH")}}  # fmt: skip
    why.extend(env_why)
    rec.on_pinned_image = not why
    return rec


def _image_id(image: str) -> str | None:
    p = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, text=True
    )
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default=str(ROOT / "tools/analog/ldo_sky130.yaml"))
    ap.add_argument("--out", default="analog_gate_sky130.json")
    ap.add_argument("--work-root", default="work/analog-gate-sky130")
    a = ap.parse_args(argv)
    spec = AnalogSpec.from_yaml(a.spec)
    if spec.surrogate:
        print("analog-gate-sky130 needs a PDK spec, not a surrogate", file=sys.stderr)
        return 2
    runner = DockerRunner(cpus=2, memory="4g")
    image_id = _image_id(runner.image)
    if image_id is None:
        print(f"image {runner.image} not built: run `make image`", file=sys.stderr)
        return 2
    rec = run_real_gate(spec, runner, a.work_root, read_lock(LOCK))
    rec.environment["image_id"] = image_id
    Path(a.out).write_text(json.dumps(rec.model_dump(), indent=2))
    print(json.dumps({"on_pinned_image": rec.on_pinned_image, "reasons": rec.reasons}, indent=2))
    return 0 if rec.on_pinned_image else 1


if __name__ == "__main__":
    sys.exit(main())
