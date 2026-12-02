"""Air-gap bundle: build and verify. `python -m tools.airgap.bundle {save,build,verify} ...`

save   docker save every image in the manifest into SRC (needs Docker and network; not tested here)
build  copy the manifest's files from SRC into OUT, write bundle.json  SHA256SUMS. Refuses images
       without a pinned digest and any missing file.
verify recompute every hash in OUT (run this inside the air gap before installing)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load(manifest: Path) -> list[dict]:
    arts = yaml.safe_load(manifest.read_text())["artifacts"]
    names = [a["file"] for a in arts]
    if len(set(names)) != len(names) or any("/" in n or n.startswith(".") for n in names):
        raise ValueError("artifact files must be unique plain file names")
    return arts


def build(manifest: Path, src: Path, out: Path, allow_unpinned: bool = False) -> dict:
    arts = _load(manifest)
    problems = []
    for a in arts:
        if a["kind"] == "image" and not a.get("digest") and not allow_unpinned:
            problems.append(f"{a['ref']}: no pinned digest")
        if not (src / a["file"]).is_file():
            problems.append(f"{a['file']}: missing in {src}")
    if problems:
        raise ValueError("; ".join(problems))
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for a in arts:
        shutil.copy2(src / a["file"], out / a["file"])
        entries.append({**a, "sha256": sha256(out / a["file"]), "bytes": (out / a["file"]).stat().st_size})
    (out / "bundle.json").write_text(json.dumps({"artifacts": entries}, indent=2, sort_keys=True))
    (out / "SHA256SUMS").write_text("".join(f"{e['sha256']}  {e['file']}\n" for e in entries))
    return {"artifacts": entries}


def verify(bundle: Path) -> list[str]:
    """Problems found; empty means the bundle is intact and complete."""
    meta = json.loads((bundle / "bundle.json").read_text())["artifacts"]
    problems = []
    for e in meta:
        p = bundle / e["file"]
        if not p.is_file():
            problems.append(f"{e['file']}: missing")
        elif sha256(p) != e["sha256"]:
            problems.append(f"{e['file']}: hash mismatch")
    sums = {ln.split("  ", 1)[1]: ln.split("  ", 1)[0] for ln in (bundle / "SHA256SUMS").read_text().splitlines()}
    if sums != {e["file"]: e["sha256"] for e in meta}:
        problems.append("SHA256SUMS does not match bundle.json")
    known = {e["file"] for e in meta} | {"bundle.json", "SHA256SUMS"}
    problems += [f"{p.name}: not in manifest" for p in bundle.iterdir() if p.name not in known]
    return problems


def save(manifest: Path, src: Path) -> None:
    src.mkdir(parents=True, exist_ok=True)
    for a in _load(manifest):
        if a["kind"] == "image":
            subprocess.run(["docker", "pull", a["ref"]], check=True)
            subprocess.run(["docker", "save", "-o", str(src / a["file"]), a["ref"]], check=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("save", "build"):
        s = sub.add_parser(name)
        s.add_argument("--manifest", type=Path, default=Path("infra/airgap/manifest.yaml"))
        s.add_argument("--src", type=Path, required=True)
        if name == "build":
            s.add_argument("--out", type=Path, required=True)
            s.add_argument("--allow-unpinned", action="store_true")
    sub.add_parser("verify").add_argument("bundle", type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "save":
            save(a.manifest, a.src)
        elif a.cmd == "build":
            build(a.manifest, a.src, a.out, a.allow_unpinned)
        else:
            problems = verify(a.bundle)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
    except ValueError as e:
        print(f"airgap: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
