"""Compile an SRAM macro: render the OpenRAM config, then run OpenRAM on the tool image.

`python -m analog_flow.sram --name sram_16x16 --word-size 16 --num-words 16 [--signoff]`

`--signoff` also runs OpenRAM's own Magic DRC and Netgen LVS scripts on the macro (not the stock
sky130A deck, which reports the SRAM cells' known exceptions as ~190k violations).

OpenRAM comes from the pinned git checkout in the tool image (`pip install openram` is broken).
It always runs through the sandboxed DockerRunner, never on the host.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from adapters.contract import StageResult
from adapters.open.analog import AnalogBackend
from adapters.open.runner import Runner
from analog_flow.openram_cfg import OpenRamCfg, render_config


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--word-size", type=int, required=True)
    ap.add_argument("--num-words", type=int, required=True)
    ap.add_argument("--write-size", type=int, default=8)
    ap.add_argument("--timeout-s", type=int, default=3600)
    ap.add_argument("--work-root", default="work/sram")
    ap.add_argument("--signoff", action="store_true")
    a = ap.parse_args(argv)
    from adapters.open.runner import DockerRunner

    cfg = OpenRamCfg(
        name=a.name, word_size=a.word_size, num_words=a.num_words, write_size=a.write_size
    )
    res = compile_sram(cfg, DockerRunner(cpus=2, memory="8g"), a.work_root, a.timeout_s, a.signoff)
    print(json.dumps(res.model_dump(), indent=2, default=str))
    return 0 if res.status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
