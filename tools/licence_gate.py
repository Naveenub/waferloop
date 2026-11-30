"""Licence gate for the LGPL-2.1 dependency `secsgem`. `make licence-check`.

Fails if secsgem is vendored, imported outside the one allowed module, made a core dependency,
installed by an image/infra file, or missing its notices. `--require-signoff` additionally fails
until docs/legal/secsgem-lgpl.md carries a line `Counsel sign-off: APPROVED by <name> on <date>`.
"""

import re
import sys
import tomllib
from pathlib import Path

ALLOWED_IMPORT = "services/fab-ingest/fab_ingest/hsms.py"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}
AUTHOR = "Benjamin " + "Parzella"  # split so this file does not match itself
IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+secsgem\b", re.M)
SIGNED_RE = re.compile(r"^Counsel sign-off: APPROVED by .+ on \d{4}-\d{2}-\d{2}\s*$", re.M)


def _files(root: Path, pattern: str):
    for p in root.rglob(pattern):
        if not SKIP_DIRS.intersection(p.relative_to(root).parts):
            yield p


def check(root: Path, require_signoff: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    rel = lambda p: p.relative_to(root).as_posix()  # noqa: E731

    for d in _files(root, "secsgem"):
        if d.is_dir():
            errors.append(f"vendored copy of secsgem: {rel(d)}")
    for p in _files(root, "*.py"):
        text = p.read_text(errors="ignore")
        if AUTHOR in text:
            errors.append(f"secsgem source copied into the repo: {rel(p)}")
        if IMPORT_RE.search(text) and rel(p) != ALLOWED_IMPORT:
            errors.append(f"secsgem imported outside {ALLOWED_IMPORT}: {rel(p)}")

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        proj = tomllib.loads(pyproject.read_text())["project"]
        if any("secsgem" in d.lower() for d in proj.get("dependencies", [])):
            errors.append("secsgem must not be a core dependency (keep it in extra `secs`)")

    for sub in ("images", "infra"):
        for p in _files(root / sub, "*") if (root / sub).exists() else ():
            if p.is_file():
                text = p.read_text(errors="ignore")
                if "secsgem" in text.lower() or re.search(r"\.\[[^\]]*\b(secs|all)\b", text):
                    errors.append(f"{rel(p)} installs or references secsgem (would bundle it)")

    notices = root / "THIRD_PARTY_NOTICES.md"
    if not notices.exists() or not all(s in notices.read_text() for s in ("secsgem", "LGPL-2.1")):
        errors.append("THIRD_PARTY_NOTICES.md must name secsgem and LGPL-2.1")

    legal = root / "docs/legal/secsgem-lgpl.md"
    if not legal.exists():
        errors.append("docs/legal/secsgem-lgpl.md is missing")
    elif not SIGNED_RE.search(legal.read_text()):
        msg = "counsel sign-off on secsgem is still PENDING (docs/legal/secsgem-lgpl.md)"
        (errors if require_signoff else warnings).append(msg)
    return errors, warnings


def main(argv: list[str]) -> int:
    errors, warnings = check(Path(__file__).resolve().parent.parent, "--require-signoff" in argv)
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"FAIL  {e}")
    if not errors:
        print("licence-check: ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
