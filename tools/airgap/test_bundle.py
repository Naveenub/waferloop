import hashlib
import json
import tarfile
from pathlib import Path

import pytest
import yaml

from tools.airgap import bundle as B
from tools.airgap.bundle import build, main, root_hash, verify

REPO = Path(__file__).resolve().parents[2]


def _setup(tmp_path, digest="sha256:" + "a" * 64):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.tar").write_bytes(b"image-a")
    (src / "m.bin").write_bytes(b"model")
    (src / "m.LICENSE").write_bytes(b"Apache License")
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": [
        {"kind": "image", "ref": "x:1", "file": "a.tar", "digest": digest},
        {"kind": "model", "ref": "m", "file": "m.bin", "revision": "b" * 40, "licence": "Apache-2.0",  # noqa: E501
         "licence_file": "m.LICENSE", "review": "A. Reviewer on 2026-12-14"},
        {"kind": "licence", "ref": "m", "file": "m.LICENSE"},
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
    """Pen test PT-05: bundle.json and SHA256SUMS sit inside the bundle, so they can be rewritten."""  # noqa: E501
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
    (out / "SHA256SUMS").write_text(
        "".join(f"{e['sha256']}  {e['file']}\n" for e in meta["artifacts"])
    )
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
    assert (
        main(
            ["build", "--manifest", str(man), "--src", str(tmp_path), "--out", str(tmp_path / "o")]
        )
        == 2
    )
    good, src = _setup(tmp_path)
    assert (
        main(["build", "--manifest", str(good), "--src", str(src), "--out", str(tmp_path / "b")])
        == 0
    )
    root = root_hash(tmp_path / "b")
    assert main(["verify", str(tmp_path / "b")]) == 1  # unanchored is refused
    assert main(["verify", str(tmp_path / "b"), "--root", root]) == 0
    (tmp_path / "b" / "a.tar").write_bytes(b"x")
    assert main(["verify", str(tmp_path / "b"), "--root", root]) == 1


def test_repo_manifest_covers_every_k3s_image():
    refs = {
        a["ref"]
        for a in yaml.safe_load((REPO / "infra/airgap/manifest.yaml").read_text())["artifacts"]
    }
    used = set()
    for f in (REPO / "infra/k3s").glob("*.yaml"):
        for ln in f.read_text().splitlines():
            if ln.strip().startswith("image:") or "- image:" in ln:
                used.add(ln.split("image:", 1)[1].strip().strip("\"'"))
    used -= {"rancher/k3s:v1.30.5-k3s1"}  # cluster node image, not a workload
    missing = {u for u in used if u not in refs}
    assert not missing, missing


def _model(**kw):
    m = {"kind": "model", "ref": "m", "file": "m.bin", "revision": "b" * 40, "licence": "Apache-2.0",  # noqa: E501
         "licence_file": "m.LICENSE", "review": "A. Reviewer on 2026-12-14"}  # fmt: skip
    return [{**m, **kw}, {"kind": "licence", "ref": "m", "file": "m.LICENSE"}]


@pytest.mark.parametrize(
    "kw, expect",
    [
        ({"licence": "Llama-3.1"}, "allowlist"),
        ({"licence": None}, "allowlist"),
        ({"licence_file": "nope.LICENSE"}, "licence_file"),
        ({"revision": "main"}, "40-hex"),
    ],
)
def test_licence_and_pin_format_are_refused_even_in_dev_builds(tmp_path, kw, expect):
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": _model(**kw)}))
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.bin").write_bytes(b"w")
    (src / "m.LICENSE").write_bytes(b"l")
    with pytest.raises(ValueError, match=expect):
        build(man, src, tmp_path / "o", allow_unpinned=True)


def test_release_needs_revision_and_a_named_licence_review(tmp_path):
    problems = B.release_problems(_model(revision=None, review=None))
    assert any("no pinned revision" in p for p in problems)
    assert any("review not recorded" in p for p in problems)
    assert (
        B.release_problems(_model(review="somebody")) != []
    )  # a name without a date is not a review
    assert B.release_problems(_model()) == []


def test_malformed_digest_is_refused():
    assert B.structural_problems(
        [{"kind": "image", "ref": "x:1", "file": "a.tar", "digest": "sha256:abc"}]
    )


def test_set_pin_rewrites_one_line_and_keeps_comments():
    d = "sha256:" + "c" * 64
    text = '# keep me\n  - {kind: image, ref: "x:1", file: x.tar, digest: null}\n  - {kind: image, ref: "y:1", file: y.tar, digest: null}\n'  # noqa: E501
    out = B.set_pin(text, "x:1", d)
    assert out.splitlines()[0] == "# keep me"
    assert f'digest: "{d}"' in out.splitlines()[1] and "digest: null" in out.splitlines()[2]
    with pytest.raises(ValueError, match="exactly one"):
        B.set_pin(text, "z:1", d)
    with pytest.raises(ValueError, match="sha256"):
        B.set_pin(text, "x:1", "latest")


def test_repo_of_keeps_registry_ports():
    assert B.repo_of("ghcr.io/berriai/litellm:main-v1.55.3") == "ghcr.io/berriai/litellm"
    assert B.repo_of("localhost:5000/tools") == "localhost:5000/tools"
    assert B.repo_of("busybox") == "busybox"


def test_pin_pulls_then_records_repo_digest_and_local_image_id(tmp_path):
    reg, img = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    man = tmp_path / "m.yaml"
    man.write_text(
        'artifacts:\n'
        '  - {kind: image, ref: "postgres:16.4", file: p.tar, digest: null}\n'
        '  - {kind: image, ref: "waferloop/tools:p1", file: t.tar, digest: null, local: true}\n'
        '  - {kind: image, ref: "busybox:1", file: b.tar, digest: "sha256:' + "3" * 64 + '"}\n'
    )  # fmt: skip
    calls = []

    def run(cmd):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"] and "{{.Id}}" in cmd:
            return img + "\n"
        if cmd[:2] == ["docker", "inspect"]:
            return json.dumps([f"docker.io/library/postgres@{reg}"])
        return ""

    assert B.pin(man, run) == ["postgres:16.4", "waferloop/tools:p1"]
    text = man.read_text()
    assert f'digest: "{reg}"' in text and f'digest: "{img}"' in text
    assert ["docker", "pull", "-q", "postgres:16.4"] in calls
    assert not any("busybox" in " ".join(c) for c in calls)  # already pinned: untouched
    assert B.pin(man, run) == []


def test_save_pulls_by_digest_and_refuses_unpinned_or_swapped_local_image(tmp_path):
    d, local = "sha256:" + "a" * 64, "sha256:" + "d" * 64
    man = tmp_path / "m.yaml"
    man.write_text(
        'artifacts:\n'
        f'  - {{kind: image, ref: "ghcr.io/x/y:1", file: y.tar, digest: "{d}"}}\n'
        f'  - {{kind: image, ref: "waferloop/tools:p1", file: t.tar, digest: "{local}", local: true}}\n'  # noqa: E501
    )  # fmt: skip
    calls = []

    def run(cmd):
        calls.append(list(cmd))
        return local + "\n" if "{{.Id}}" in cmd else ""

    B.save(man, tmp_path / "src", run)
    assert ["docker", "pull", "-q", f"ghcr.io/x/y@{d}"] in calls
    assert ["docker", "tag", f"ghcr.io/x/y@{d}", "ghcr.io/x/y:1"] in calls
    assert not any(
        c[:2] == ["docker", "pull"] and "tools" in c[-1] for c in calls
    )  # local: never pulled
    with pytest.raises(ValueError, match="local image is"):
        B.save(man, tmp_path / "src", lambda cmd: "sha256:" + "e" * 64 + "\n")
    man.write_text('artifacts:\n  - {kind: image, ref: "x:1", file: x.tar, digest: null}\n')
    with pytest.raises(ValueError, match="no pinned digest"):
        B.save(man, tmp_path / "src", run)


def test_save_model_needs_a_licence_file_and_writes_it_out(tmp_path):
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": _model(file="m.tar")}))

    def fetch(repo, rev, dest):
        assert (repo, rev) == ("m", "b" * 40)
        dest.mkdir(parents=True)
        (dest / "w.safetensors").write_bytes(b"w")
        (dest / "LICENSE").write_text("Apache License")

    B.save(man, tmp_path / "src", lambda c: "", fetch_model=fetch)
    assert (tmp_path / "src/m.LICENSE").read_text() == "Apache License"
    assert (tmp_path / "src/m.tar").is_file()

    def no_licence(repo, rev, dest):
        dest.mkdir(parents=True)
        (dest / "w.safetensors").write_bytes(b"w")

    with pytest.raises(ValueError, match="no LICENSE"):
        B.save(man, tmp_path / "src2", lambda c: "", fetch_model=no_licence)


def test_verify_does_not_need_pyyaml(tmp_path):
    """The air-gapped host may have no PyYAML: importing the module and verifying must not touch it."""  # noqa: E501
    import subprocess
    import sys

    man, src = _setup(tmp_path)
    build(man, src, tmp_path / "out")
    code = (
        "import sys; sys.modules['yaml'] = None\n"
        "from pathlib import Path\n"
        "from tools.airgap.bundle import verify\n"
        f"assert verify(Path({str(tmp_path / 'out')!r}), allow_unanchored=True) == []\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=REPO)


def test_repo_manifest_tool_image_matches_the_lock_file_and_models_are_licensed():
    arts = yaml.safe_load((REPO / "infra/airgap/manifest.yaml").read_text())["artifacts"]
    assert B.structural_problems(arts) == []
    lock = dict(
        ln.split("=", 1)
        for ln in (REPO / "images/tools.lock.env").read_text().splitlines()
        if "=" in ln and not ln.startswith("#")
    )
    local = [a for a in arts if a.get("local")]
    assert [a["ref"] for a in local if a.get("target") != "k3s"] == [lock["IMAGE_TAG"]]
    refs = {a["ref"] for a in arts if a["kind"] == "model"}
    assert refs >= {"Qwen/Qwen3-Coder-30B-A3B-Instruct", "BAAI/bge-m3", "BAAI/bge-reranker-v2-m3"}
    assert {a["kind"] for a in arts} >= {"source", "wheels"}


def test_every_workload_image_is_pinned_by_tag_and_never_pulled_always():
    """Air-gapped nodes cannot pull: no `:latest`, no untagged image, no imagePullPolicy: Always."""
    files = [*(REPO / "infra").rglob("*.yaml"), *(REPO / "mcp").rglob("kustomization.yaml")]
    seen = set()
    for f in files:
        if "airgap" in f.parts:
            continue
        for ln in f.read_text().splitlines():
            ln = ln.strip().lstrip("- ")
            assert ln.replace(" ", "") != "imagePullPolicy:Always", f
            if ln.startswith("image:"):
                ref = ln.split(":", 1)[1].strip().strip("\"'")
                seen.add(ref)
                assert ":" in ref.rsplit("/", 1)[-1] and not ref.endswith(":latest"), (f, ref)
    assert seen


def test_check_command_passes_dev_and_fails_the_release_gate_until_pinned():
    assert main(["check"]) == 0
    # the repo manifest is deliberately unpinned until `make airgap-pin` has run
    assert main(["check", "--release"]) == 1


def test_licence_text_stands_in_when_the_snapshot_has_no_licence(tmp_path):
    man = tmp_path / "m.yaml"
    man.write_text(yaml.safe_dump({"artifacts": _model(file="m.tar", licence_text="MIT.txt")}))
    (tmp_path / "MIT.txt").write_text("MIT License")

    def fetch(repo, rev, dest):
        dest.mkdir(parents=True)

    B.save(man, tmp_path / "src", lambda c: "", fetch_model=fetch, repo_root=tmp_path)
    assert (tmp_path / "src/m.LICENSE").read_text() == "MIT License"
    with tarfile.open(tmp_path / "src/m.tar") as t:
        assert "m/LICENSE" in t.getnames()
