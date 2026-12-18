"""P3 fab-plane eval gates (blueprint section 11): wafer-map classification, synthetic excursion injection, optional SECOM
FDC. Regression below threshold exits non-zero so CI blocks the merge.

Real-data runs (SECOM, WM-811K) happen only when their files are passed (not bundled, and not downloadable from the CI 
sandbox). They are gated only against floors in eval/real_gates.json, which exist only after `--calibrate` was run on a 
host with the datasets; until then they are reported, never gated. The easy synthetic set is solved perfectly by every 
classifier, so it cannot rank them; the hard synthetic benchmark (`--hard-models rf,cnn`) can, with a paired bootstrap CI 
on the accuracy gap. It is still synthetic. Convert LSWMD.pkl once with:
    python -m fab_ingest.loaders_cli LSWMD.pkl wm811k.npz --trusted
Then, on that host:
    make fab-eval ARGS="--secom-data secom.data --secom-labels secom_labels.data
        --wm811k-npz wm811k.npz --calibrate"   (one line)
and commit eval/real_gates.json (floor = measured - REAL_MARGIN, per model for WM-811K).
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

GATES = {
     "wafermap_synth_acc": 0.85,
     "wafermap_hard_acc_rf": 0.80,  # hard synthetic maps: the easy set scores 100% for every model
     "excursion_detect_rate": 0.9,
     "excursion_top1_rate": 0.8,
}
HARD = 1.0  # synth_wafer_map difficulty for the discriminating benchmark
REAL_GATES_PATH = Path(__file__).with_name("real_gates.json")
REAL_MARGIN = 0.05  # floor = measured - margin; absorbs split/seed noise, still catches regressions
SECOM_GATED = ("secom_auc_q", "secom_auc_t2", "secom_auc_exceed")
WM811K_GATED = ("wm811k_acc", "wm811k_macro_f1")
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


def wafermap_hard(
    models: tuple[str, ...] = ("rf",),
    seed: int = 1,
    n_train: int = 60,
    n_test: int = 40,
    hard: float = HARD,
    boot: int = 2000,
) -> dict[str, float]:
    """Same hard synthetic split for every model, so models can actually be ranked.

    The easy synthetic set is solved perfectly by both the RF and the CNN, which says nothing about which is better. Here 
    every model trains on identical weakened-signal, distractor-laden, rotated maps; accuracy and macro-F1 are reported per 
    model, and for every non-rf model the paired bootstrap 95% CI of (acc_model - acc_rf) over the shared test maps. 
    `distinguishable` is 1.0 only when that CI excludes zero. This is still synthetic: real WM-811K stays the deciding 
    number.
    """
    from sklearn.metrics import f1_score

    rng = np.random.default_rng(seed)
    tr, trl, te, tel = [], [], [], []
    for cls in wafermap.CLASSES:
        tr += [wafermap.synth_wafer_map(cls, rng, hard=hard) for _ in range(n_train)]
        trl += [cls] * n_train
        te += [wafermap.synth_wafer_map(cls, rng, hard=hard) for _ in range(n_test)]
        tel += [cls] * n_test
    out: dict[str, float] = {}
    hits: dict[str, np.ndarray] = {}
    for m in models:
        pred = wafermap.make_classifier(m, seed=seed).fit(tr, trl).predict(te)
        hits[m] = np.array([p == t for p, t in zip(pred, tel, strict=True)], dtype=float)
        out[f"wafermap_hard_acc_{m}"] = float(hits[m].mean())
        out[f"wafermap_hard_f1_{m}"] = float(f1_score(tel, pred, average="macro"))
    if "rf" in hits:
        brng = np.random.default_rng(seed)
        idx = brng.integers(0, len(tel), size=(boot, len(tel)))
        for m in models:
            if m == "rf":
                continue
            d = hits[m] - hits["rf"]
            diffs = d[idx].mean(axis=1)
            lo, hi = (float(v) for v in np.percentile(diffs, [2.5, 97.5]))
            out[f"wafermap_hard_acc_diff_{m}_minus_rf"] = float(d.mean())
            out[f"wafermap_hard_diff_ci_lo_{m}"] = lo
            out[f"wafermap_hard_diff_ci_hi_{m}"] = hi
            out[f"wafermap_hard_distinguishable_{m}"] = float(lo > 0 or hi < 0)
    return out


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
        "secom_auc_exceed": float(roc_auc_score(test_y, s.exceed)),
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


def load_real_gates(path: Path = REAL_GATES_PATH) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {}


def real_gates_for(wm811k_model: str, path: Path = REAL_GATES_PATH) -> dict[str, float]:
    g = load_real_gates(path)
    return {**g.get("secom", {}), **g.get("wm811k", {}).get(wm811k_model, {})}


def calibrate(m: dict[str, float], wm811k_model: str, path: Path = REAL_GATES_PATH) -> dict:
    """Set floors from measured real-data metrics; merges into the existing file."""
    g = load_real_gates(path)
    floor = lambda v: round(max(0.0, v - REAL_MARGIN), 2)  # noqa: E731
    if all(k in m for k in SECOM_GATED[:2]):  # the exceedance floor is added when it was measured
        g["secom"] = {k: floor(m[k]) for k in SECOM_GATED if k in m}
    if all(k in m for k in WM811K_GATED):
        g.setdefault("wm811k", {})[wm811k_model] = {k: floor(m[k]) for k in WM811K_GATED}
    path.write_text(json.dumps(g, indent=2, sort_keys=True) + "\n")
    return g


def run(
    secom: tuple[Path, Path] | None = None,
    wm811k: Path | None = None,
    wm811k_model: str = "rf",
    do_calibrate: bool = False,
    real_gates_path: Path | None = None,
    hard_models: tuple[str, ...] = ("rf",),
) -> tuple[dict, bool]:
    real_gates_path = real_gates_path or REAL_GATES_PATH  # None would crash after the long run
    m: dict[str, float] = {
        "wafermap_synth_acc": wafermap_synth_acc(),
        **wafermap_hard(hard_models),
        **excursion_injection(),
    }
    if secom:
        m.update(secom_auc(*secom))
    if wm811k:
        m.update(wm811k_eval(wm811k, model=wm811k_model))
    if do_calibrate:
        if not (secom or wm811k):
            raise SystemExit("--calibrate needs --secom-* and/or --wm811k-npz")
        calibrate(m, wm811k_model, real_gates_path)
    real = {k: v for k, v in real_gates_for(wm811k_model, real_gates_path).items() if k in m}
    ok = all(m[k] >= v for k, v in {**GATES, **real}.items())
    return m, ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--secom-data", type=Path)
    ap.add_argument("--secom-labels", type=Path)
    ap.add_argument("--wm811k-npz", type=Path)
    ap.add_argument("--wm811k-model", choices=["rf", "cnn"], default="rf")
    ap.add_argument("--calibrate", action="store_true", help="write eval/real_gates.json")
    ap.add_argument(
        "--hard-models",
        default="rf",
        help="comma list for the hard synthetic benchmark, e.g. rf,cnn (cnn needs the cnn extra)",
    )    
    a = ap.parse_args()
    hard_models = tuple(x for x in a.hard_models.split(",") if x)
    if hard_models and "rf" not in hard_models:
        ap.error("--hard-models must include rf (the CI-gated baseline)")
    secom_args = (a.secom_data, a.secom_labels) if a.secom_data and a.secom_labels else None
    metrics, passed = run(
        secom_args, a.wm811k_npz, a.wm811k_model, a.calibrate, hard_models=hard_models
    )
    print(
        json.dumps(
            {
                "wm811k_model": a.wm811k_model,
                "metrics": metrics,
                "gates": {**GATES, **real_gates_for(a.wm811k_model)},
                "pass": passed,
            },
            indent=2,
        )
    )
    sys.exit(0 if passed else 1)
