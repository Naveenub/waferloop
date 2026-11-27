"""Digital twin: SimPy discrete-event model of a re-entrant-free route, for dispatch what-ifs.

Not a calibrated fab model. `fit_process_times` seeds step times from real track events so a
partner's data can calibrate it in P6.
"""

import random
from dataclasses import dataclass, field

import numpy as np
import simpy


@dataclass(frozen=True)
class Station:
    capacity: int
    mean_min: float  # mean processing time per lot
    cv: float = 0.3  # coefficient of variation (lognormal)


@dataclass(frozen=True)
class TwinConfig:
    route: tuple[str, ...]
    stations: dict[str, Station]
    interarrival_min: float
    hot_lot_fraction: float = 0.1


@dataclass
class TwinResult:
    dispatch: str
    throughput_per_day: float
    cycle_mean_min: float
    cycle_p95_min: float
    hot_cycle_mean_min: float
    normal_cycle_mean_min: float
    utilization: dict[str, float] = field(default_factory=dict)


def _lognormal(rng: random.Random, mean: float, cv: float) -> float:
    s2 = np.log(1 + cv**2)
    return rng.lognormvariate(np.log(mean) - s2 / 2, np.sqrt(s2))


def simulate(cfg: TwinConfig, n_lots: int, dispatch: str = "fifo", seed: int = 0) -> TwinResult:
    if dispatch not in ("fifo", "priority"):
        raise ValueError("dispatch must be fifo or priority")
    rng = random.Random(seed)
    env = simpy.Environment()
    res = {n: simpy.PriorityResource(env, s.capacity) for n, s in cfg.stations.items()}
    busy = dict.fromkeys(cfg.stations, 0.0)
    cycle: list[tuple[bool, float]] = []

    def lot(hot: bool):
        t0 = env.now
        prio = 0 if (hot and dispatch == "priority") else 1
        for step in cfg.route:
            st = cfg.stations[step]
            with res[step].request(priority=prio) as req:
                yield req
                dt = _lognormal(rng, st.mean_min, st.cv)
                yield env.timeout(dt)
                busy[step] += dt
        cycle.append((hot, env.now - t0))

    def arrivals():
        for _ in range(n_lots):
            env.process(lot(rng.random() < cfg.hot_lot_fraction))
            yield env.timeout(rng.expovariate(1 / cfg.interarrival_min))

    env.process(arrivals())
    env.run()
    horizon = env.now
    ct = np.array([c for _, c in cycle])
    hot = [c for h, c in cycle if h]
    norm = [c for h, c in cycle if not h]
    return TwinResult(
        dispatch=dispatch,
        throughput_per_day=len(cycle) / horizon * 1440,
        cycle_mean_min=float(ct.mean()),
        cycle_p95_min=float(np.percentile(ct, 95)),
        hot_cycle_mean_min=float(np.mean(hot)) if hot else float("nan"),
        normal_cycle_mean_min=float(np.mean(norm)) if norm else float("nan"),
        utilization={n: busy[n] / (horizon * cfg.stations[n].capacity) for n in cfg.stations},
    )


def fit_process_times(track_rows: list[dict]) -> dict[str, float]:
    """Mean minutes per step from mes.track records (ISO ts_in/ts_out)."""
    from datetime import datetime

    acc: dict[str, list[float]] = {}
    for r in track_rows:
        dt = datetime.fromisoformat(r["ts_out"]) - datetime.fromisoformat(r["ts_in"])
        acc.setdefault(r["step"], []).append(dt.total_seconds() / 60)
    return {k: float(np.mean(v)) for k, v in acc.items()}
