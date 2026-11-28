"""What a signoff fixer may change. Everything else is rejected.

The allowlist is the guardrail that keeps "fixed" honest: a fixer may only change physical-design
effort and placement knobs (all LibreLane 3.0.17 variables). It may never switch a check off
(RUN_MAGIC_DRC, RUN_LVS, ERROR_ON_*), mask a mismatch (LVS_IGNORE_CELLS, MAGIC_GDS_FLATGLOB,
KLAYOUT_*), or relax the spec (the clock period and clock port are immutable here). Violation counts
are re-measured by the tools after every change, so the fixer cannot declare success by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Knob:
    kind: Literal["bool", "int", "float", "enum"]
    lo: float = 0.0
    hi: float = 0.0
    choices: tuple[str, ...] = ()


def _i(lo: int, hi: int) -> Knob:
    return Knob("int", lo, hi)


def _f(lo: float, hi: float) -> Knob:
    return Knob("float", lo, hi)


_B = Knob("bool")

KNOBS: dict[str, Knob] = {
    # antenna
    "RUN_ANTENNA_REPAIR": _B,
    "GRT_ANTENNA_REPAIR_ITERS": _i(1, 20),
    "GRT_ANTENNA_REPAIR_MARGIN": _i(0, 30),
    "DRT_ANTENNA_REPAIR_ITERS": _i(1, 20),
    "DRT_ANTENNA_REPAIR_MARGIN": _i(0, 30),
    "DIODE_ON_PORTS": Knob("enum", choices=("none", "in", "out", "both")),
    "RUN_HEURISTIC_DIODE_INSERTION": _B,
    # routing and congestion
    "DRT_OPT_ITERS": _i(1, 128),
    "GRT_ADJUSTMENT": _f(0.0, 0.8),
    "GRT_OVERFLOW_ITERS": _i(10, 200),
    "PL_ROUTABILITY_DRIVEN": _B,
    "FP_ASPECT_RATIO": _f(0.25, 4.0),
    "FP_TAPCELL_DIST": _i(5, 100),
    # timing repair effort (the constraint itself is never changed)
    "PL_TIMING_DRIVEN": _B,
    "PL_RESIZER_SETUP_SLACK_MARGIN": _f(0.0, 1.0),
    "PL_RESIZER_HOLD_SLACK_MARGIN": _f(0.0, 1.0),
    "GRT_RESIZER_SETUP_SLACK_MARGIN": _f(0.0, 1.0),
    "GRT_RESIZER_HOLD_SLACK_MARGIN": _f(0.0, 1.0),
    "GRT_RESIZER_SETUP_MAX_BUFFER_PCT": _f(0.0, 100.0),
    "GRT_RESIZER_HOLD_MAX_BUFFER_PCT": _f(0.0, 100.0),
    "DESIGN_REPAIR_MAX_SLEW_PCT": _f(0.0, 100.0),
    "DESIGN_REPAIR_MAX_CAP_PCT": _f(0.0, 100.0),
}
# First-class PnrCfg fields a fixer may move. The clock is a spec input, not a tunable.
BASE_FIELDS: dict[str, tuple[int, int]] = {"core_util": (5, 90), "target_density_pct": (5, 95)}
IMMUTABLE = frozenset({"clock_period_ns", "clock_port", "design_name"})


def _check(name: str, knob: Knob, value: Any) -> str | None:
    if knob.kind == "bool":
        return None if isinstance(value, bool) else "expected true or false"
    if knob.kind == "enum":
        return None if value in knob.choices else f"expected one of {list(knob.choices)}"
    if isinstance(value, bool) or not isinstance(value, int | float):
        return "expected a number"
    if knob.kind == "int" and int(value) != value:
        return "expected an integer"
    if not knob.lo <= value <= knob.hi:
        return f"out of range [{knob.lo:g}, {knob.hi:g}]"
    return None


def validate_proposal(
    base: dict[str, Any], overrides: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """Split a proposal into (accepted base fields, accepted overrides, {key: reason rejected})."""
    ok_base: dict[str, Any] = {}
    ok_over: dict[str, Any] = {}
    rejected: dict[str, str] = {}
    for k, v in base.items():
        if k in IMMUTABLE:
            rejected[k] = "spec input, immutable for the fixer"
        elif k not in BASE_FIELDS:
            rejected[k] = "unknown field"
        elif (
            isinstance(v, bool)
            or not isinstance(v, int)
            or not (BASE_FIELDS[k][0] <= v <= BASE_FIELDS[k][1])
        ):
            rejected[k] = f"expected an integer in {list(BASE_FIELDS[k])}"
        else:
            ok_base[k] = v
    for k, v in overrides.items():
        if k not in KNOBS:
            rejected[k] = "not an allowed knob"
        elif (why := _check(k, KNOBS[k], v)) is not None:
            rejected[k] = why
        else:
            ok_over[k] = int(v) if KNOBS[k].kind == "int" else v
    return ok_base, ok_over, rejected


def describe() -> str:
    """Allowlist as prompt text for an LLM proposer."""
    lines = [f"base.{k}: integer {lo}..{hi}" for k, (lo, hi) in BASE_FIELDS.items()]
    for k, kn in KNOBS.items():
        what = {
            "bool": "true|false",
            "enum": "|".join(kn.choices),
            "int": f"integer {kn.lo:g}..{kn.hi:g}",
            "float": f"number {kn.lo:g}..{kn.hi:g}",
        }[kn.kind]
        lines.append(f"overrides.{k}: {what}")
    return "\n".join(lines)
