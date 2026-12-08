from pathlib import Path

import pytest
import yaml

import hashlib
import json

from tools.airgap.bundle import build, main, root_hash, verify

REPO = Path(__file__).resolve().parents[2]


def _setup(tmp_path, digest="sha256:" + "a" * 64):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.tar").write_bytes(b"image-a")
    (src / "m.bin").write_bytes(b"model")
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": [
        {"kind": "image", "ref": "x:1", "file": "a.tar", "digest": digest},
        {"kind": "model", "ref": "m", "file": "m.bin"},
    ]}))  # fmt: skip
    return man, src


def test_build_then_verify_clean_and_detects_tamper(tmp_path):
    man, src = _setup(tmp_path)
    out = tmp_path / "out"
    build(man, src, out)
    root = root_hash(out)
    assert verify(out, root) == []    
    (out / "m.bin").write_bytes(b"tampered")
    assert verify(out, root) == ["m.bin: hash mismatch"]
    (out / "m.bin").unlink()
    assert verify(out, root) == ["m.bin: missing or not a regular file"]
    (out / "m.bin").write_bytes(b"model")
    (out / "extra.sh").write_text("x")
    assert verify(out, root) == ["extra.sh: not in manifest"]


def test_swap_with_rewritten_manifest_is_caught_only_with_the_root(tmp_path):
    """Pen test PT-05: bundle.json and SHA256SUMS sit inside the bundle, so they can be rewritten."""
    man, src = _setup(tmp_path)
    out = tmp_path / "out"
    build(man, src, out)
    root = root_hash(out)
    (out / "a.tar").write_bytes(b"EVIL")
    meta = json.loads((out / "bundle.json").read_text())
    for e in meta["artifacts"]:
        if e["file"] == "a.tar":
            e["sha256"] = hashlib.sha256(b"EVIL").hexdigest()
    (out / "bundle.json").write_text(json.dumps(meta, indent=2, sort_keys=True))
    (out / "SHA256SUMS").write_text("".join(f"{e['sha256']}  {e['file']}\n" for e in meta["artifacts"]))
    assert verify(out, allow_unanchored=True) == []  # the self-check is fooled, as before
    assert verify(out, root) == ["bundle.json does not match the expected root hash"]
    assert verify(out)  # no root and no opt-out: refused


def test_verify_survives_malformed_and_hostile_bundles(tmp_path):
    man, src = _setup(tmp_path)
    out = tmp_path / "out"
    build(man, src, out)
    (out / "SHA256SUMS").write_text("garbage\n")
    assert verify(out, allow_unanchored=True)  # reported, not an IndexError
    build(man, src, out)
    (out / "m.bin").unlink()
    (out / "m.bin").symlink_to(src / "m.bin")  # same bytes, but a link out of the bundle
    assert verify(out, allow_unanchored=True) == ["m.bin: missing or not a regular file"]
    

def test_build_refuses_unpinned_and_missing(tmp_path):
    man, src = _setup(tmp_path, digest=None)
    with pytest.raises(ValueError, match="no pinned digest"):
        build(man, src, tmp_path / "o")
    build(man, src, tmp_path / "o", allow_unpinned=True)
    (src / "m.bin").unlink()
    with pytest.raises(ValueError, match="missing"):
        build(man, src, tmp_path / "o2", allow_unpinned=True)


def test_manifest_rejects_path_tricks_and_cli_exit_codes(tmp_path):
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": [{"kind": "doc", "ref": "d", "file": "../x"}]}))
    assert main(["build", "--manifest", str(man), "--src", str(tmp_path), "--out", str(tmp_path / "o")]) == 2
    good, src = _setup(tmp_path)
    assert main(["build", "--manifest", str(good), "--src", str(src), "--out", str(tmp_path / "b")]) == 0
    root = root_hash(tmp_path / "b")
    assert main(["verify", str(tmp_path / "b")]) == 1  # unanchored is refused
    assert main(["verify", str(tmp_path / "b"), "--root", root]) == 0
    (tmp_path / "b" / "a.tar").write_bytes(b"x")
    assert main(["verify", str(tmp_path / "b"), "--root", root]) == 1


def test_repo_manifest_covers_every_k3s_image():
    refs = {a["ref"] for a in yaml.safe_load((REPO / "infra/airgap/manifest.yaml").read_text())["artifacts"]}
    used = set()
    for f in (REPO / "infra/k3s").glob("*.yaml"):
        for ln in f.read_text().splitlines():
            if ln.strip().startswith("image:") or "- image:" in ln:
                used.add(ln.split("image:", 1)[1].strip().strip("\"'"))
    used -= {"rancher/k3s:v1.30.5-k3s1"}  # cluster node image, not a workload
    missing = {u for u in used if u not in refs}
    assert not missing, missing
