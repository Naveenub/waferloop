"""List container images in Kubernetes manifests (one per line); refuse unpinned ones.

`python -m tools.supplychain.images DIR...` exits 1 if any image has no tag or uses `:latest`. Digest pinning for the 
air-gap bundle stays in infra/airgap/manifest.yaml.
"""

import sys
from pathlib import Path

import yaml


def _walk(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "image" and isinstance(v, str):
                yield v
            else:
                yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def images(*dirs: str) -> set[str]:
    out: set[str] = set()
    for d in dirs:
        for f in sorted(Path(d).rglob("*.yaml")):
            for doc in yaml.safe_load_all(f.read_text()):
                out.update(_walk(doc))
    return out


def unpinned(refs) -> list[str]:
    bad = []
    for r in refs:
        name = r.rsplit("/", 1)[-1]
        if "@sha256:" in r:
            continue
        if ":" not in name or name.endswith(":latest"):
            bad.append(r)
    return sorted(bad)


if __name__ == "__main__":
    found = images(*sys.argv[1:])
    bad = unpinned(found)
    if bad:
        sys.exit("unpinned images: " + ", ".join(bad))
    print("\n".join(sorted(found)))
