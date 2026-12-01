"""Individuals-chart SPC: limits, Western Electric / Nelson rules, CUSUM change detection."""

from dataclasses import dataclass

import numpy as np

D2 = 1.128  # moving-range constant for n=2
DEFAULT_RULES = ("WE1", "WE2", "WE3", "WE4")
ALL_RULES = (*DEFAULT_RULES, "N5", "N6")


@dataclass(frozen=True)
class Limits:
    cl: float
    sigma: float

    @property
    def ucl(self) -> float:
        return self.cl + 3 * self.sigma

    @property
    def lcl(self) -> float:
        return self.cl - 3 * self.sigma


@dataclass(frozen=True)
class RuleHit:
    rule: str
    index: int  # index of the point that completes the pattern


def limits_from_baseline(x: np.ndarray) -> Limits:
    """Phase I limits: CL = mean, sigma = MRbar/d2 (robust to the very shifts we want to see)."""
    x = np.asarray(x, dtype=float)
    if x.size < 8:
        raise ValueError("need at least 8 baseline points")
    sigma = float(np.mean(np.abs(np.diff(x))) / D2)
    if sigma <= 0:
        raise ValueError("baseline has zero variation")
    return Limits(cl=float(np.mean(x)), sigma=sigma)


def vet_baseline(x: np.ndarray, drift_z: float = 3.0) -> list[str]:
    """Phase I screen of a window assumed in control. Returns findings; empty means none found.

    Deliberately narrow (3-sigma outlier, first-vs-second-half mean drift) so a clean window rarely
    fails by chance. Passing is necessary, not sufficient: a human still vets the window.
    """
    x = np.asarray(x, dtype=float)
    lim = limits_from_baseline(x)
    findings = [
        f"baseline point {h.index} is beyond 3 sigma ({x[h.index]:.4g})"
        for h in evaluate(x, lim, ("WE1",))
    ]
    h = x.size // 2
    se = lim.sigma * np.sqrt(1 / h + 1 / (x.size - h))
    z = (np.mean(x[h:]) - np.mean(x[:h])) / se
    if abs(z) > drift_z:
        findings.append(f"baseline drifts: second-half mean differs from first by {z:+.1f} SE")
    return findings


def evaluate(x: np.ndarray, lim: Limits, rules: tuple[str, ...] = DEFAULT_RULES) -> list[RuleHit]:
    x = np.asarray(x, dtype=float)
    unknown = set(rules) - set(ALL_RULES)
    if unknown:
        raise ValueError(f"unknown rules {sorted(unknown)}")
    z = (x - lim.cl) / lim.sigma
    hits: list[RuleHit] = []
    n = len(z)
    for i in range(n):
        if "WE1" in rules and abs(z[i]) > 3:
            hits.append(RuleHit("WE1", i))
        if "WE2" in rules and i >= 2:
            w = z[i - 2 : i + 1]
            if (np.sum(w > 2) >= 2 and z[i] > 2) or (np.sum(w < -2) >= 2 and z[i] < -2):
                hits.append(RuleHit("WE2", i))
        if "WE3" in rules and i >= 4:
            w = z[i - 4 : i + 1]
            if (np.sum(w > 1) >= 4 and z[i] > 1) or (np.sum(w < -1) >= 4 and z[i] < -1):
                hits.append(RuleHit("WE3", i))
        if "WE4" in rules and i >= 7:
            w = z[i - 7 : i + 1]
            if np.all(w > 0) or np.all(w < 0):
                hits.append(RuleHit("WE4", i))
        if "N5" in rules and i >= 5:
            d = np.diff(x[i - 5 : i + 1])
            if np.all(d > 0) or np.all(d < 0):
                hits.append(RuleHit("N5", i))
        if "N6" in rules and i >= 13:
            d = np.sign(np.diff(x[i - 13 : i + 1]))
            if np.all(d[:-1] * d[1:] < 0):
                hits.append(RuleHit("N6", i))
    return hits


def cusum_alarm(
    x: np.ndarray, lim: Limits, k: float = 0.5, h: float = 5.0
) -> tuple[int, int] | None:
    """Two-sided tabular CUSUM. Returns (alarm_index, estimated_shift_start) or None.

    Shift start = last index where the alarming side's sum was zero, plus one.
    """
    z = (np.asarray(x, dtype=float) - lim.cl) / lim.sigma
    hi = lo = 0.0
    hi_start = lo_start = 0
    for i, v in enumerate(z):
        if hi == 0:
            hi_start = i
        if lo == 0:
            lo_start = i
        hi = max(0.0, hi + v - k)
        lo = max(0.0, lo - v - k)
        if hi > h:
            return i, hi_start
        if lo > h:
            return i, lo_start
    return None


def chart_config(param: str, lim: Limits, rules: tuple[str, ...] = DEFAULT_RULES) -> dict:
    """Row shape for the spc_chart table (without ids)."""
    return {
        "param": param,
        "ucl": lim.ucl,
        "lcl": lim.lcl,
        "cl": lim.cl,
        "rules": {"enabled": list(rules)},
    }
