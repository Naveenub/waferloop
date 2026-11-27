"""Sandboxed command execution for OpenBackend.

Every EDA command runs inside the pinned tool image with the same sandbox policy as
tools/baseline/run_baseline.sh: no network, read-only root, no capabilities, hard resource limits.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

DEFAULT_IMAGE = "waferloop/tools-sky130:p0"


@dataclass(frozen=True)
class RunOutcome:
    exit_code: int
    timed_out: bool = False


class Runner(Protocol):
    def run(self, argv: Sequence[str], workdir: Path, timeout_s: int, log_name: str) -> RunOutcome:
        """Run argv with `workdir` mounted at /work; stdout+stderr go to workdir/log_name."""
        ...


class DockerRunner:
    def __init__(
        self,
        image: str | None = None,
        cpus: int = 4,
        memory: str = "12g",
        docker: str = "docker",
    ) -> None:
        self.image = image or os.environ.get("WAFERLOOP_TOOLS_IMAGE", DEFAULT_IMAGE)
        self.cpus = cpus
        self.memory = memory
        self.docker = docker

    def command(self, argv: Sequence[str], workdir: Path, timeout_s: int, name: str) -> list[str]:
        return [
            self.docker, "run", "--rm", "--name", name,
            "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
            "--read-only", "--network=none", "--cap-drop=ALL",
            "--security-opt", "no-new-privileges",
            f"--cpus={self.cpus}", f"--memory={self.memory}", "--pids-limit=2048",
            "--tmpfs", "/tmp:rw,exec,size=2g",
            "-v", f"{workdir.resolve()}:/work:rw", "-w", "/work",
            self.image, "timeout", str(timeout_s), *argv,
        ]  # fmt: skip

    def run(self, argv: Sequence[str], workdir: Path, timeout_s: int, log_name: str) -> RunOutcome:
        name = f"wl-{uuid.uuid4().hex[:12]}"
        cmd = self.command(argv, workdir, timeout_s, name)
        with (workdir / log_name).open("wb") as log:
            try:
                # In-container `timeout` is the primary limit; the outer one is a backstop.
                proc = subprocess.run(
                    cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout_s + 60, check=False
                )
            except subprocess.TimeoutExpired:
                subprocess.run([self.docker, "kill", name], capture_output=True, check=False)
                return RunOutcome(exit_code=124, timed_out=True)
        # coreutils `timeout` exits 124 when it kills the command.
        return RunOutcome(exit_code=proc.returncode, timed_out=proc.returncode == 124)
