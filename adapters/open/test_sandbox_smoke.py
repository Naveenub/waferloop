"""Real-Docker smoke test of the sandbox policy (docs/sandbox-policy.md, Verification).

Every other test in test_sandbox_policy.py checks the *argv*. This one runs it: it starts real containers through 
`DockerRunner` and checks that the kernel actually enforces what the flags ask for. Skipped unless WL_DOCKER_SMOKE=1 
and a Docker daemon answers, so `pytest -q` stays hermetic.

    WL_DOCKER_SMOKE=1 pytest adapters/open/test_sandbox_smoke.py -v          # runc (dev)
    WL_DOCKER_SMOKE=1 WAFERLOOP_SANDBOX_RUNTIME=runsc \\
        WAFERLOOP_TENANCY=multi pytest adapters/open/test_sandbox_smoke.py -v  # gVisor
    make sandbox-smoke                                                        # same, via Makefile

Image: WL_SMOKE_IMAGE, else WAFERLOOP_TOOLS_IMAGE, else the pinned tool image. The probes only need `sh`, coreutils 
`timeout`, `id`, `touch`, `dd` and /proc, so any pinned base image (e.g. ubuntu) works when the tool image has not been 
built. The image must already be present: the sandbox runs with --pull=never.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.open.runner import DEFAULT_IMAGE, RUNTIME_ENV, STRONG_RUNTIMES, DockerRunner

pytestmark = pytest.mark.skipif(
    os.environ.get("WL_DOCKER_SMOKE") != "1", reason="set WL_DOCKER_SMOKE=1 to run against Docker"
)

IMAGE = os.environ.get("WL_SMOKE_IMAGE") or os.environ.get("WAFERLOOP_TOOLS_IMAGE") or DEFAULT_IMAGE
RUNTIME = os.environ.get(RUNTIME_ENV) or None
STRONG = RUNTIME in STRONG_RUNTIMES
UID = os.getuid() or 1000  # never probe as root, even if the test itself runs as root
GID = os.getgid() or 1000


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)


@pytest.fixture(scope="module", autouse=True)
def _docker_ready() -> None:
    # With WL_DOCKER_SMOKE=1 the caller asked for a real run: a missing daemon or image is a failure, not a skip, so CI
    # cannot go green without exercising the sandbox.
    assert shutil.which("docker"), "docker not on PATH"
    info = _docker("info", "--format", "{{json .Runtimes}}")
    assert info.returncode == 0, f"docker daemon not reachable: {info.stderr.strip()}"
    if RUNTIME:
        assert f'"{RUNTIME}"' in info.stdout, f"runtime {RUNTIME!r} not registered: {info.stdout}"
    img = _docker("image", "inspect", IMAGE)
    assert img.returncode == 0, f"image {IMAGE!r} not present (sandbox is --pull=never)"


def _run(
    tmp_path: Path, script: str, *, timeout_s: int = 60, memory: str = "1g", cpus: int = 1
) -> tuple[int, bool, str]:
    runner = DockerRunner(image=IMAGE, cpus=cpus, memory=memory, uid=UID, gid=GID)
    tmp_path.chmod(0o777)  # the container user (uid != 0) must be able to write /work
    out = runner.run(["sh", "-c", script], tmp_path, timeout_s, "probe.log")
    return out.exit_code, out.timed_out, (tmp_path / "probe.log").read_text(errors="replace")


def test_no_network(tmp_path):
    # --network=none leaves only loopback. No tool (curl, getent) is needed to prove it.
    # /proc/net/dev, not /sys/class/net: gVisor's sysfs has no such directory.
    rc, _, log = _run(tmp_path, "cat /proc/net/dev")
    assert rc == 0, log
    names = [line.split(":")[0].strip() for line in log.splitlines()[2:]]
    assert names == ["lo"], f"unexpected interfaces: {log!r}"


def test_root_filesystem_is_read_only_but_tmp_and_work_are_writable(tmp_path):
    for path in ("/usr/wl_probe", "/etc/wl_probe", "/opt/wl_probe", "/wl_probe"):
        rc, _, log = _run(tmp_path, f"touch {path}")
        assert rc != 0, f"{path} was writable: {log}"
    rc, _, log = _run(tmp_path, "touch /tmp/ok && touch /work/ok")
    assert rc == 0, log
    assert (tmp_path / "ok").exists()


def test_runs_as_requested_non_root_user(tmp_path):
    rc, _, log = _run(tmp_path, "id -u; id -g")
    assert rc == 0, log
    assert log.split() == [str(UID), str(GID)]


def test_no_capabilities(tmp_path):
    rc, _, log = _run(tmp_path, "grep -E '^Cap(Eff|Prm|Bnd|Inh):' /proc/self/status")
    assert rc == 0, log
    caps = dict(line.split(":\t") for line in log.strip().splitlines())
    for name in ("CapEff", "CapPrm", "CapBnd", "CapInh"):
        assert int(caps[name], 16) == 0, f"{name}={caps[name]}"


def test_no_new_privs_and_seccomp_filter(tmp_path):
    rc, _, log = _run(tmp_path, "grep -E '^(NoNewPrivs|Seccomp):' /proc/self/status")
    assert rc == 0, log
    st = dict(line.split(":\t") for line in log.strip().splitlines())
    if "NoNewPrivs" in st:
        assert st["NoNewPrivs"].strip() == "1", st
    if not STRONG:
        # runc: Docker's default seccomp profile (mode 2 = filter) must be on. gVisor and Kata enforce syscalls in
        # their own kernel and do not report a host seccomp mode here.
        assert st.get("Seccomp", "").strip() == "2", st


def test_cannot_change_kernel_or_host_state(tmp_path):
    # Defence in depth only: the sandbox user is non-root, so these fail on ownership alone. The capability and seccomp
    # tests above are what prove the privileges are really gone.
    probes = [
        "echo wl > /proc/sys/kernel/hostname",
        "echo 1 > /proc/sys/vm/drop_caches",
        "mkdir /sys/fs/cgroup/wl_probe",
    ]
    for p in probes:
        rc, _, log = _run(tmp_path, p)
        assert rc != 0, f"{p!r} succeeded: {log}"


def test_only_the_work_dir_is_shared_with_the_host(tmp_path):
    rc, _, log = _run(tmp_path, "test -e /var/run/docker.sock || test -e /run/docker.sock")
    assert rc != 0, f"docker socket visible inside the sandbox: {log}"
    rc, _, log = _run(tmp_path, "grep -c docker.sock /proc/self/mountinfo")
    assert log.strip() == "0", log  # grep -c exits 1 on zero matches; the count is the signal
    rc, _, log = _run(tmp_path, "awk '$5 == \"/work\"' /proc/self/mountinfo | wc -l")
    assert rc == 0 and log.strip() == "1", log
    home = os.environ.get("HOME", "")
    if home not in ("", "/", "/tmp"):
        rc, _, log = _run(tmp_path, f"ls {home}")
        assert rc != 0, f"host HOME {home} is visible inside the sandbox: {log}"


def test_fork_bomb_is_contained_by_pids_limit(tmp_path):
    script = (
        "echo started; n=0; while [ $n -lt 4000 ]; do sleep 30 & n=$((n+1)); done; "
        "ls /proc | grep -c '^[0-9]'; kill 0"
    )
    rc, timed_out, log = _run(tmp_path, script, timeout_s=45)
    assert not timed_out, "fork bomb outlived the in-container timeout"
    lines = [x for x in log.strip().splitlines() if x.strip().isdigit()]
    forked_out = "fork" in log.lower() or "resource temporarily unavailable" in log.lower()
    # Under gVisor/Kata the host pids limit counts the runtime's own tasks, so hitting it can take
    # down the whole sandbox: the probe starts, fails, and never prints its process count.
    sandbox_died = STRONG and rc != 0 and "started" in log and not lines
    contained = forked_out or sandbox_died or (lines and int(lines[-1]) <= 2048 + 8)
    assert contained, f"not contained (rc={rc}): {log}"


def test_memory_limit_kills_runaway_allocation(tmp_path):
    # /tmp is a tmpfs, so writing to it is charged to the container's memory cgroup. 64m limit, 512m write, no swap
    # (--memory-swap == --memory): the kernel must stop it.
    rc, _, log = _run(
        tmp_path, "dd if=/dev/zero of=/tmp/big bs=1M count=512", memory="64m", timeout_s=60
    )
    assert rc != 0, f"512m written under a 64m limit: {log}"


def test_in_container_timeout_kills_and_reports_124(tmp_path):
    rc, timed_out, _ = _run(tmp_path, "sleep 30", timeout_s=2)
    assert rc == 124 and timed_out


def test_runtime_is_really_in_effect(tmp_path):
    # A strong runtime must not share the host kernel: the guest reports its own release string. (gVisor reports a fixed
    # emulated kernel; Kata reports its guest kernel.) On plain runc the release equals the host's, which is exactly
    # why runc is refused when WAFERLOOP_TENANCY=multi.
    if platform.system() != "Linux":
        pytest.skip("host kernel release is only comparable on a Linux Docker host")
    rc, _, log = _run(tmp_path, "uname -r")
    assert rc == 0, log
    guest, host = log.strip(), platform.release()
    if STRONG:
        assert guest != host, f"{RUNTIME} did not isolate the kernel (guest == host == {host})"
    elif RUNTIME is None or RUNTIME == "runc":
        pytest.skip("runc shares the host kernel; informational only")
