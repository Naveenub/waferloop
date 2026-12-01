"""Real-Docker run of the sim-corner gate through the sandboxed DockerRunner.

test_gate.py checks the gate logic with a fake runner. This one starts a real container per
corner through `DockerRunner`, so the gate is shown to work under the full sandbox policy
(read-only root, no network, non-root, cap-drop, tmpfs /tmp) and not only on the host. Skipped
unless WL_DOCKER_SMOKE=1, so `pytest -q` stays hermetic.

    WL_DOCKER_SMOKE=1 pytest services/analog/analog_flow/test_gate_docker.py -v
    WL_DOCKER_SMOKE=1 WL_SMOKE_IMAGE=<image> pytest services/analog/analog_flow/test_gate_docker.py

Image: WL_SMOKE_IMAGE, else WAFERLOOP_TOOLS_IMAGE, else the pinned tool image (`make image`). It
needs `ngspice` on the entrypoint's PATH for the surrogate gate (repo-owned models) and the
SKY130 PDK under /opt/pdk for the real one, which is skipped when the image has no PDK. The
image must already be present: the sandbox runs with --pull=never.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.open.runner import DEFAULT_IMAGE, DockerRunner
from analog_flow.gate import run_gate
from analog_flow.spec import AnalogSpec

pytestmark = pytest.mark.skipif(
    os.environ.get("WL_DOCKER_SMOKE") != "1", reason="set WL_DOCKER_SMOKE=1 to run against Docker"
)

ROOT = Path(__file__).resolve().parents[3]
IMAGE = os.environ.get("WL_SMOKE_IMAGE") or os.environ.get("WAFERLOOP_TOOLS_IMAGE") or DEFAULT_IMAGE
UID = os.getuid() or 1000  # never run the sandbox as root, even if the test itself does
GID = os.getgid() or 1000


@pytest.fixture(scope="module")
def runner() -> DockerRunner:
    # With WL_DOCKER_SMOKE=1 the caller asked for a real run: a missing docker or image is a
    # failure, not a skip.
    assert shutil.which("docker"), "docker not on PATH"
    img = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    assert img.returncode == 0, f"image {IMAGE!r} not present (sandbox is --pull=never)"
    return DockerRunner(image=IMAGE, cpus=2, memory="4g", uid=UID, gid=GID)


def test_surrogate_gate_passes_every_corner_in_the_sandbox(tmp_path, runner):
    r = run_gate(AnalogSpec.from_yaml(ROOT / "tools/analog/ldo_surrogate.yaml"), runner, tmp_path)
    assert r.failures == []
    assert r.passed and r.corners_run == r.corners_total == 45
    assert not r.layout_allowed  # a surrogate pass never unlocks layout


def test_sky130_gate_passes_every_corner_in_the_sandbox(tmp_path, runner):
    spec = AnalogSpec.from_yaml(ROOT / "tools/analog/ldo_sky130.yaml")
    if runner.run(["test", "-f", spec.lib], tmp_path, 30, "probe.log").exit_code != 0:
        pytest.skip(f"{IMAGE} has no {spec.lib}")
    r = run_gate(spec, runner, tmp_path)
    assert r.failures == []
    assert r.passed and r.layout_allowed and r.corners_run == r.corners_total == 45
