"""Bounded PPA sweep: synthesize + place_route over a small grid, keep the best feasible point.

Flow-tuner guardrail (blueprint section 9): bounded sweep budget. Search is deterministic (grid,
nearest-to-base first) so a sweep is reproducible and cheap to cache; an LLM is not needed to pick
points, and the clock-period axis is something the *caller* offers (a spec decision), not something
a fixer may change. Feasible means: DRC and LVS counts zero and setup slack >= 0, all measured by
tools.

Stops at the first of: run budget, wall-clock budget, `patience` evaluated points without a better
feasible one, or grid exhausted.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend, StageResult
from adapters.manifest import config_hash
from wl_verify.signoff_fix import signoff_total

AXES = ("core_util", "target_density_pct", "clock_period_ns")


@dataclass(frozen=True)
class Budget:
    max_runs: int = 12  # place_route runs
    max_seconds: float = 3600.0
    patience: int = 6


def _rank(axis: list[Any], base: Any) -> Callable[[Any], float]:
    return lambda v: abs(axis.index(v) - (axis.index(base) if base in axis else 0))


def grid_points(base: dict[str, Any], axes: dict[str, list[Any]]) -> list[dict[str, Any]]:
    bad = set(axes) - set(AXES)
    if bad:
        raise ValueError(f"cannot sweep {sorted(bad)}; allowed axes: {list(AXES)}")
    names = list(axes)
    ranks = {n: _rank(axes[n], base.get(n)) for n in names}
    combos = itertools.product(*(axes[n] for n in names))
    ordered = sorted(combos, key=lambda c: sum(ranks[n](v) for n, v in zip(names, c, strict=True)))
    return [dict(zip(names, c, strict=True)) for c in ordered]


def _point(cfg: dict[str, Any]) -> dict[str, Any]:
    return {k: cfg.get(k) for k in AXES}


def _row(point: dict[str, Any], res: StageResult) -> dict[str, Any]:
    m = res.metrics
    total = signoff_total(m)
    wns = m.get("wns_ns")
    return {
        **point,
        "status": res.status,
        "wns_ns": wns,
        "tns_ns": m.get("tns_ns"),
        "area_um2": m.get("area_um2"),
        "power_mw": m.get("power_mw"),
        "utilization": m.get("utilization"),
        "drc_count": int(m.get("drc_count", 0) + m.get("klayout_drc_count", 0)),
        "lvs_clean": None if "lvs_error_count" not in m else m["lvs_error_count"] == 0,
        "feasible": res.status in ("ok", "fail")
        and total == 0
        and wns is not None
        and wns >= 0
        and m.get("area_um2") is not None,
    }


def _key(row: dict[str, Any]) -> tuple[float, float]:
    return row["area_um2"], row["power_mw"] if row["power_mw"] is not None else float("inf")


def pareto(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Feasible rows not dominated on (area, power, clock period); lower is better on all three."""
    ok = [r for r in rows if r["feasible"]]

    def v(r: dict[str, Any]) -> tuple[float, float, float]:
        p = r["power_mw"] if r["power_mw"] is not None else float("inf")
        return r["area_um2"], p, r["clock_period_ns"]

    return [
        r
        for r in ok
        if not any(
            all(a <= b for a, b in zip(v(o), v(r), strict=True)) and v(o) != v(r) for o in ok
        )
    ]


def sweep(
    backend: FlowBackend,
    rtl: list[str],
    top: str,
    base: dict[str, Any],
    axes: dict[str, list[Any]],
    budget: Budget = Budget(),
    agent: str = "ppa_sweep",
    authorize: Authorizer = deny_all,
    clock: Callable[[], float] = time.monotonic,
    on_row: Callable[[dict[str, Any]], None] | None = None,
    synth_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`base` holds the PnrCfg fields (design_name, clock_port, clock_period_ns, core_util, ...).

    `synth_cfg` is merged under the per-point synthesis cfg (pdk, include_dirs, defines, frontend),
    so a block that needs them synthesizes the same way here as it did in the design graph. The
    clock period always comes from the grid point.
    """
    start = clock()
    netlists: dict[float, StageResult] = {}
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    since_best = runs = 0
    stopped = "complete"
    for point in grid_points(base, axes):
        cfg = {**base, **point}
        h = config_hash(cfg)
        if h in seen:
            continue
        seen.add(h)
        if runs >= budget.max_runs:
            stopped = "budget_runs"
            break
        if clock() - start >= budget.max_seconds:
            stopped = "budget_time"
            break
        if since_best >= budget.patience:
            stopped = "patience"
            break
        period = cfg["clock_period_ns"]
        if period not in netlists:
            netlists[period] = dispatch(
                backend, agent, "synthesize",
                {"rtl": rtl, "top": top, "cfg": {**(synth_cfg or {}), "clock_period_ns": period}},
                authorize=authorize,
            )  # fmt: skip
        syn = netlists[period]
        if syn.status != "ok":
            row = {**_point(cfg), "status": f"synth_{syn.status}", "feasible": False}
        else:
            runs += 1
            res = dispatch(
                backend, agent, "place_route",
                {"netlist": syn.artifacts["netlist"], "cfg": {**cfg, "report_only": True}},
                authorize=authorize,
            )  # fmt: skip
            row = _row(_point(cfg), res)
        rows.append(row)
        if on_row:
            on_row(row)
        if row["feasible"] and (best is None or _key(row) < _key(best)):
            best, since_best = row, 0
        else:
            since_best += 1
    return {
        "rows": rows,
        "best": best,
        "pareto": pareto(rows),
        "runs": runs,
        "stopped": stopped,
        "elapsed_s": clock() - start,
    }
