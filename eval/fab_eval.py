"""P3 fab-plane eval gates (blueprint section 11): wafer-map classification, synthetic excursion
injection, optional SECOM FDC. Regression below threshold exits non-zero so CI blocks the merge.

Real-data runs (SECOM, WM-811K) happen only when their files are passed (not bundled, and not
downloadable from the CI sandbox); they are reported, never gated, because no threshold has been
measured on real data yet. Convert LSWMD.pkl once with:
    python -m fab_ingest.loaders_cli LSWMD.pkl wm811k.npz --trusted
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from fab_analytics import excursion, fdc, spc, wafermap
from fab_analytics.tables import build_wafer_table
from fab_ingest import MemorySink, ingest
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

GATES = {"wafermap_synth_acc": 0.85, "excursion_detect_rate": 0.9, "excursion_top1_rate": 0.8}
ETCH_TOOLS = [("ETCH-01", "A"), ("ETCH-01", "B"), ("ETCH-02", "A"), ("ETCH-02", "B")]
FAULT_START, BASELINE_N = 60, 50


def wafermap_synth_acc(seed: int = 1, n_train: int = 40, n_test: int = 20) -> float:
    rng = np.random.default_rng(seed)
    tr, trl, te, tel = [], [], [], []
    for cls in wafermap.CLASSES:
        tr += [wafermap.synth_wafer_map(cls, rng) for _ in range(n_train)]
        trl += [cls] * n_train
        te += [wafermap.synth_wafer_map(cls, rng) for _ in range(n_test)]
        tel += [cls] * n_test
    pred = wafermap.WaferMapClassifier().fit(tr, trl).predict(te)
    return float(np.mean([p == t for p, t in zip(pred, tel, strict=True)]))


def excursion_injection(n: int = 12) -> dict[str, float]:
    ids = equipment_ids()
    detected = top1 = false_alarms = 0
    delays: list[int] = []
    for i in range(n):
        eq, ch = ETCH_TOOLS[i % len(ETCH_TOOLS)]
        out = simulate_line(40, 5, Fault(eq, ch, FAULT_START), seed=100 + i)
        sink = MemorySink()
        ingest(out.messages, out.measurements, sink, TENANT_ID, ids)
        t = build_wafer_table(sink.topics)
        x = t["CD_nm"].to_numpy()
        lim = spc.limits_from_baseline(x[:BASELINE_N])
        # Phase II only: limits come from the first BASELINE_N wafers, monitoring starts after.
        hits = [BASELINE_N + h.index for h in spc.evaluate(x[BASELINE_N:], lim)]
        first = min(hits, default=None)
        if first is not None and first < FAULT_START:
            false_alarms += 1
        elif first is not None:
            detected += 1
            delays.append(first - FAULT_START)
        t["flag"] = (t["CD_nm"] - lim.cl).abs() > 2.5 * lim.sigma
        hyps = excursion.rank_commonality(t, "flag", ["etch_tool", "litho_tool", "dep_tool"])
        want = f"{str(ids[eq])[-4:]}/{ch}"
        top1 += bool(hyps) and (hyps[0].factor, hyps[0].level) == ("etch_tool", want)
    return {
        "excursion_detect_rate": detected / n,
        "excursion_top1_rate": top1 / n,
        "excursion_false_alarm_rate": false_alarms / n,
        "mean_detect_delay_wafers": float(np.mean(delays)) if delays else float("nan"),
    }


def secom_auc(data: Path, labels: Path) -> dict[str, float]:
    from fab_ingest.loaders import load_secom
    from sklearn.metrics import roc_auc_score

    x, y = load_secom(data, labels)
    cut = int(len(x) * 0.6)  # train on the earliest passing wafers, score the rest
    train = x.iloc[:cut][y.iloc[:cut] == 0]
    test_x, test_y = x.iloc[cut:], y.iloc[cut:]
    s = fdc.FdcModel().fit(train).score(test_x)
    return {
        "secom_auc_q": float(roc_auc_score(test_y, s.q)),
        "secom_auc_t2": float(roc_auc_score(test_y, s.t2)),
    }


def wm811k_eval(
    npz: Path, max_per_class: int = 2000, seed: int = 0, model: str = "rf"
) -> dict[str, float]:
    """Stratified 70/30 split on real labelled maps. Macro-F1 is the headline: 'none' dominates."""
    from fab_ingest.loaders import load_wm811k_npz
    from sklearn.metrics import accuracy_score, f1_score, recall_score
    from sklearn.model_selection import train_test_split

    maps, labels = load_wm811k_npz(npz)
    rng = np.random.default_rng(seed)
    labels_a = np.array(labels)
    keep: list[int] = []
    for c in np.unique(labels_a):
        idx = np.flatnonzero(labels_a == c)
        keep += rng.permutation(idx)[:max_per_class].tolist()
    maps = [maps[i] for i in keep]
    labels = [labels[i] for i in keep]
    tr_m, te_m, tr_y, te_y = train_test_split(
        maps, labels, test_size=0.3, stratify=labels, random_state=seed
    )
    pred = wafermap.make_classifier(model, seed=seed).fit(tr_m, tr_y).predict(te_m)
    out = {
        "wm811k_n": float(len(maps)),
        "wm811k_acc": float(accuracy_score(te_y, pred)),
        "wm811k_macro_f1": float(f1_score(te_y, pred, average="macro")),
    }
    for c in sorted(set(te_y)):
        out[f"wm811k_recall_{c}"] = float(recall_score(te_y, pred, labels=[c], average="macro"))
    return out


def run(
    secom: tuple[Path, Path] | None = None, wm811k: Path | None = None, wm811k_model: str = "rf"
) -> tuple[dict, bool]:
    m: dict[str, float] = {"wafermap_synth_acc": wafermap_synth_acc(), **excursion_injection()}
    if secom:
        m.update(secom_auc(*secom))
    if wm811k:
        m.update(wm811k_eval(wm811k, model=wm811k_model))
    ok = all(m[k] >= v for k, v in GATES.items())
    return m, ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--secom-data", type=Path)
    ap.add_argument("--secom-labels", type=Path)
    ap.add_argument("--wm811k-npz", type=Path)
    ap.add_argument("--wm811k-model", choices=["rf", "cnn"], default="rf")
    a = ap.parse_args()
    secom_args = (a.secom_data, a.secom_labels) if a.secom_data and a.secom_labels else None
    metrics, passed = run(secom_args, a.wm811k_npz, a.wm811k_model)
    print(
        json.dumps(
            {"wm811k_model": a.wm811k_model, "metrics": metrics, "gates": GATES, "pass": passed},
            indent=2,
        )
    )
    sys.exit(0 if passed else 1)
