"""Fetch pinned benchmark sources on the host (network only for this step, never in the sandbox).

A block is `source: git:<owner>/<repo>` + a full 40-hex `rev`. The fetched HEAD must equal `rev`;
file and include paths must stay inside the fetched tree. Same rules as tools/flows/run_block.sh.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = re.compile(r"^git:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")
_REV = re.compile(r"^[0-9a-f]{40}$")


class SourceError(RuntimeError):
    pass


def _git(*args: str, cwd: Path) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if r.returncode:
        raise SourceError(f"git {args[0]} failed: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def fetch(block: dict, cache: Path) -> Path:
    m, rev = _SRC.match(block.get("source", "")), block.get("rev", "")
    if not m or not _REV.match(rev):
        raise SourceError(
            f"block {block.get('name')}: needs source 'git:<owner>/<repo>' and a full rev"
        )
    dest = cache / f"{m['repo'].replace('/', '__')}-{rev[:12]}"
    if (dest / ".waferloop-fetched").is_file():
        return dest
    if dest.exists():
        raise SourceError(f"{dest} exists but is incomplete; delete it")
    dest.mkdir(parents=True)
    _git("init", "-q", cwd=dest)
    _git("fetch", "-q", "--depth", "1", f"https://github.com/{m['repo']}", rev, cwd=dest)
    _git("checkout", "-q", "FETCH_HEAD", cwd=dest)
    if _git("rev-parse", "HEAD", cwd=dest) != rev:
        raise SourceError("fetched rev != pinned rev")
    subprocess.run(["rm", "-rf", str(dest / ".git")], check=True)
    (dest / ".waferloop-fetched").write_text(rev + "\n")
    return dest


def apply_edits(block: dict, texts: dict[str, str]) -> int:
    """Apply the block's pinned `source_edits` to `texts` (keyed by repo-relative path).

    Each edit must match exactly once; anything else means the pin drifted and the run is invalid.
    Returns the number of edits applied.
    """
    for e in block.get("source_edits", []):
        t = texts.get(e["file"])
        if t is None or t.count(e["old"]) != 1:
            raise SourceError(f"source edit for {e.get('file')} does not match exactly once")
        texts[e["file"]] = t.replace(e["old"], e["new"])
    return len(block.get("source_edits", []))


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if not p.is_relative_to(root.resolve()):
        raise SourceError(f"path escapes its root: {rel}")
    return p


def resolve(block: dict, root: Path) -> tuple[list[Path], list[Path]]:
    """(rtl files in order, include dirs) as absolute host paths."""
    files = [_inside(root, f) for f in block["files"]]
    files += [_inside(REPO_ROOT, f) for f in block.get("extra_files", [])]
    incs = [_inside(root, d) for d in block.get("include_dirs", [])]
    for f in files:
        if not f.is_file():
            raise SourceError(f"missing file at pinned rev: {f.name}")
    for d in incs:
        if not d.is_dir():
            raise SourceError(f"missing include dir at pinned rev: {d.name}")
    return files, incs
