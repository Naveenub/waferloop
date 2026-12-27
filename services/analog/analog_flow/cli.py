"""`python -m analog_flow.cli --spec tools/analog/ldo_surrogate.yaml [--runner local|docker]`."""

from __future__ import annotations

import argparse
import json
import shutil
import sys

from analog_flow.gate import run_gate
from analog_flow.local import LocalNgspiceRunner
from analog_flow.spec import AnalogSpec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--runner", choices=["local", "docker"], default="local")
    ap.add_argument("--work-root", default="work/analog")
    a = ap.parse_args(argv)
    spec = AnalogSpec.from_yaml(a.spec)
    if a.runner == "local":
        if shutil.which("ngspice") is None:
            print(
                "ngspice not found on PATH; install it (apt-get install ngspice)", file=sys.stderr
            )
            return 2        
        runner = LocalNgspiceRunner()
    else:
        from adapters.open.runner import DockerRunner

        runner = DockerRunner(cpus=2, memory="4g")
    res = run_gate(spec, runner, a.work_root)
    print(json.dumps(res.model_dump(), indent=2))
    return 0 if res.passed else 1


if __name__ == "__main__":
    sys.exit(main())
