"""Sandboxed command execution for OpenBackend.

Every EDA command runs inside the pinned tool image under the policy in docs/sandbox-policy.md. The policy lives in this
file (`SANDBOX_FLAGS`, `validate_docker_argv`); the shell entry points (tools/baseline/run_baseline.sh,
tools/flows/run_block.sh) must carry the same flags, and test_sandbox_policy.py fails if any of them drifts.
"""

from __future__ import annotations

import os
import re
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


# Every option a sandboxed `docker run` may carry, with its arity. Anything else before the image is
# refused (allow-list), so a new or aliased docker flag cannot weaken the sandbox. Options listed in
# REPEATABLE may appear more than once; all others at most once (docker: the last one wins, so a
# duplicate would silently override a checked value).
_VALUE_OPTS = {
    "--name": "--name", "--user": "--user", "-u": "--user", "--env": "--env", "-e": "--env",
    "--workdir": "--workdir", "-w": "--workdir", "--security-opt": "--security-opt",
    "--cpus": "--cpus", "--memory": "--memory", "--memory-swap": "--memory-swap",
    "--tmpfs": "--tmpfs", "--runtime": "--runtime", "--volume": "--volume", "-v": "--volume",
    "--ulimit": "--ulimit", "--pids-limit": "--pids-limit", "--network": "--network",
    "--net": "--network", "--ipc": "--ipc", "--pull": "--pull", "--cap-drop": "--cap-drop",
}  # fmt: skip
_BOOL_OPTS = {"--rm": "--rm", "--read-only": "--read-only"}
_REPEATABLE = frozenset({"--env", "--security-opt", "--tmpfs", "--ulimit", "--volume"})
_SENSITIVE_SRC = frozenset(
    {"/", "/etc", "/root", "/home", "/var", "/var/run", "/run", "/proc", "/sys", "/dev", "/boot"}
)
_SIZE = re.compile(r"[1-9][0-9]*[bkmgBKMG]?")
_USER = re.compile(r"[1-9][0-9]*(:[0-9]+)?")


def _parse_docker_run(args: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """Split `docker run ...` into canonical (option, value) pairs and the image+command tail."""
    if len(args) < 3 or args[1] != "run":
        raise SandboxPolicyError("not a `docker run` command")
    opts: list[tuple[str, str | None]] = []
    i = 2
    while i < len(args) and args[i].startswith("-"):
        tok = args[i]
        name, eq, val = tok.partition("=")
        for bad in FORBIDDEN_FLAGS:
            if tok == bad or tok.startswith(bad + "="):
                raise SandboxPolicyError(f"forbidden flag {bad}")
        if name in _BOOL_OPTS:
            if eq:
                raise SandboxPolicyError(f"{name} takes no value")
            opts.append((_BOOL_OPTS[name], None))
        elif name in _VALUE_OPTS:
            if not eq:
                i += 1
                if i >= len(args):
                    raise SandboxPolicyError(f"{name} needs a value")
                val = args[i]
            opts.append((_VALUE_OPTS[name], val))
        else:
            raise SandboxPolicyError(f"option {tok!r} is not in the sandbox allow-list")
        i += 1
    tail = args[i:]
    if not tail:
        raise SandboxPolicyError("no image given")
    return opts, tail


def validate_docker_argv(cmd: Sequence[str]) -> None:
    """Raise SandboxPolicyError unless `cmd` (a full `docker run ...` argv) meets the policy.

    Allow-list, not deny-list: unknown options are refused, duplicated options are refused (docker
    lets the last one win), every value is checked in whichever spelling it was given.
    """
    opts, tail = _parse_docker_run(list(cmd))
    seen: dict[str, list[str | None]] = {}
    for name, val in opts:
        if name in seen and name not in _REPEATABLE:
            raise SandboxPolicyError(f"more than one {name} given")
        seen.setdefault(name, []).append(val)
    runtime = seen.get("--runtime", [None])[0]
    check_runtime(runtime, os.environ.get(TENANCY_ENV))
    for flag in SANDBOX_FLAGS:  # presence, in either spelling, with exactly the required value
        name, _, want = flag.partition("=")
        got = seen.get(name)
        if got is None or (want and want not in got):
            raise SandboxPolicyError(f"missing required flag {flag}")
        if want and name != "--ulimit" and got != [want]:
            raise SandboxPolicyError(f"{name} must be {want}")
    if "--ulimit" in seen and any(
        u not in ("core=0", "nofile=4096:4096") for u in seen["--ulimit"]
    ):
        raise SandboxPolicyError("only the core and nofile ulimits are allowed")
    if tail[0].startswith("-") or not tail[0]:
        raise SandboxPolicyError("bad image reference")
    sec = set(seen.get("--security-opt", []))
    if "no-new-privileges" not in sec:
        raise SandboxPolicyError("missing --security-opt no-new-privileges")
    for bad in FORBIDDEN_SECURITY_OPTS:
        if bad in sec:
            raise SandboxPolicyError(f"forbidden security option {bad}")
    if sec != {"no-new-privileges"}:
        raise SandboxPolicyError(
            f"security options {sorted(sec - {'no-new-privileges'})} not allowed"
        )
    for need in ("--cpus", "--memory", "--memory-swap"):
        if need not in seen:
            raise SandboxPolicyError(f"missing resource limit {need}")
    mem = str(seen["--memory"][0])
    if not _SIZE.fullmatch(mem) or seen["--memory-swap"][0] != mem:
        raise SandboxPolicyError("--memory must be a positive size and --memory-swap equal to it")
    try:
        if float(str(seen["--cpus"][0])) <= 0:
            raise ValueError
        if not 0 < int(str(seen["--pids-limit"][0])) <= 2048:
            raise ValueError
    except ValueError:
        raise SandboxPolicyError("--cpus must be > 0 and --pids-limit in 1..2048") from None
    user = seen.get("--user", [None])[0]
    if user is None or not _USER.fullmatch(str(user)):
        raise SandboxPolicyError("must run as an explicit non-root --user (numeric uid:gid)")
    for e in seen.get("--env", []):
        if "=" not in str(e):
            raise SandboxPolicyError(
                "-e must give NAME=value (a bare name copies the host's value)"
            )
    for t in seen.get("--tmpfs", []):
        path, _, o = str(t).partition(":")
        if path != "/tmp" or not {"nosuid", "nodev"} <= set(o.split(",")):  # noqa: S108
            raise SandboxPolicyError("only --tmpfs /tmp with nosuid,nodev is allowed")
    vols = seen.get("--volume", [])
    if len(vols) != 1:
        raise SandboxPolicyError("exactly one -v <workdir>:/work is required")
    parts = str(vols[0]).split(":")
    src, dst, mode = parts[0], parts[1] if len(parts) > 1 else "", parts[2:] or ["rw"]
    if dst != "/work" or len(mode) != 1 or mode[0] not in ("rw", "ro"):
        raise SandboxPolicyError(f"mount target {dst!r} not allowed")
    norm = os.path.normpath(src)
    if (
        not src.startswith("/")
        or ".." in src.split("/")
        or "," in src
        or norm in _SENSITIVE_SRC
        or norm.endswith(".sock")
    ):
        raise SandboxPolicyError(f"mount source {src!r} not allowed")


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


# Container identity when the host process is root (the image's `runner` user): the policy never runs a tool as root.
SANDBOX_UID = SANDBOX_GID = 10001


def _give_to(workdir: Path, uid: int, gid: int) -> None:
    """Hand the work dir to the container user; only root can, and only root needs to.

    Never follows a symlink, and skips hard-linked files: their other name may be outside the work dir.
    """
    os.lchown(workdir, uid, gid)
    for dirpath, dirnames, filenames in os.walk(workdir, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            st = os.lstat(path)
            if stat.S_ISDIR(st.st_mode) or st.st_nlink == 1:
                os.lchown(path, uid, gid)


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
        # Only the default is remapped: an explicit uid=0 is still refused by the policy.
        self.drop_root = uid is None and os.getuid() == 0
        if self.drop_root:
            self.uid, self.gid = SANDBOX_UID, SANDBOX_GID if gid is None else gid
        else:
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
        wd = str(workdir.resolve())
        if ":" in wd or "," in wd or not wd.startswith("/"):
            raise SandboxPolicyError(f"work dir {wd!r} must be absolute with no ':' or ','")
        validate_docker_argv(cmd)
        return cmd

    def run(self, argv: Sequence[str], workdir: Path, timeout_s: int, log_name: str) -> RunOutcome:
        name = f"wl-{uuid.uuid4().hex[:12]}"
        cmd = self.command(argv, workdir, timeout_s, name)
        if self.drop_root:
            _give_to(workdir.resolve(), self.uid, self.gid)        
        with (workdir / log_name).open("wb") as log:
            try:
                # In-container `timeout` is the primary limit; the outer one is a backstop.
                proc = subprocess.run(
                    cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout_s + 60, check=False
                )
            except subprocess.TimeoutExpired:
                # rm -f kills AND waits for removal, so nothing can still write to the work dir
                # while it is scrubbed and then read on the host.
                subprocess.run([self.docker, "rm", "-f", name], capture_output=True, check=False)
                scrub_workdir(workdir)
                return RunOutcome(exit_code=124, timed_out=True)
        scrub_workdir(workdir)
        # coreutils `timeout` exits 124 when it kills the command.
        return RunOutcome(exit_code=proc.returncode, timed_out=proc.returncode == 124)
