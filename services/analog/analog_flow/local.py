"""Run ngspice on the host. CI smoke on the repo's own surrogate netlists only.

Anything not owned by the repo (agent or customer netlists, real PDK specs) must go through the
sandboxed DockerRunner; `run_gate` refuses LocalNgspiceRunner for a non-surrogate spec.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

from adapters.open.runner import RunOutcome


class LocalNgspiceRunner:
    def run(self, argv: Sequence[str], workdir: Path, timeout_s: int, log_name: str) -> RunOutcome:
        if not argv or argv[0] != "ngspice":
            raise ValueError("LocalNgspiceRunner only runs ngspice")
        mapped = [a.replace("/work/", f"{workdir.resolve()}/") for a in argv]
        with (workdir / log_name).open("wb") as log:
            try:
                p = subprocess.run(
                    mapped, cwd=workdir, stdout=log, stderr=subprocess.STDOUT, timeout=timeout_s
                )
            except subprocess.TimeoutExpired:
                return RunOutcome(exit_code=124, timed_out=True)
            except FileNotFoundError:
                return RunOutcome(exit_code=127)
        return RunOutcome(exit_code=p.returncode)
