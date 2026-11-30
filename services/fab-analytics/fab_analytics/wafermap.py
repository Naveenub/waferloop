"""Wafer-map pattern classification (WM-811K encoding: 0 = no die, 1 = pass, 2 = fail).

Two interchangeable classifiers behind the `Classifier` protocol:
  rf   hand-built spatial features + RandomForest (this file, no torch needed)
  cnn  timm CNN on the raw map (`wafermap_cnn.CnnWaferMapClassifier`, extra `cnn`)
Build either with `make_classifier(kind)`; callers only use fit / predict_with_confidence / predict.
"""

from typing import Any, Protocol

import numpy as np
from scipy import ndimage
from sklearn.ensemble import RandomForestClassifier

CLASSES = (
    "none",
    "Center",
    "Donut",
    "Edge-Loc",
    "Edge-Ring",
    "Loc",
    "Random",
    "Scratch",
    "Near-full",
)
N_RINGS = 5


class Classifier(Protocol):
    def fit(self, maps: list[np.ndarray], labels: list[str]) -> Any: ...
    def predict_with_confidence(self, maps: list[np.ndarray]) -> list[tuple[str, float]]: ...
    def predict(self, maps: list[np.ndarray]) -> list[str]: ...


def make_classifier(kind: str = "rf", **kw: Any) -> Classifier:
    if kind == "rf":
        return WaferMapClassifier(**kw)
    if kind == "cnn":
        from fab_analytics.wafermap_cnn import CnnWaferMapClassifier  # lazy: torch is optional

        return CnnWaferMapClassifier(**kw)
    raise ValueError(f"unknown classifier kind {kind!r} (expected 'rf' or 'cnn')")


def features(wm: np.ndarray) -> np.ndarray:
    wm = np.asarray(wm)
    die = wm > 0
    fail = wm == 2
    n_die, n_fail = int(die.sum()), int(fail.sum())
    if n_die == 0:
        raise ValueError("wafer map has no die")
    ys, xs = np.nonzero(die)
    cy, cx = ys.mean(), xs.mean()
    rmax = max(np.hypot(ys - cy, xs - cx).max(), 1.0)
    yy, xx = np.indices(wm.shape)
    r = np.hypot(yy - cy, xx - cx) / rmax
    theta = np.arctan2(yy - cy, xx - cx)

    ring_idx = np.minimum((r * N_RINGS).astype(int), N_RINGS - 1)
    rings = [
        float(fail[die & (ring_idx == k)].mean()) if (die & (ring_idx == k)).any() else 0.0
        for k in range(N_RINGS)
    ]
    if n_fail == 0:
        return np.array([0.0, *rings, 0, 0, 0, 0, 0, 1.0, 0.0])

    fr, ft = r[fail], theta[fail]
    resultant = float(np.hypot(np.mean(np.cos(ft)), np.mean(np.sin(ft))))
    offset = float(np.hypot(np.mean(fr * np.cos(ft)), np.mean(fr * np.sin(ft))))
    lab, n_comp = ndimage.label(fail, structure=np.ones((3, 3)))
    sizes = np.bincount(lab.ravel())[1:]
    biggest = int(np.argmax(sizes)) + 1
    largest_frac = float(sizes.max() / n_fail)
    comp_per_fail = n_comp / n_fail
    cy_, cx_ = np.nonzero(lab == biggest)
    if cy_.size >= 3:
        ev = np.linalg.eigvalsh(np.cov(np.vstack([cy_, cx_])) + 1e-6 * np.eye(2))
        elong = float(np.sqrt(ev[1] / max(ev[0], 1e-6)))
    else:
        elong = 1.0
    edge = float(np.mean(fr > 0.85))
    return np.array(
        [n_fail / n_die, *rings, resultant, offset, largest_frac, comp_per_fail, edge,
         min(elong, 50.0), float(np.std(fr))]
    )  # fmt: skip


def synth_wafer_map(
    pattern: str, rng: np.random.Generator, size: int = 40, hard: float = 0.0
) -> np.ndarray:
    """Synthetic maps for tests and the eval gate. Real WM-811K accuracy is a separate number.

    `hard` in [0, 1] makes the problem harder than the default, which both classifiers solve
    perfectly (so it cannot rank them): the defect signal is weakened toward the background, the
    background fail rate rises, and every map gets a few unrelated distractor blobs plus a random
    rotation/flip. hard=0 reproduces the original maps bit for bit (same RNG draws).
    """
    yy, xx = np.indices((size, size))
    c = (size - 1) / 2
    r = np.hypot(yy - c, xx - c) / c
    th = np.arctan2(yy - c, xx - c)
    die = r <= 1.0
    p = np.full((size, size), 0.02)
    if pattern == "Random":
        p[:] = rng.uniform(0.10, 0.2)
    elif pattern == "Near-full":
        p[:] = rng.uniform(0.75, 0.9)
    elif pattern == "Center":
        p[r < rng.uniform(0.2, 0.35)] = 0.85
    elif pattern == "Donut":
        lo = rng.uniform(0.3, 0.45)
        p[(r > lo) & (r < lo + 0.25)] = 0.85
    elif pattern == "Edge-Ring":
        p[r > rng.uniform(0.85, 0.92)] = 0.85
    elif pattern == "Edge-Loc":
        a = rng.uniform(-np.pi, np.pi)
        d = np.abs(np.angle(np.exp(1j * (th - a))))
        p[(r > 0.8) & (d < rng.uniform(0.3, 0.6))] = 0.85
    elif pattern == "Loc":
        a, rc = rng.uniform(-np.pi, np.pi), rng.uniform(0.2, 0.6)
        y0, x0 = c + rc * c * np.sin(a), c + rc * c * np.cos(a)
        p[np.hypot(yy - y0, xx - x0) < rng.uniform(3, 5)] = 0.85
    elif pattern == "Scratch":
        a, off = rng.uniform(0, np.pi), rng.uniform(-0.3, 0.3) * c
        dist = np.abs((xx - c) * np.sin(a) - (yy - c) * np.cos(a) - off)
        p[dist < 0.9] = 0.9
    elif pattern != "none":
        raise ValueError(pattern)
    if hard > 0:
        bg = 0.02 + 0.05 * hard
        p = bg + (p - 0.02) * (1.0 - 0.55 * hard)  # weaker signal over a noisier background
        for _ in range(int(rng.integers(0, 1 + int(3 * hard)))):  # distractor blobs, any class
            y0, x0 = rng.uniform(0, size, 2)
            p[np.hypot(yy - y0, xx - x0) < rng.uniform(1.5, 3.5)] = rng.uniform(0.4, 0.7)
    fail = rng.random((size, size)) < p
    wm = np.where(die, np.where(fail, 2, 1), 0).astype(np.int8)
    if hard > 0:
        wm = np.rot90(wm, int(rng.integers(0, 4)))
        wm = np.fliplr(wm) if rng.random() < 0.5 else wm
        wm = np.ascontiguousarray(wm)    
    return wm


class WaferMapClassifier:
    def __init__(self, seed: int = 0):
        self.model = RandomForestClassifier(
            n_estimators=200, random_state=seed, n_jobs=1, class_weight="balanced"
        )

    def fit(self, maps: list[np.ndarray], labels: list[str]) -> "WaferMapClassifier":
        self.model.fit(np.vstack([features(m) for m in maps]), labels)
        return self

    def predict_with_confidence(self, maps: list[np.ndarray]) -> list[tuple[str, float]]:
        proba = self.model.predict_proba(np.vstack([features(m) for m in maps]))
        idx = proba.argmax(axis=1)
        return [(str(self.model.classes_[i]), float(p[i])) for i, p in zip(idx, proba, strict=True)]

    def predict(self, maps: list[np.ndarray]) -> list[str]:
        return [lab for lab, _ in self.predict_with_confidence(maps)]
