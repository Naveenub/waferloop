from eval.fab_eval import GATES, run


def test_fab_gates_pass():
    metrics, ok = run()
    assert ok, {k: (metrics[k], v) for k, v in GATES.items()}
    assert metrics["excursion_false_alarm_rate"] <= 0.1


def _secom_files(tmp_path, n=400, m=590):
    """SECOM-shaped: 590 cols, ~4% NaN, 100 constant cols, ~7% fails with a few shifted sensors."""
    import numpy as np

    rng = np.random.default_rng(0)
    x = rng.normal(size=(n, m))
    y = rng.random(n) < 0.07
    x[np.ix_(y, [3, 17, 42])] += 4
    x[:, 200:300] = 1.0
    x[rng.random((n, m)) < 0.04] = np.nan
    (tmp_path / "secom.data").write_text(
        "\n".join(" ".join("NaN" if np.isnan(v) else f"{v:.4f}" for v in r) for r in x)
    )
    (tmp_path / "secom_labels.data").write_text(
        "\n".join(
            f'{1 if f else -1} "{1 + i // 24:02d}/08/2008 {i % 24:02d}:00:00"'
            for i, f in enumerate(y)
        )
    )
    return tmp_path / "secom.data", tmp_path / "secom_labels.data"


def test_secom_path_runs_on_secom_shaped_files(tmp_path):
    from eval.fab_eval import secom_auc

    out = secom_auc(*_secom_files(tmp_path))
    # uncorrelated noise has no PCA subspace to speak of: the shift shows up in Q, not T2
    assert out["secom_auc_q"] > 0.7 and 0 <= out["secom_auc_t2"] <= 1


def test_wm811k_pickle_to_npz_to_eval(tmp_path):
    import numpy as np
    import pandas as pd
    from fab_analytics import wafermap
    from fab_ingest.loaders import convert_wm811k, load_wm811k_npz

    from eval.fab_eval import wm811k_eval

    rng = np.random.default_rng(0)
    rows = []
    for cls in ("none", "Center", "Edge-Ring", "Scratch"):
        for _ in range(40):
            size = int(rng.integers(30, 50))  # real maps vary in size
            rows.append(
                {
                    "waferMap": wafermap.synth_wafer_map(cls, rng, size),
                    "failureType": np.array([[cls]], dtype=object),
                }
            )
    rows.append(
        {"waferMap": np.ones((5, 5)), "failureType": np.array([], dtype=object)}
    )  # unlabelled
    pkl = tmp_path / "LSWMD.pkl"
    pd.DataFrame(rows).to_pickle(pkl)

    npz = tmp_path / "wm.npz"
    assert convert_wm811k(pkl, npz, trusted=True) == 160  # unlabelled row dropped
    maps, labels = load_wm811k_npz(npz)
    assert len(maps) == 160 and len({m.shape for m in maps}) > 1
    out = wm811k_eval(npz, max_per_class=40)
    assert out["wm811k_macro_f1"] > 0.8 and "wm811k_recall_Scratch" in out


def test_calibrate_sets_floors_and_gates_real_metrics(tmp_path):
    from eval.fab_eval import REAL_MARGIN, calibrate, real_gates_for

    path = tmp_path / "real_gates.json"
    assert real_gates_for("rf", path) == {}  # no file -> real data reported, not gated
    m = {"secom_auc_q": 0.70, "secom_auc_t2": 0.60, "wm811k_acc": 0.90, "wm811k_macro_f1": 0.80}
    calibrate(m, "rf", path)
    g = real_gates_for("rf", path)
    assert g["secom_auc_q"] == round(0.70 - REAL_MARGIN, 2)
    assert g["wm811k_macro_f1"] == round(0.80 - REAL_MARGIN, 2)
    assert real_gates_for("cnn", path) == {k: v for k, v in g.items() if k.startswith("secom")}
