"""P4 exit chain: sim gate -> layout -> DRC -> LVS, recorded as one verdict.

`run_signoff` is the only place that says "an analog block went through sim and DRC/LVS". It reports `exit_criterion_met`
only when all of these hold, and lists every reason otherwise:

* the real (non-surrogate) corner gate passed and unlocked layout (`require_gate_pass`);
* the layout was generated through the same sandboxed `DockerRunner` as the checks, not on the host;
* Magic DRC reports 0 violations and Netgen LVS matches uniquely against the exact netlist the gate simulated (its sha256
  is taken before the gate and again at the end; a change fails the run);
* an LVS negative control (reference with one device width doubled) is rejected, so a vacuous LVS cannot pass;
* the gate ran all 45 corners, and ngspice under `ll` is `/usr/bin/ngspice` at the pinned major (`NGSPICE_APT_VERSION`):
  the corners must have run on the pinned image, not a stand-in with the right Magic;
* Magic (and Netgen, when `NETGEN_VERSION` is set) report the versions pinned in `images/tools.lock.env`. An unreadable
  version is a mismatch;
* the baked sky130A PDK is the pinned open_pdks revision (`SKY130_PDK_HASH`, recorded by the image build in
  `/opt/pdk/wl-pdk-rev.txt`). A missing pin, an unreadable record or another revision is a mismatch: a pass on some other
  PDK build is not a pass on the pinned image.

`python -m analog_flow.signoff` exits 0 met, 1 ran but not met, 2 preflight failed (nothing recorded).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field

from adapters.open.analog import AnalogBackend
from adapters.open.backend import _local_path
from adapters.open.runner import DockerRunner, Runner
from analog_flow.gate import GateError, require_gate_pass, run_gate
from analog_flow.spec import AnalogSpec

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / "images" / "tools.lock.env"
LayoutFn = Callable[[Path, Runner], Path]
_VERSION = re.compile(r"\b(\d+\.\d+\.\d+)\b")
_NETGEN = re.compile(r"Netgen\s+(\d+\.\d+\.\d+)")
_NGSPICE = re.compile(r"ngspice-(\d+)")
EXPECTED_CORNERS = 45  # 5 process x 3 temp x 3 supply
_REV40 = re.compile(r"\b([0-9a-f]{40})\b")
PDK_REV_FILE = "/opt/pdk/wl-pdk-rev.txt"
_MOS_W = re.compile(r"^(X\S+\s.*sky130_fd_pr__[np]fet\S*\s.*?\bw=)([0-9.]+)", re.M)


class Stage(BaseModel):
    status: str  # ok | fail | error | skipped
    detail: dict = Field(default_factory=dict)


class Verdict(BaseModel):
    block: str
    spec_config_hash: str = ""
    exit_criterion_met: bool = False
    reasons: list[str] = Field(default_factory=list)
    stages: dict[str, Stage] = Field(default_factory=dict)
    environment: dict = Field(default_factory=dict)
    hashes: dict[str, str] = Field(default_factory=dict)


def read_lock(path: Path = LOCK) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in path.read_text().splitlines():
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, v = ln.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _probe(runner: Runner, d: Path, argv: list[str], log: str, pat: re.Pattern) -> str | None:
    d.mkdir(parents=True, exist_ok=True)
    out = runner.run(argv, d, 60, log)
    if out.timed_out or out.exit_code != 0:
        return None
    m = pat.search((d / log).read_text(errors="replace"))
    return m[1] if m else None


def _pdk_revs(runner: Runner, d: Path) -> list[str]:
    """Every 40-hex revision named in the image's PDK record; empty when it cannot be read."""
    d.mkdir(parents=True, exist_ok=True)
    out = runner.run(["ll", "cat", PDK_REV_FILE], d, 60, "pdk.rev")
    if out.timed_out or out.exit_code != 0:
        return []
    return _REV40.findall((d / "pdk.rev").read_text(errors="replace"))


def mutate_reference(netlist: str) -> str | None:
    """Same netlist with the first MOS width doubled; None when no width could be changed."""
    m = _MOS_W.search(netlist)
    if not m:
        return None
    return netlist[: m.start(2)] + f"{float(m[2]) * 2:g}" + netlist[m.end(2) :]


def run_signoff(
    spec: AnalogSpec,
    runner: Runner,
    work_root: Path | str,
    layout_fn: LayoutFn,
    pins: dict[str, str] | None = None,
) -> Verdict:
    assert spec.spec_dir is not None, "load the spec with AnalogSpec.from_yaml"
    pins = read_lock() if pins is None else pins
    root = Path(work_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    v = Verdict(block=spec.block)
    ref = spec.spec_dir / spec.netlist
    sha0 = _sha(ref)
    v.hashes["netlist_sha256"] = sha0
    sandboxed = isinstance(runner, DockerRunner)
    v.environment = {
        "runner": type(runner).__name__,
        "image": getattr(runner, "image", None),
        "magic_pin": pins.get("MAGIC_VERSION"),
        "netgen_pin": pins.get("NETGEN_VERSION"),
        "pdk_pin": pins.get("SKY130_PDK_HASH"),
    }
    why = v.reasons
    if not sandboxed:
        why.append("runner is not the sandboxed DockerRunner")

    def skip(*names: str, because: str) -> None:
        for n in names:
            v.stages[n] = Stage(status="skipped", detail={"because": because})

    # 1. gate
    try:
        gate = run_gate(spec, runner, root / "gate")
        v.spec_config_hash = gate.config_hash
        v.stages["gate"] = Stage(
            status="ok" if gate.passed else "fail",
            detail={
                "corners_run": gate.corners_run,
                "corners_total": gate.corners_total,
                "failures": gate.failures[:20],
                "layout_allowed": gate.layout_allowed,
                "surrogate": gate.surrogate,
            },
        )
        require_gate_pass(gate)
        if gate.corners_total != EXPECTED_CORNERS or gate.corners_run != gate.corners_total:
            n = EXPECTED_CORNERS
            why.append(f"corners run {gate.corners_run}/{gate.corners_total}, expected {n}/{n}")
    except GateError as e:
        why.append(f"gate: {e}")
        if "gate" not in v.stages:
            v.stages["gate"] = Stage(status="error", detail={"error": str(e)})
        skip("layout", "drc", "lvs", "lvs_negative_control", because="gate did not unlock layout")
        return v

    # 2. layout, through the same runner as the checks
    lay_dir = root / "layout"
    lay_dir.mkdir(parents=True, exist_ok=True)
    try:
        gds = layout_fn(lay_dir, runner)
        if not gds.is_file() or gds.stat().st_size == 0:
            raise RuntimeError("layout step produced no GDS")
        v.hashes["gds_sha256"] = _sha(gds)
        v.stages["layout"] = Stage(status="ok", detail={"gds": gds.name})
    except Exception as e:  # noqa: BLE001 - any failure is "no layout", never a pass
        v.stages["layout"] = Stage(status="error", detail={"error": f"{type(e).__name__}: {e}"})
        why.append(f"layout: {e}")
        skip("drc", "lvs", "lvs_negative_control", because="no layout")
        return v

    # 3. DRC and LVS against the netlist that was simulated
    b = AnalogBackend(runner, root / "jobs")
    drc = b.drc(str(gds), {"top": spec.top})
    v.stages["drc"] = Stage(
        status=drc.status,
        detail={"count": drc.metrics.get("drc_count"), "violations": drc.violations[:20]},
    )
    if drc.status != "ok":
        why.append(f"drc: {drc.status}")
    lvs = b.lvs(str(gds), str(ref), {"top": spec.top})
    v.stages["lvs"] = Stage(status=lvs.status, detail={"violations": lvs.violations[:20]})
    if lvs.status != "ok":
        why.append(f"lvs: {lvs.status}")

    # 4. LVS negative control: a wrong-width reference must not match
    mutated = mutate_reference(ref.read_text())
    if mutated is None:
        v.stages["lvs_negative_control"] = Stage(status="skipped", detail={"because": "no MOS w="})
        why.append("lvs negative control could not be built")
    else:
        bad = root / "ref_wrong_w.spice"
        bad.write_text(mutated)
        neg = b.lvs(str(gds), str(bad), {"top": spec.top})
        v.stages["lvs_negative_control"] = Stage(
            status="ok" if neg.status == "fail" else "error", detail={"lvs_status": neg.status}
        )
        if neg.status != "fail":
            why.append(f"lvs negative control gave {neg.status}, expected fail")

    # 5. tool versions against the image pins
    magic = _probe(runner, root / "probe", ["ll", "magic", "--version"], "magic.ver", _VERSION)
    ng_log = _local_path(lvs.artifacts.get("report", "")).parent / "netgen.log"
    ng = None
    if ng_log.is_file():
        m = _NETGEN.search(ng_log.read_text(errors="replace"))
        ng = m[1] if m else None
    pdk = _pdk_revs(runner, root / "probe_pdk")
    ng_path = _probe(
        runner, root / "p_ngpath", ["ll", "sh", "-c", "command -v ngspice"], "ngspice.path",
        re.compile(r"(/\S+/ngspice)\s*$", re.M),
    )  # fmt: skip
    ng_ver = _probe(runner, root / "p_ngver", ["ll", "ngspice", "-v"], "ngspice.ver", _NGSPICE)
    v.environment |= {
        "magic": magic, "netgen": ng, "pdk_revs": pdk,
        "ngspice_path": ng_path, "ngspice_major": ng_ver,
    }  # fmt: skip
    if ng_path != "/usr/bin/ngspice":
        why.append(f"ngspice resolves to {ng_path!r}, not /usr/bin/ngspice")
    want = pins.get("NGSPICE_APT_VERSION", "").split("+", 1)[0]
    if not want or ng_ver != want:
        why.append(f"ngspice major {ng_ver!r} != pinned {want!r}")
    if not pins.get("MAGIC_VERSION") or magic != pins["MAGIC_VERSION"]:
        why.append(f"magic {magic!r} != pinned {pins.get('MAGIC_VERSION')!r}")
    if pins.get("NETGEN_VERSION") and ng != pins["NETGEN_VERSION"]:
        why.append(f"netgen {ng!r} != pinned {pins['NETGEN_VERSION']!r}")

    if not pins.get("SKY130_PDK_HASH") or pins["SKY130_PDK_HASH"] not in pdk:
        why.append(
            f"sky130A PDK revision {pdk!r} does not include pinned {pins.get('SKY130_PDK_HASH')!r}"
        )

    # 6. the checked netlist is still the simulated one
    if _sha(ref) != sha0:
        why.append("netlist changed during the run")

    v.exit_criterion_met = not why
    return v


def ldo_layout(spec: AnalogSpec) -> LayoutFn:
    """Layout generator for the LDO, tied to the netlist the spec gates."""
    sys.path.insert(0, str(ROOT / "tools/analog/ldo"))
    import gen_layout as gl

    if (Path(gl.HERE) / "ldo.spice").resolve() != (spec.spec_dir / spec.netlist).resolve():
        raise SystemExit("layout generator netlist is not the gated netlist")

    def run(d: Path, runner: Runner) -> Path:
        if gl.main(str(d), runner) != 0:
            raise RuntimeError("gen_layout failed")
        return d / "ldo.gds"

    return run


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default=str(ROOT / "tools/analog/ldo_sky130.yaml"))
    ap.add_argument("--out", default="analog_signoff.json")
    ap.add_argument("--work-root", default="work/analog-signoff")
    a = ap.parse_args(argv)
    spec = AnalogSpec.from_yaml(a.spec)
    if spec.surrogate:
        print("signoff needs a PDK spec, not a surrogate", file=sys.stderr)
        return 2
    runner = DockerRunner(cpus=2, memory="4g")
    if subprocess.run(["docker", "image", "inspect", runner.image], capture_output=True).returncode:
        print(f"image {runner.image} not built: run `make image`", file=sys.stderr)
        return 2
    v = run_signoff(spec, runner, a.work_root, ldo_layout(spec))
    Path(a.out).write_text(json.dumps(v.model_dump(), indent=2))
    print(json.dumps({"met": v.exit_criterion_met, "reasons": v.reasons}, indent=2))
    return 0 if v.exit_criterion_met else 1


if __name__ == "__main__":
    sys.exit(main())
