"""One command for the two open P3 runs: SECOM and WM-811K on the real files.

    python -m tools.fab_real.run_real --secom-zip secom.zip --wm811k-pkl LSWMD.pkl --calibrate
    python -m tools.fab_real.run_real --download-secom            # fetches UCI dataset 179

Neither dataset is bundled and neither is reachable from the CI sandbox, so run this on a host that can reach them. Output
is eval/real_results.json plus a block of lines to paste into docs/phase-3-checklist.md. WM-811K needs the Kaggle file by
hand (Kaggle requires a login).

The pickle is converted in a child process (`fab_ingest.loaders_cli`), so only that process ever unpickles; this process
reads the pickle-free .npz.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from eval import fab_eval

SECOM_URL = "https://archive.ics.uci.edu/static/public/179/secom.zip"
SECOM_ROWS, SECOM_COLS = 1567, 590
RESULTS = Path(fab_eval.__file__).with_name("real_results.json")


def fetch_secom(dest: Path, url: str = SECOM_URL, timeout: float = 60.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - fixed https URL
            dest.write_bytes(r.read())
    except OSError as e:
        raise SystemExit(
            f"cannot download SECOM ({e}); fetch {url} by hand and use --secom-zip"
        ) from e
    return dest


def unzip_secom(zip_path: Path, out: Path) -> tuple[Path, Path]:
    with zipfile.ZipFile(zip_path) as z:
        names = {Path(n).name: n for n in z.namelist()}
        for need in ("secom.data", "secom_labels.data"):
            if need not in names:
                raise SystemExit(f"{zip_path} has no {need}: got {sorted(names)}")
            (out / need).write_bytes(z.read(names[need]))  # flat names: no zip-slip
    return out / "secom.data", out / "secom_labels.data"


def check_secom_shape(data: Path, labels: Path) -> None:
    """Fail loudly if this is not the published 1567 x 590 file (wrong dataset, truncated, ...)."""
    from fab_ingest.loaders import load_secom

    x, y = load_secom(data, labels)
    if x.shape != (SECOM_ROWS, SECOM_COLS):
        raise SystemExit(f"SECOM shape {x.shape}, expected {(SECOM_ROWS, SECOM_COLS)}")
    if not x.index.is_monotonic_increasing:
        raise SystemExit("SECOM timestamps not sorted after load (the time split would leak)")
    print(f"SECOM ok: {x.shape}, fails={int(y.sum())} ({y.mean():.1%})", file=sys.stderr)


def convert_pkl(pkl: Path, npz: Path) -> None:
    subprocess.run(  # child process: the only place the pickle is read
        [sys.executable, "-m", "fab_ingest.loaders_cli", str(pkl), str(npz), "--trusted"],
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
    )


def checklist_lines(m: dict, model: str) -> list[str]:
    out = []
    if "secom_auc_q" in m:
        line = f"SECOM: AUC Q={m['secom_auc_q']:.3f} T2={m['secom_auc_t2']:.3f}"
        if "secom_auc_exceed" in m:
            line += f" exceed={m['secom_auc_exceed']:.3f}"
        out.append(line)
    if "wm811k_acc" in m:
        rec = ", ".join(
            f"{k[len('wm811k_recall_') :]}={v:.2f}" for k, v in sorted(m.items()) if "recall_" in k
        )
        out.append(
            f"WM-811K ({model}, n={int(m['wm811k_n'])}): acc={m['wm811k_acc']:.3f} "
            f"macro-F1={m['wm811k_macro_f1']:.3f}; recall {rec}"
        )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--secom-zip", type=Path)
    ap.add_argument("--download-secom", action="store_true")
    ap.add_argument("--wm811k-pkl", type=Path, help="Kaggle LSWMD.pkl (vet its origin)")
    ap.add_argument("--wm811k-npz", type=Path, help="already converted; skips the pickle step")
    ap.add_argument("--wm811k-model", choices=["rf", "cnn"], default="rf")
    ap.add_argument("--calibrate", action="store_true", help="write eval/real_gates.json")
    ap.add_argument("--results", type=Path, default=RESULTS)
    a = ap.parse_args(argv)
    if not (a.secom_zip or a.download_secom or a.wm811k_pkl or a.wm811k_npz):
        ap.error("give --secom-zip/--download-secom and/or --wm811k-pkl/--wm811k-npz")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        secom = None
        if a.secom_zip or a.download_secom:
            zp = a.secom_zip or fetch_secom(tmp / "secom.zip")
            secom = unzip_secom(zp, tmp)
            check_secom_shape(*secom)
        npz = a.wm811k_npz
        if a.wm811k_pkl:
            npz = tmp / "wm811k.npz"
            convert_pkl(a.wm811k_pkl, npz)
        m, ok = fab_eval.run(secom, npz, a.wm811k_model, a.calibrate)

    a.results.write_text(
        json.dumps({"model": a.wm811k_model, "metrics": m, "pass": ok}, indent=2) + "\n"
    )
    print("\n".join(checklist_lines(m, a.wm811k_model)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
