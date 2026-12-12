"""Compile an SRAM macro: render the OpenRAM config, then run OpenRAM on the tool image.

`python -m analog_flow.sram --name sram_16x16 --word-size 16 --num-words 16 [--signoff]`

`--signoff` also runs OpenRAM's own Magic DRC and Netgen LVS scripts on the macro (not the stock sky130A deck, which reports 
the SRAM cells' known exceptions as ~190k violations) and writes one verdict (`sram_signoff.json`). `exit_criterion_met` 
needs all of: sandboxed `DockerRunner`; macro compiled; DRC 0 with the evidence that the macro was loaded and extracted; LVS 
unique match; an LVS negative control (one device removed from the reference) rejected by a completed comparison; Magic,
Netgen, PDK revision and OpenRAM / SRAM-cell revisions equal to `images/tools.lock.env`. The DRC 0 is OpenRAM's deck with 
the listed bitcells as blackbox cells; the verdict names them. Exit 0 met, 1 ran but not met, 2 preflight failed (nothing 
recorded).

OpenRAM comes from the pinned git checkout in the tool image (`pip install openram` is broken). It always runs through the 
sandboxed DockerRunner, never on the host.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import uuid
from pathlib import Path

from adapters.contract import StageResult
from adapters.open.analog import AnalogBackend, sram_blackbox_cells
from adapters.open.backend import _local_path, _read
from adapters.open.runner import DockerRunner, Runner
from analog_flow.openram_cfg import OpenRamCfg, render_config
from analog_flow.signoff import (
    _NETGEN,
    _VERSION,
    Stage,
    Verdict,
    _pdk_revs,
    _probe,
    _sha,
    read_lock,
)

SRAM_REV_FILE = (
    "/opt/pdk/wl-sram-rev.txt"  # written by the image build: OpenRAM HEAD, SRAM cells HEAD
)
_REV40 = re.compile(r"\b([0-9a-f]{40})\b")


def compile_sram(
    cfg: OpenRamCfg,
    runner: Runner,
    work_root: str | Path,
    timeout_s: int = 3600,
    signoff: bool = False,
) -> StageResult:
    """Render `cfg` to a config file and run OpenRAM on it; returns the backend's StageResult.

    `signoff=True` also runs OpenRAM's DRC/LVS scripts; the result is ok only if both are clean.
    """
    if signoff:
        cfg = cfg.model_copy(update={"check_lvsdrc": True})
    root = Path(work_root)
    root.mkdir(parents=True, exist_ok=True)
    conf = root / f"{cfg.name}-{uuid.uuid4().hex[:8]}.config.py"
    conf.write_text(render_config(cfg))
    return AnalogBackend(runner, root).openram(
        str(conf), {"timeout_s": timeout_s, "signoff": signoff}
    )


def run_sram_signoff(
    cfg: OpenRamCfg,
    runner: Runner,
    work_root: str | Path,
    timeout_s: int = 3600,
    pins: dict[str, str] | None = None,
) -> Verdict:
    """Compile `cfg` and judge it: one verdict, every reason listed, fail closed."""
    pins = read_lock() if pins is None else pins
    root = Path(work_root).resolve()
    v = Verdict(block=cfg.name)
    why = v.reasons
    v.environment = {
        "runner": type(runner).__name__,
        "image": getattr(runner, "image", None),
        "magic_pin": pins.get("MAGIC_VERSION"),
        "netgen_pin": pins.get("NETGEN_VERSION"),
        "pdk_pin": pins.get("SKY130_PDK_HASH"),
        "openram_pin": pins.get("OPENRAM_SHA"),
        "sram_lib_pin": pins.get("SRAM_LIB_SHA"),
        "drc_deck": "openram run_drc.sh (Magic, PDK magicrc); bitcells are blackbox cells",
    }
    if not isinstance(runner, DockerRunner):
        why.append("runner is not the sandboxed DockerRunner")

    def skip(*names: str, because: str) -> None:
        for n in names:
            v.stages[n] = Stage(status="skipped", detail={"because": because})

    res = compile_sram(cfg, runner, root, timeout_s, signoff=True)
    v.stages["compile"] = Stage(
        status="ok" if "gds" in res.artifacts else "error",
        detail={"artifacts": sorted(res.artifacts), "violations": res.violations[:20]},
    )
    if "gds" not in res.artifacts:
        why.append(f"compile: {res.status}")
        skip("drc", "lvs", "lvs_negative_control", because="no macro")
        return v
    gds = _local_path(res.artifacts["gds"])
    out_dir = gds.parent
    v.hashes["gds_sha256"] = _sha(gds)
    v.environment["blackbox_cells"] = sram_blackbox_cells(out_dir)

    # DRC and LVS come from OpenRAM's own scripts; an `error` means no trustworthy number exists
    drc_n, lvs_ok = res.metrics.get("sram_drc_count"), res.metrics.get("sram_lvs_match")
    evidence_err = res.status == "error"
    v.stages["drc"] = Stage(
        status="error" if evidence_err or drc_n is None else ("ok" if drc_n == 0 else "fail"),
        detail={"count": drc_n, "violations": res.violations[:20]},
    )
    v.stages["lvs"] = Stage(
        status="error" if evidence_err or lvs_ok is None else ("ok" if lvs_ok == 1.0 else "fail"),
        detail={"match": lvs_ok},
    )
    for n in ("drc", "lvs"):
        if v.stages[n].status != "ok":
            why.append(f"{n}: {v.stages[n].status}")

    # LVS negative control: the same script against a reference with a device removed must not match
    neg = AnalogBackend(runner, root / "jobs").sram_lvs_negative_control(res, timeout_s)
    v.stages["lvs_negative_control"] = Stage(
        status="ok" if neg.status == "ok" else "error",
        detail={"lvs_status": neg.status, "violations": neg.violations[:5]},
    )
    if neg.status != "ok":
        why.append(
            f"lvs negative control: {neg.status}, expected the wrong reference to be rejected"
        )

    # tool, PDK and source revisions against the image pins
    magic = _probe(runner, root / "probe", ["ll", "magic", "--version"], "magic.ver", _VERSION)
    ng_log = _read(_local_path(res.artifacts.get("sram_lvs", "")))
    m = _NETGEN.search(ng_log)
    ng = m[1] if m else None
    pdk = _pdk_revs(runner, root / "probe_pdk")
    srev = _sram_revs(runner, root / "probe_sram")
    v.environment |= {"magic": magic, "netgen": ng, "pdk_revs": pdk, "sram_revs": srev}
    if not pins.get("MAGIC_VERSION") or magic != pins["MAGIC_VERSION"]:
        why.append(f"magic {magic!r} != pinned {pins.get('MAGIC_VERSION')!r}")
    if not pins.get("NETGEN_VERSION") or ng != pins["NETGEN_VERSION"]:
        why.append(f"netgen {ng!r} != pinned {pins.get('NETGEN_VERSION')!r}")
    if not pins.get("SKY130_PDK_HASH") or pins["SKY130_PDK_HASH"] not in pdk:
        why.append(
            f"sky130A PDK revision {pdk!r} does not include pinned {pins.get('SKY130_PDK_HASH')!r}"
        )
    for key in ("OPENRAM_SHA", "SRAM_LIB_SHA"):
        if not pins.get(key) or pins[key] not in srev:
            why.append(f"{key} {pins.get(key)!r} not in the image's record {srev!r}")
    v.exit_criterion_met = not why
    return v


def _sram_revs(runner: Runner, d: Path) -> list[str]:
    d.mkdir(parents=True, exist_ok=True)
    out = runner.run(["ll", "cat", SRAM_REV_FILE], d, 60, "sram.rev")
    if out.timed_out or out.exit_code != 0:
        return []
    return _REV40.findall((d / "sram.rev").read_text(errors="replace"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--word-size", type=int, required=True)
    ap.add_argument("--num-words", type=int, required=True)
    ap.add_argument("--write-size", type=int, default=8)
    ap.add_argument("--timeout-s", type=int, default=3600)
    ap.add_argument("--work-root", default="work/sram")
    ap.add_argument("--signoff", action="store_true")
    ap.add_argument("--out", default="sram_signoff.json")
    a = ap.parse_args(argv)

    cfg = OpenRamCfg(
        name=a.name, word_size=a.word_size, num_words=a.num_words, write_size=a.write_size
    )
    if a.signoff:
        runner = DockerRunner(cpus=2, memory="8g")
        if subprocess.run(
            ["docker", "image", "inspect", runner.image], capture_output=True
        ).returncode:
            print(f"image {runner.image} not built: run `make image`", file=sys.stderr)
            return 2
        v = run_sram_signoff(cfg, runner, a.work_root, a.timeout_s)
        Path(a.out).write_text(json.dumps(v.model_dump(), indent=2))
        print(json.dumps({"met": v.exit_criterion_met, "reasons": v.reasons}, indent=2))
        return 0 if v.exit_criterion_met else 1
    res = compile_sram(cfg, DockerRunner(cpus=2, memory="8g"), a.work_root, a.timeout_s)
    print(json.dumps(res.model_dump(), indent=2, default=str))
    return 0 if res.status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
