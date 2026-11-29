"""Sandboxed command execution for OpenBackend.

Every EDA command runs inside the pinned tool image under the policy in docs/sandbox-policy.md. The policy lives in this 
file (`SANDBOX_FLAGS`, `validate_docker_argv`); the shell entry points (tools/baseline/run_baseline.sh, 
tools/flows/run_block.sh) must carry the same flags, and test_sandbox_policy.py fails if any of them drifts.
"""

from __future__ import annotations

import os
import stat
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

DEFAULT_IMAGE = "waferloop/tools-multipdk:p1"  # = IMAGE_TAG in images/tools.lock.env

# Flags every sandboxed `docker run` must carry. Order is irrelevant; presence is enforced.
SANDBOX_FLAGS: tuple[str, ...] = (
    "--read-only",
    "--network=none",
    "--cap-drop=ALL",
    "--ipc=none",
    "--pull=never",  # only the pinned, already-built image; never fetch at run time
    "--ulimit=core=0",
    "--ulimit=nofile=4096:4096",
    "--pids-limit=2048",
)
# `--security-opt` values that must be present, and values that must never appear.
REQUIRED_SECURITY_OPTS = frozenset({"no-new-privileges"})
FORBIDDEN_SECURITY_OPTS = ("seccomp=unconfined", "apparmor=unconfined", "label=disable")
# Flags that would break out of the sandbox. Rejected outright.
FORBIDDEN_FLAGS = (
    "--privileged", "--cap-add", "--network=host", "--net=host", "--pid=host", "--ipc=host",
    "--userns=host", "--device", "--volumes-from", "--add-host", "--pull=always",
)  # fmt: skip
# The only host path ever mounted is the per-run work dir, at /work. No docker socket, no $HOME.
ALLOWED_MOUNT_TARGETS = frozenset({"/work"})
# Opt-in stronger isolation (e.g. "runsc" for gVisor). Unset means the host's default runtime.
RUNTIME_ENV = "WAFERLOOP_SANDBOX_RUNTIME"
ALLOWED_RUNTIMES = frozenset({"runsc", "kata", "kata-runtime", "runc"})
# Multi-tenant deployments must not share a host kernel with tool code: the runtime has to be a user-space kernel (gVisor) 
# or a VM (Kata, optionally on Firecracker). Plain runc, or an unset runtime (= the daemon default, usually runc), is 
# refused. See docs/runtime-escape-review.md.
TENANCY_ENV = "WAFERLOOP_TENANCY"
STRONG_RUNTIMES = frozenset({"runsc", "kata", "kata-runtime"})


class SandboxPolicyError(ValueError):
    """A docker command that would run outside the sandbox policy. Never executed."""


def check_runtime(runtime: str | None, tenancy: str | None) -> None:
    """Raise SandboxPolicyError unless `runtime` is allowed for the deployment's `tenancy`.

    `tenancy` is the value of WAFERLOOP_TENANCY: "single" (default, dev) or "multi". Anything else
    is rejected so a typo cannot silently fall back to the weaker single-tenant rule.
    """
    tenancy = tenancy or "single"
    if tenancy not in ("single", "multi"):
        raise SandboxPolicyError(f"{TENANCY_ENV}={tenancy!r} must be 'single' or 'multi'")
    if runtime and runtime not in ALLOWED_RUNTIMES:
        raise SandboxPolicyError(f"{RUNTIME_ENV}={runtime!r} is not an allowed runtime")
    if tenancy == "multi" and runtime not in STRONG_RUNTIMES:
        raise SandboxPolicyError(
            f"{TENANCY_ENV}=multi requires {RUNTIME_ENV} in {sorted(STRONG_RUNTIMES)}, "
            f"got {runtime!r}"
        )


def validate_docker_argv(cmd: Sequence[str]) -> None:
    """Raise SandboxPolicyError unless `cmd` (a full `docker run ...` argv) meets the policy."""
    args = list(cmd)
    runtimes = [a.split("=", 1)[1] for a in args if a.startswith("--runtime=")]
    runtimes += [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--runtime"]
    if len(runtimes) > 1:
        raise SandboxPolicyError("more than one --runtime given")
    check_runtime(runtimes[0] if runtimes else None, os.environ.get(TENANCY_ENV))    
    for flag in SANDBOX_FLAGS:
        if flag not in args:
            raise SandboxPolicyError(f"missing required flag {flag}")
    for bad in FORBIDDEN_FLAGS:
        if any(a == bad or a.startswith(bad + "=") for a in args):
            raise SandboxPolicyError(f"forbidden flag {bad}")
    sec = {args[i + 1] for i, a in enumerate(args[:-1]) if a == "--security-opt"}
    sec |= {a.split("=", 1)[1] for a in args if a.startswith("--security-opt=")}
    if not REQUIRED_SECURITY_OPTS <= sec:
        raise SandboxPolicyError("missing --security-opt no-new-privileges")
    for bad in FORBIDDEN_SECURITY_OPTS:
        if bad in sec:
            raise SandboxPolicyError(f"forbidden security option {bad}")
    for need in ("--cpus", "--memory"):
        if not any(a.startswith(need + "=") for a in args):
            raise SandboxPolicyError(f"missing resource limit {need}")
    user = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "--user"), None)
    if user is None or user.split(":")[0] in ("", "0", "root"):
        raise SandboxPolicyError("must run as an explicit non-root --user")
    for i, a in enumerate(args[:-1]):
        if a in ("-v", "--volume"):
            target = args[i + 1].split(":")[1] if ":" in args[i + 1] else ""
            if target not in ALLOWED_MOUNT_TARGETS:
                raise SandboxPolicyError(f"mount target {target!r} not allowed")
    if any(a.startswith("--mount") for a in args):
        raise SandboxPolicyError("use -v <workdir>:/work only; --mount is not allowed")


def scrub_workdir(workdir: Path) -> list[str]:
    """Remove what a sandboxed tool left behind that the host must never follow or open.

    The work dir is the one writable path shared with the host, so everything in it is attacker controlled. Adapters later 
    `read_text()`/`glob()` it on the host, which follows symlinks: a tool could leave `sta.log -> /etc/shadow` 
    (or `final -> /home/u/.ssh`) and have host files read back into results and LLM prompts. After every run, and before 
    anything is read, delete symlinks that resolve outside `workdir` (links that stay inside are kept: LibreLane makes 
    some) and any FIFO, socket or device node (a FIFO blocks a host read forever). Returns the removed paths, relative 
    to `workdir`, for the audit log.
    """
    root = Path(os.path.realpath(workdir))
    doomed: list[str] = []
    # Decide first, delete after: a link that points at another link is judged against the original tree, not against 
    # whatever is left once its target has been removed.
    for dirpath, dirnames, filenames in os.walk(workdir, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                target = Path(os.path.realpath(path))
                if target != root and root not in target.parents:
                    doomed.append(path)
            elif not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                doomed.append(path)
    for path in doomed:
        os.unlink(path)
    return [os.path.relpath(p, workdir) for p in doomed]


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
        uid: int | None = None,
        gid: int | None = None,
    ) -> None:
        self.image = image or os.environ.get("WAFERLOOP_TOOLS_IMAGE", DEFAULT_IMAGE)
        self.cpus = cpus
        self.memory = memory
        self.docker = docker
        self.uid = os.getuid() if uid is None else uid
        self.gid = os.getgid() if gid is None else gid

    def command(self, argv: Sequence[str], workdir: Path, timeout_s: int, name: str) -> list[str]:
        runtime = os.environ.get(RUNTIME_ENV)
        check_runtime(runtime, os.environ.get(TENANCY_ENV))
        cmd = [
            self.docker, "run", "--rm", "--name", name,
            "--user", f"{self.uid}:{self.gid}", "-e", "HOME=/tmp",
            *SANDBOX_FLAGS,
            "--security-opt", "no-new-privileges",
            f"--cpus={self.cpus}", f"--memory={self.memory}", f"--memory-swap={self.memory}",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=2g",
            *([f"--runtime={runtime}"] if runtime else []),
            "-v", f"{workdir.resolve()}:/work:rw", "-w", "/work",
            self.image, "timeout", str(timeout_s), *argv,
        ]  # fmt: skip
        validate_docker_argv(cmd)
        return cmd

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
                scrub_workdir(workdir)
                return RunOutcome(exit_code=124, timed_out=True)
        scrub_workdir(workdir)
        # coreutils `timeout` exits 124 when it kills the command.
        return RunOutcome(exit_code=proc.returncode, timed_out=proc.returncode == 124)
