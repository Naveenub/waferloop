"""Public dataset loaders: SECOM (UCI) and WM-811K (LSWMD.pkl). Files are NOT bundled.

SECOM:  https://archive.ics.uci.edu/dataset/179/secom  (secom.data, secom_labels.data)
WM-811K: Kaggle 'WM-811K wafer map' (LSWMD.pkl)
"""

from pathlib import Path

import numpy as np
import pandas as pd

WM_CLASSES = (
    "Center",
    "Donut",
    "Edge-Loc",
    "Edge-Ring",
    "Loc",
    "Random",
    "Scratch",
    "Near-full",
    "none",
)


def load_secom(data_path: Path, labels_path: Path) -> tuple[pd.DataFrame, pd.Series]:
    """Returns (X: 1567x590 floats with NaN, y: 1 = fail / 0 = pass) indexed by timestamp."""
    x = pd.read_csv(data_path, sep=r"\s+", header=None, na_values=["NaN"])
    labels, stamps = [], []
    for line in labels_path.read_text().splitlines():
        if not line.strip():
            continue
        lab, ts = line.split(" ", 1)
        labels.append(1 if int(lab) == 1 else 0)
        stamps.append(pd.to_datetime(ts.strip().strip('"'), dayfirst=True))
    if len(labels) != len(x):
        raise ValueError(f"SECOM rows {len(x)} != labels {len(labels)}")
    idx = pd.DatetimeIndex(stamps, name="ts")
    x.index = idx
    x.columns = [f"s{i:03d}" for i in range(x.shape[1])]
    return x, pd.Series(labels, index=idx, name="fail")


def load_wm811k(path: Path, trusted: bool = False) -> tuple[list[np.ndarray], list[str]]:
    """Labelled wafer maps only. `.pkl` is executable on load, so it needs trusted=True."""
    if not trusted:
        raise PermissionError("LSWMD.pkl is a pickle: pass trusted=True only for a file you vetted")
    df = pd.read_pickle(path)  # noqa: S301
    maps, labels = [], []
    for wm, ft in zip(df["waferMap"], df["failureType"], strict=True):
        arr = np.ravel(ft)
        if arr.size == 0:
            continue
        lab = str(arr[0])
        if lab in WM_CLASSES:
            maps.append(np.asarray(wm, dtype=np.int8))
            labels.append(lab)
    return maps, labels
