"""Does ibex elaborate UNEDITED with the yosys-slang plugin LibreLane's closure ships (nix-eda rev 446240c)?

Fetches ibex at the suite's pinned rev on the host, then runs, inside the built tool image (sandboxed like run_block.sh:
no network, read-only, caps dropped), the same pass the P1 checklist describes:

    plugin -i slang; read_slang ...; hierarchy -check; proc; flatten; check -assert

with the suite's file list, include dirs, defines and shim, and WITHOUT the `source_edits` entry. Exit 0 = it elaborates
unedited, so the `source_edits` entry in eval/suites/p1_rtl_to_gds.yaml can be dropped (and its twin in
tools/flows/ibex/); exit 1 = it does not, keep the edit; exit 2 = it elaborated but the output never names plugin rev
446240c, so the pass proves nothing (a different rev does not carry over, see docs/phase-1-checklist.md) and the edit
stays. The tool versions, the plugin's store path and `slang_version` are printed and searched for the rev.

    make ibex-slang-check
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

from eval.sources import REPO_ROOT, fetch, resolve

SUITE = REPO_ROOT / "eval/suites/p1_rtl_to_gds.yaml"
CACHE = REPO_ROOT / "tools/flows/work/slang-check"
PLUGIN_REV = "446240c"


def yosys_script(top: str, defines: list[str], incs: list[str], files: list[str]) -> str:
    flags = [f"-D{d}" for d in defines] + [f"-I{i}" for i in incs]
    return "; ".join(
        [
            "plugin -i slang",
            f"read_slang --top {top} {' '.join(flags)} {' '.join(files)}",
            f"hierarchy -check -top {top}",
            "proc",
            "flatten",
            "check -assert",
        ]
    )


def verdict(rc: int, output: str) -> tuple[int, str]:
    """(exit code, message). A pass only counts when the output names the pinned plugin rev."""
    if rc:
        return 1, f"FAIL: ibex does not elaborate unedited (exit {rc}); keep `source_edits`."
    if PLUGIN_REV not in output:
        return 2, (
            f"UNCONFIRMED: ibex elaborates unedited, but nothing above names yosys-slang rev {PLUGIN_REV}; "
            "a different rev proves nothing. Keep `source_edits`."
        )
    return 0, (
        f"PASS: ibex elaborates unedited on yosys-slang {PLUGIN_REV}. Drop the `source_edits` entry from "
        "eval/suites/p1_rtl_to_gds.yaml and the matching note in tools/flows/ibex/config.yaml."
    )


def container_paths(files: list[Path], incs: list[Path], src: Path) -> tuple[list[str], list[str]]:
    """Map host paths to the two read-only mounts: fetched tree -> /src, this repo -> /repo."""

    def one(p: Path) -> str:
        for host, cont in ((src.resolve(), "/src"), (REPO_ROOT.resolve(), "/repo")):
            if p.is_relative_to(host):
                return f"{cont}/{p.relative_to(host)}"
        raise ValueError(f"{p} is outside the fetched tree and the repo")

    return [one(f) for f in files], [one(d) for d in incs]


def main() -> int:
    lock = dict(
        ln.split("=", 1)
        for ln in (REPO_ROOT / "images/tools.lock.env").read_text().splitlines()
        if "=" in ln and not ln.startswith("#")
    )
    block = next(b for b in yaml.safe_load(SUITE.read_text())["blocks"] if b["name"] == "ibex")
    CACHE.mkdir(parents=True, exist_ok=True)
    src = fetch(block, CACHE)  # pinned rev, verified; never edited here
    files, incs = resolve(block, src)
    cfiles, cincs = container_paths(files, incs, src)
    script = yosys_script(block["top"], block.get("defines", []), cincs, cfiles)
    sh = (
        "yosys -V; ls -d /nix/store/*yosys-slang* 2>/dev/null || echo 'no yosys-slang store path found'; "
        "yosys -p 'plugin -i slang; slang_version' 2>&1 || true; "
        f'yosys -p "{script}"'
    )
    cmd = [
        "docker", "run", "--rm", "--user", "10001:10001", "-e", "HOME=/tmp", "--read-only", "--network=none",
        "--cap-drop=ALL", "--security-opt", "no-new-privileges", "--ipc=none", "--pull=never",
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=2g",
        "-v", f"{src}:/src:ro", "-v", f"{REPO_ROOT}:/repo:ro",
        lock["IMAGE_TAG"], "ll", "bash", "-c", sh,
    ]  # fmt: skip
    r = subprocess.run(
        cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    print(r.stdout, end="")
    code, msg = verdict(r.returncode, r.stdout)
    print(f"\n{msg}", file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
