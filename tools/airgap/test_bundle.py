from pathlib import Path

import pytest
import yaml

from tools.airgap.bundle import build, main, verify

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
    assert verify(out) == []
    (out / "m.bin").write_bytes(b"tampered")
    assert verify(out) == ["m.bin: hash mismatch"]
    (out / "m.bin").unlink()
    assert verify(out) == ["m.bin: missing"]
    (out / "m.bin").write_bytes(b"model")
    (out / "extra.sh").write_text("x")
    assert verify(out) == ["extra.sh: not in manifest"]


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
    assert main(["verify", str(tmp_path / "b")]) == 0
    (tmp_path / "b" / "a.tar").write_bytes(b"x")
    assert main(["verify", str(tmp_path / "b")]) == 1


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
