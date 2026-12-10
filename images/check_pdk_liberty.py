"""Build-time check: /opt/pdk-liberty.txt must list exactly the liberty paths in adapters/open/pdk.py.

Run by tools-sky130.Dockerfile after `ciel enable` (a cheap layer, so a pdk.py edit does not redo the Nix closure).
The Dockerfile `ls` already fails the build if a path is missing; this fails it if the list and pdk.py disagree
(extra, missing or duplicated entry), so a new PDK or a renamed library cannot pass unnoticed.

    python3 check_pdk_liberty.py [/opt/pdk-liberty.txt]
"""

from __future__ import annotations

import os
import sys

from adapters.open.pdk import PDKS


def check(listed: list[str], expected: list[str], exists=os.path.isfile) -> list[str]:
    problems = []
    if len(listed) != len(set(listed)):
        problems.append("duplicate entries in the image's liberty list")
    for p in sorted(set(expected) - set(listed)):
        problems.append(f"in pdk.py but not in the image list: {p}")
    for p in sorted(set(listed) - set(expected)):
        problems.append(f"in the image list but not in pdk.py: {p}")
    for p in sorted(set(listed) & set(expected)):
        if not exists(p):
            problems.append(f"listed but not a file: {p}")
    return problems


def main(argv: list[str]) -> int:
    path = argv[1] if len(argv) > 1 else "/opt/pdk-liberty.txt"
    with open(path) as f:
        listed = [ln.strip() for ln in f if ln.strip()]
    problems = check(listed, [p.liberty for p in PDKS.values()])
    for p in problems:
        print(p, file=sys.stderr)
    if not problems:
        print(f"{path}: exactly the {len(listed)} pdk.py liberty paths")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
