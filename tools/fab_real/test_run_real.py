import json
import zipfile

import numpy as np
import pandas as pd
import pytest
from fab_analytics import wafermap
from fab_ingest.loaders import load_secom

from tools.fab_real import run_real


def _secom_zip(tmp_path, n=run_real.SECOM_ROWS, m=run_real.SECOM_COLS, shuffle=False):
    rng = np.random.default_rng(0)
    x = rng.normal(size=(n, m))
    y = rng.random(n) < 0.07
    x[np.ix_(y, [3, 7, 12])] += 4
    x[rng.random((n, m)) < 0.04] = np.nan
    base = pd.Timestamp("2008-07-19 11:55")
    stamps = [(base + pd.Timedelta(hours=i)).strftime("%d/%m/%Y %H:%M:%S") for i in range(n)]
    order = rng.permutation(n) if shuffle else np.arange(n)
    data = "\n".join(" ".join("NaN" if np.isnan(v) else f"{v:.4f}" for v in x[i]) for i in order)
    labs = "\n".join(f'{1 if y[i] else -1} "{stamps[i]}"' for i in order)
    zp = tmp_path / "secom.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("secom.data", data)
        z.writestr("secom_labels.data", labs)
    return zp


def test_load_secom_sorts_unordered_rows(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    d, lab = run_real.unzip_secom(_secom_zip(tmp_path, n=200, m=20, shuffle=True), out)
    x, y = load_secom(d, lab)
    assert x.index.is_monotonic_increasing and (x.index == y.index).all()
    assert len(x) == 200


def test_secom_shape_check_rejects_wrong_file(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    d, lab = run_real.unzip_secom(_secom_zip(tmp_path, n=200, m=20), out)
    with pytest.raises(SystemExit, match="expected"):
        run_real.check_secom_shape(d, lab)


def test_unzip_rejects_zip_missing_files(tmp_path):
    zp = tmp_path / "bad.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("other.txt", "x")
    with pytest.raises(SystemExit, match="secom.data"):
        run_real.unzip_secom(zp, tmp_path)


def test_download_failure_is_a_clear_exit(tmp_path):
    with pytest.raises(SystemExit, match="cannot download SECOM"):
        run_real.fetch_secom(tmp_path / "s.zip", url="http://127.0.0.1:9/secom.zip", timeout=2)


def test_end_to_end_on_real_shaped_files(tmp_path, monkeypatch):
    monkeypatch.setattr("eval.fab_eval.REAL_GATES_PATH", tmp_path / "gates.json")
    rng = np.random.default_rng(0)
    rows = [
        {
            "waferMap": wafermap.synth_wafer_map(c, rng, int(rng.integers(30, 50))),
            "failureType": np.array([[c]], dtype=object),
        }
        for c in ("none", "Center", "Edge-Ring", "Scratch")
        for _ in range(40)
    ]
    pkl = tmp_path / "LSWMD.pkl"
    pd.DataFrame(rows).to_pickle(pkl)
    res = tmp_path / "res.json"
    rc = run_real.main(
        ["--secom-zip", str(_secom_zip(tmp_path)), "--wm811k-pkl", str(pkl), "--results", str(res)]
    )
    m = json.loads(res.read_text())["metrics"]
    assert rc == 0 and m["secom_auc_q"] > 0.7 and m["wm811k_macro_f1"] > 0.8


def test_checklist_lines_format():
    m = {
        "secom_auc_q": 0.71,
        "secom_auc_t2": 0.6,
        "wm811k_n": 10.0,
        "wm811k_acc": 0.9,
        "wm811k_macro_f1": 0.8,
        "wm811k_recall_Loc": 0.5,
    }
    a, b = run_real.checklist_lines(m, "rf")
    assert "Q=0.710" in a and "Loc=0.50" in b
