"""Air-gap bundle: pin, save, build, verify. `python -m tools.airgap.bundle {pin,save,build,verify}`

pin    resolve every `digest: null` image (and local image ID), write it into the manifest. Needs Docker and network: run 
       on the connected build host, review the diff, commit it.
save   fetch every artifact into SRC (needs Docker, network, and for models `huggingface_hub`):
         image   registry images are pulled BY DIGEST (the registry refuses another manifest), then saved; `local: true` 
                 images (our tool image) are saved only if the image ID matches
         model   snapshot at the pinned revision, tarred; refuses a snapshot without a LICENSE file and copies that file 
                 out as the model's `licence_file` artifact
         wheels  `pip download` of the `data` extra, for the offline migration step
         source  `git archive HEAD`: the manifests the installer applies are the hashed ones
build  copy the manifest's files from SRC into OUT, write bundle.json and SHA256SUMS. Refuses images without a pinned 
       digest, models without a pinned revision, an allowed licence and a named licence review, and any missing file. A 
       disallowed licence is refused even with `--allow-unpinned`.
check  manifest gate, no Docker or network: pins well-formed, licences allowed. `--release` also fails on any unpinned 
       image or model and any model licence review not yet recorded.
verify recompute every hash in OUT (run this inside the air gap before installing). bundle.json and SHA256SUMS live inside 
       the bundle, so an attacker who swaps a file can rewrite both: verify therefore needs `--root <sha256 of  
       bundle.json>`, which `build` prints and the operator carries separately (signed release note, ticket). 
       `--allow-unanchored` is for dev only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
# "A. Reviewer on 2026-12-14": the same shape as the counsel sign-off line
REVIEW = re.compile(r"\S.* on \d{4}-\d{2}-\d{2}")
KINDS = {"image", "model", "licence", "wheels", "source", "doc"}
# SPDX ids we redistribute without a further decision. Anything else (Llama, Gemma, OpenRAIL, CC-BY-NC, unknown) is 
# refused until someone edits this set in a reviewed commit.
LICENCE_ALLOW = frozenset({"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause"})

Run = Callable[[Sequence[str]], str]


def root_hash(bundle: Path) -> str:
    """The value to record out of band: sha256 of bundle.json, which pins every file's hash."""
    return sha256(bundle / "bundle.json")


def _load(manifest: Path) -> list[dict]:
    import yaml  # lazy: `verify` and the installer must work on a host without PyYAML

    arts = yaml.safe_load(manifest.read_text())["artifacts"]
    names = [a["file"] for a in arts]
    if len(set(names)) != len(names) or not all(_NAME.fullmatch(n) for n in names):
        raise ValueError("artifact files must be unique plain file names")
    return arts


def structural_problems(arts: list[dict]) -> list[str]:
    """Always enforced, dev builds too: malformed pins, licences that may not be redistributed."""
    files = {a["file"]: a for a in arts}
    out = []
    for a in arts:
        ref, kind = a.get("ref", a["file"]), a.get("kind")
        if kind not in KINDS:
            out.append(f"{ref}: unknown kind {kind!r}")
        if a.get("digest") and not DIGEST.fullmatch(str(a["digest"])):
            out.append(f"{ref}: digest is not sha256:<64 hex>")
        if a.get("revision") and not REVISION.fullmatch(str(a["revision"])):
            out.append(f"{ref}: revision is not a 40-hex commit")
        if kind == "model":
            if a.get("licence") not in LICENCE_ALLOW:
                out.append(
                    f"{ref}: licence {a.get('licence')!r} is not in the redistribution allowlist"
                )
            lf = files.get(a.get("licence_file") or "")
            if lf is None or lf.get("kind") != "licence":
                out.append(f"{ref}: licence_file must name a `kind: licence` artifact")
    return out


def release_problems(arts: list[dict]) -> list[str]:
    """A release must also have every image and model pinned and every model licence reviewed."""
    out = []
    for a in arts:
        ref = a.get("ref", a["file"])
        if a.get("kind") == "image" and not a.get("digest"):
            out.append(f"{ref}: no pinned digest")
        if a.get("kind") == "model":
            if not a.get("revision"):
                out.append(f"{ref}: no pinned revision")
            if not REVIEW.fullmatch(str(a.get("review") or "")):
                out.append(f"{ref}: licence/AUP review not recorded (`review: <name> on <date>`)")
    return out


def build(manifest: Path, src: Path, out: Path, allow_unpinned: bool = False) -> dict:
    arts = _load(manifest)
    problems = structural_problems(arts)
    if not allow_unpinned:
        problems += release_problems(arts)
    for a in arts:
        if not (src / a["file"]).is_file():
            problems.append(f"{a['file']}: missing in {src}")
    if problems:
        raise ValueError("; ".join(problems))
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for a in arts:
        shutil.copy2(src / a["file"], out / a["file"])
        entries.append(
            {**a, "sha256": sha256(out / a["file"]), "bytes": (out / a["file"]).stat().st_size}
        )
    (out / "bundle.json").write_text(json.dumps({"artifacts": entries}, indent=2, sort_keys=True))
    (out / "SHA256SUMS").write_text("".join(f"{e['sha256']}  {e['file']}\n" for e in entries))
    return {"artifacts": entries}


def verify(bundle: Path, root: str | None = None, allow_unanchored: bool = False) -> list[str]:
    """Problems found; empty means the bundle is intact and complete.

    `root` is the out-of-band sha256 of bundle.json. Without it (and without allow_unanchored) the bundle cannot be
     trusted: it would only prove that it agrees with itself.
    """
    if root is None and not allow_unanchored:
        return ["no --root given: bundle.json is not anchored to anything outside the bundle"]
    if root is not None and sha256(bundle / "bundle.json") != root.strip().lower():
        return ["bundle.json does not match the expected root hash"]
    try:
        meta = json.loads((bundle / "bundle.json").read_text())["artifacts"]
        entries = {e["file"]: e["sha256"] for e in meta}
        sums = {}
        for ln in (bundle / "SHA256SUMS").read_text().splitlines():
            digest, name = ln.split("  ", 1)
            sums[name] = digest
    except (OSError, ValueError, KeyError, TypeError):
        return ["bundle.json or SHA256SUMS is missing or malformed"]
    problems = []
    for name, want in entries.items():
        p = bundle / name
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            problems.append(f"{name!r}: not a plain file name")
        elif p.is_symlink() or not p.is_file():
            problems.append(f"{name}: missing or not a regular file")
        elif sha256(p) != want:
            problems.append(f"{name}: hash mismatch")
    if sums != entries:
        problems.append("SHA256SUMS does not match bundle.json")
    known = set(entries) | {"bundle.json", "SHA256SUMS"}
    problems += [f"{p.name}: not in manifest" for p in bundle.iterdir() if p.name not in known]
    return problems


def _sh(cmd: Sequence[str]) -> str:
    return subprocess.run(list(cmd), check=True, capture_output=True, text=True).stdout


def repo_of(ref: str) -> str:
    """`ghcr.io/x/y:tag` -> `ghcr.io/x/y`; a registry port (`host:5000/y`) is not a tag."""
    head, sep, tail = ref.rpartition(":")
    return head if sep and "/" not in tail else ref


def set_pin(text: str, ref: str, digest: str) -> str:
    """Replace `digest: null` on the manifest line for `ref`, keeping comments and layout."""
    if not DIGEST.fullmatch(digest):
        raise ValueError(f"{ref}: {digest!r} is not sha256:<64 hex>")
    lines, hit = text.splitlines(keepends=True), 0
    for i, ln in enumerate(lines):
        if f'ref: "{ref}"' in ln and "digest: null" in ln:
            lines[i], hit = ln.replace("digest: null", f'digest: "{digest}"'), hit + 1
    if hit != 1:
        raise ValueError(f"{ref}: expected exactly one unpinned manifest line, found {hit}")
    return "".join(lines)


def _repo_digest(run: Run, ref: str) -> str:
    want = repo_of(ref)
    ids = json.loads(run(["docker", "inspect", "--format", "{{json .RepoDigests}}", ref]))
    found = sorted(
        {d.split("@", 1)[1] for d in ids if d.rsplit("@", 1)[0].endswith(want.split("/", 1)[-1])}
    )
    if len(found) != 1:
        raise ValueError(f"{ref}: cannot pick one repo digest from {ids}")
    return found[0]


def pin(manifest: Path, run: Run = _sh) -> list[str]:
    """Pin every unpinned image in place. Returns the refs it pinned."""
    text, done = manifest.read_text(), []
    for a in _load(manifest):
        if a["kind"] != "image" or a.get("digest"):
            continue
        if a.get("local"):  # built here, never in a registry: the image ID is the pin
            digest = run(["docker", "inspect", "--format", "{{.Id}}", a["ref"]]).strip()
        else:
            run(["docker", "pull", "-q", a["ref"]])
            digest = _repo_digest(run, a["ref"])
        text = set_pin(text, a["ref"], digest)
        manifest.write_text(text)  # keep earlier pins if a later pull fails
        done.append(a["ref"])
    return done


def snapshot_model(repo: str, revision: str, dest: Path) -> None:
    from huggingface_hub import snapshot_download

    snapshot_download(repo_id=repo, revision=revision, local_dir=str(dest))


def data_requirements(root: Path = Path(".")) -> list[str]:
    return tomllib.loads((root / "pyproject.toml").read_text())["project"]["optional-dependencies"][
        "data"
    ]


def save(
    manifest: Path,
    src: Path,
    run: Run = _sh,
    fetch_model: Callable[[str, str, Path], None] = snapshot_model,
    repo_root: Path = Path("."),
) -> None:
    src.mkdir(parents=True, exist_ok=True)
    arts = _load(manifest)
    problems = structural_problems(arts) + release_problems(arts)
    if problems:
        raise ValueError(
            "; ".join(problems) + " (run `pin`, fill in the pins and the review, then save)"
        )
    for a in arts:
        out = src / a["file"]
        if a["kind"] == "image" and a.get("local"):
            have = run(["docker", "inspect", "--format", "{{.Id}}", a["ref"]]).strip()
            if have != a["digest"]:
                raise ValueError(f"{a['ref']}: local image is {have}, manifest pins {a['digest']}")
            run(["docker", "save", "-o", str(out), a["ref"]])
        elif a["kind"] == "image":
            pinned = f"{repo_of(a['ref'])}@{a['digest']}"
            run(["docker", "pull", "-q", pinned])  # the registry must serve exactly this manifest
            run(["docker", "tag", pinned, a["ref"]])
            run(["docker", "save", "-o", str(out), a["ref"]])
        elif a["kind"] == "model":
            with tempfile.TemporaryDirectory() as tmp:
                snap = Path(tmp) / "m"
                fetch_model(a["ref"], a["revision"], snap)
                lic = sorted(p for p in snap.glob("LICENSE*") if p.is_file())
                if not lic and a.get("licence_text"):
                    # some repos declare the licence only in the model card
                    lic = [repo_root / a["licence_text"]]
                    shutil.copy2(lic[0], snap / "LICENSE")
                if not lic:
                    raise ValueError(
                        f"{a['ref']}: snapshot has no LICENSE file; read the model card first"
                    )
                shutil.copy2(lic[0], src / a["licence_file"])
                with tarfile.open(out, "w") as t:  # weights do not compress
                    t.add(snap, arcname=Path(a["file"]).stem)
        elif a["kind"] == "wheels":
            with tempfile.TemporaryDirectory() as tmp:
                run(
                    [
                        sys.executable,
                        "-m",
                        "pip",
                        "download",
                        "-q",
                        "-d",
                        tmp,
                        "pip",
                        *data_requirements(repo_root),
                    ]
                )
                with tarfile.open(out, "w") as t:
                    t.add(tmp, arcname="wheels")
        elif a["kind"] == "source":
            run(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "archive",
                    "--format=tar.gz",
                    "--prefix=waferloop/",
                    "-o",
                    str(out.resolve()),
                    "HEAD",
                ]
            )
        # kind licence is written by its model above; kind doc must already be in src


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pin", "save", "build"):
        s = sub.add_parser(name)
        s.add_argument("--manifest", type=Path, default=Path("infra/airgap/manifest.yaml"))
        if name != "pin":
            s.add_argument("--src", type=Path, required=True)
        if name == "build":
            s.add_argument("--out", type=Path, required=True)
            s.add_argument("--allow-unpinned", action="store_true")
    k = sub.add_parser("check")
    k.add_argument("--manifest", type=Path, default=Path("infra/airgap/manifest.yaml"))
    k.add_argument("--release", action="store_true")    
    v = sub.add_parser("verify")
    v.add_argument("bundle", type=Path)
    v.add_argument("--root", help="expected sha256 of bundle.json, carried out of band")
    v.add_argument("--allow-unanchored", action="store_true", help="dev only: self-check")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "pin":
            print("\n".join(f"pinned {r}" for r in pin(a.manifest)) or "nothing to pin")
        elif a.cmd == "check":
            arts = _load(a.manifest)
            problems = structural_problems(arts) + (release_problems(arts) if a.release else [])
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
            print("airgap manifest: ok" + (" (release)" if a.release else ""))
        elif a.cmd == "save":
            save(a.manifest, a.src)
        elif a.cmd == "build":
            build(a.manifest, a.src, a.out, a.allow_unpinned)
            print(f"root sha256 (record this out of band): {root_hash(a.out)}")
        else:
            problems = verify(a.bundle, a.root, a.allow_unanchored)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
    except (ValueError, subprocess.CalledProcessError) as e:
        print(f"airgap: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
