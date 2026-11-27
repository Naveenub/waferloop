"""python -m fab_ingest.loaders_cli LSWMD.pkl wm811k.npz --trusted   (one-time, in a sandbox)"""

import argparse
from pathlib import Path

from fab_ingest.loaders import convert_wm811k

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Convert WM-811K LSWMD.pkl to a pickle-free .npz")
    ap.add_argument("pkl", type=Path)
    ap.add_argument("npz", type=Path)
    ap.add_argument("--trusted", action="store_true", help="I vetted this pickle's origin")
    a = ap.parse_args()
    print(f"wrote {convert_wm811k(a.pkl, a.npz, trusted=a.trusted)} labelled maps to {a.npz}")
