"""Sim-corner gate (blueprint: "sim corners must pass before layout").

Runs every corner of the spec through ngspice, checks every limit at every corner, and only then
sets `layout_allowed`. Missing, NaN or unparsable measurements fail closed, a corner that did not
run fails the gate, and a partial sweep never passes.
"""

from __future__ import annotations

import math
import secrets
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

from adapters.manifest import config_hash
from adapters.open.parsers import parse_wl_meas
from adapters.open.runner import Runner
from analog_flow.deck import lint_netlist, render_deck
from analog_flow.local import LocalNgspiceRunner
from analog_flow.spec import AnalogSpec, Corner

SPICEINIT = {"none": "", "sky130": "set ngbehavior=hsa\nset ng_nomodcheck\noption noinit\n"}


class GateError(RuntimeError):
    """Layout was requested without a passing sim gate."""


class GateResult(BaseModel):
    passed: bool
    layout_allowed: bool
    surrogate: bool
    corners_total: int
    corners_run: int
    failures: list[dict] = Field(default_factory=list)
    worst: dict[str, dict] = Field(default_factory=dict)
    config_hash: str = ""
    work_dir: str = ""


def _run_corner(
    spec: AnalogSpec, corner: Corner, template: str, netlist: str, runner: Runner, root: Path
) -> tuple[Corner, dict[str, float] | None, str]:
    d = root / corner.name
    d.mkdir(parents=True)
    assert spec.spec_dir is not None
    for rel in spec.staged_files():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        if rel == spec.netlist:
            (d / rel).write_text(netlist)  # the exact text that was linted, not a re-read
        else:
            shutil.copyfile(spec.spec_dir / rel, d / rel)
    if SPICEINIT[spec.spiceinit]:
        (d / ".spiceinit").write_text(SPICEINIT[spec.spiceinit])
    nonce = secrets.token_hex(16)
    (d / "deck.cir").write_text(render_deck(spec, corner, template, nonce))
    out = runner.run(["ngspice", "-b", "/work/deck.cir"], d, spec.timeout_s, "sim.log")
    if out.timed_out:
        return corner, None, "timeout"
    log = (d / "sim.log").read_text(errors="replace") if (d / "sim.log").is_file() else ""
    meas = parse_wl_meas(log, nonce)
    if out.exit_code != 0 and not meas:
        return corner, None, f"sim_exit_{out.exit_code}"
    return corner, meas, ""


def run_gate(
    spec: AnalogSpec, runner: Runner, work_root: Path | str, workers: int = 4
) -> GateResult:
    if isinstance(runner, LocalNgspiceRunner) and not spec.surrogate:
        raise GateError("LocalNgspiceRunner is for surrogate specs only; use the sandboxed runner")
    assert spec.spec_dir is not None, "load the spec with AnalogSpec.from_yaml"
    netlist = (spec.spec_dir / spec.netlist).read_text()
    lint_netlist(netlist)
    template = (spec.spec_dir / spec.testbench).read_text()
    root = Path(work_root).resolve() / f"gate-{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True)
    corners = spec.corners()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(
            ex.map(lambda c: _run_corner(spec, c, template, netlist, runner, root), corners)
        )

    failures: list[dict] = []
    worst: dict[str, dict] = {}
    ran = 0
    for corner, meas, err in results:
        if meas is None:
            failures.append({"corner": corner.name, "metric": "*", "reason": err})
            continue
        ran += 1
        for metric, lim in spec.limits.items():
            v = meas.get(metric)
            if v is None:
                failures.append({"corner": corner.name, "metric": metric, "reason": "missing"})
                continue
            if not math.isfinite(v):
                failures.append({"corner": corner.name, "metric": metric, "reason": "nonfinite"})
                continue
            m = lim.margin(v)
            if m < 0:
                failures.append(
                    {"corner": corner.name, "metric": metric, "reason": "out_of_spec", "value": v}
                )
            if metric not in worst or m < worst[metric]["margin"]:
                worst[metric] = {"corner": corner.name, "value": v, "margin": m}

    passed = not failures and ran == len(corners)
    return GateResult(
        passed=passed,
        layout_allowed=passed and not spec.surrogate,
        surrogate=spec.surrogate,
        corners_total=len(corners),
        corners_run=ran,
        failures=failures,
        worst=worst,
        config_hash=config_hash(spec.model_dump(mode="json")),
        work_dir=str(root),
    )


def require_gate_pass(result: GateResult) -> None:
    """Call before any layout step. A surrogate pass never unlocks layout."""
    if not result.layout_allowed:
        why = "surrogate run" if result.surrogate and result.passed else "gate not passed"
        raise GateError(f"layout blocked: {why}")
