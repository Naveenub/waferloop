"""Public dataset loaders: SECOM (UCI) and WM-811K (LSWMD.pkl). Files are NOT bundled.

SECOM:  https://archive.ics.uci.edu/dataset/179/secom  (secom.data, secom_labels.data)
WM-811K: Kaggle 'WM-811K wafer map' (LSWMD.pkl)
"""

import pickle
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
    y = pd.Series(labels, index=idx, name="fail")
    if not idx.is_monotonic_increasing:  # the eval splits by position: it must be chronological
        order = np.argsort(idx.values, kind="stable")
        x, y = x.iloc[order], y.iloc[order]
    return x, y


class _LegacyUnpickler(pickle.Unpickler):
    """LSWMD.pkl was written by Python 2 with pandas < 0.20, which pandas 3 no longer reads."""

    def find_class(self, module: str, name: str):
        if module.startswith("pandas.indexes."):
            module = module.replace("pandas.indexes", "pandas.core.indexes", 1)
        return super().find_class(module, name)


def _read_wm811k_pickle(path: Path) -> pd.DataFrame:
    try:
        return pd.read_pickle(path)  # noqa: S301
    except (ImportError, UnicodeDecodeError):
        with open(path, "rb") as f:
            return _LegacyUnpickler(f, encoding="latin1").load()  # noqa: S301


def load_wm811k(path: Path, trusted: bool = False) -> tuple[list[np.ndarray], list[str]]:
    """Labelled wafer maps only. `.pkl` is executable on load, so it needs trusted=True."""
    if not trusted:
        raise PermissionError("LSWMD.pkl is a pickle: pass trusted=True only for a file you vetted")
    df = _read_wm811k_pickle(path)
    maps, labels = [], []
    for wm, ft in zip(df["waferMap"], df["failureType"], strict=True):
        arr = np.ravel(ft)
        if arr.size == 0:
            continue
        lab = arr[0].decode() if isinstance(arr[0], bytes) else str(arr[0])
        if lab in WM_CLASSES:
            maps.append(np.asarray(wm, dtype=np.int8))
            labels.append(lab)
    return maps, labels


def convert_wm811k(pkl: Path, npz: Path, trusted: bool = False) -> int:
    """One-time conversion of LSWMD.pkl to a pickle-free .npz. Run it in a throwaway sandbox:
    this is the only step that unpickles. Returns the number of labelled maps written."""
    maps, labels = load_wm811k(pkl, trusted=trusted)
    shapes = np.array([m.shape for m in maps], dtype=np.int32)
    flat = np.concatenate([m.ravel() for m in maps]).astype(np.int8)
    np.savez_compressed(npz, flat=flat, shapes=shapes, labels=np.array(labels, dtype="U16"))
    return len(maps)


def load_wm811k_npz(npz: Path) -> tuple[list[np.ndarray], list[str]]:
    """Safe loader (allow_pickle=False) for the file written by `convert_wm811k`."""
    with np.load(npz, allow_pickle=False) as z:
        flat, shapes, labels = z["flat"], z["shapes"], z["labels"]
    sizes = shapes[:, 0] * shapes[:, 1]
    ends = np.cumsum(sizes)
    if ends[-1] != flat.size:
        raise ValueError("corrupt npz: shapes do not match data")
    maps = [flat[e - n : e].reshape(h, w) for e, n, (h, w) in zip(ends, sizes, shapes, strict=True)]
    return maps, [str(x) for x in labels]
