"""The sandbox policy (docs/sandbox-policy.md) is enforced here, not just described."""

import re
import shlex
from pathlib import Path

import pytest

from adapters.open.runner import (
    RUNTIME_ENV,
    DockerRunner,
    SandboxPolicyError,
    validate_docker_argv,
)

ROOT = Path(__file__).resolve().parents[2]


def _good(tmp_path) -> list[str]:
    return DockerRunner(image="img", uid=1000, gid=1000).command(["yosys"], tmp_path, 60, "n")


def test_runner_command_passes_policy(tmp_path):
    validate_docker_argv(_good(tmp_path))


def test_runner_refuses_root(tmp_path):
    with pytest.raises(SandboxPolicyError, match="non-root"):
        DockerRunner(image="img", uid=0, gid=0).command(["yosys"], tmp_path, 60, "n")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: [a for a in c if a != "--network=none"],
        lambda c: [a for a in c if a != "--read-only"],
        lambda c: [a for a in c if a != "--cap-drop=ALL"],
        lambda c: [a for a in c if a != "--pull=never"],
        lambda c: [a for a in c if not a.startswith("--memory=")],
        lambda c: [a for a in c if not a.startswith("--cpus=")],
        lambda c: [*c[:2], "--privileged", *c[2:]],
        lambda c: [*c[:2], "--network=host", *c[2:]],
        lambda c: [*c[:2], "--cap-add=SYS_ADMIN", *c[2:]],
        lambda c: [*c[:2], "--security-opt", "seccomp=unconfined", *c[2:]],
        lambda c: [*c[:2], "-v", "/var/run/docker.sock:/var/run/docker.sock", *c[2:]],
        lambda c: [*c[:2], "-v", "/home/u:/root:rw", *c[2:]],
    ],
)
def test_policy_rejects_weakened_commands(tmp_path, mutate):
    with pytest.raises(SandboxPolicyError):
        validate_docker_argv(mutate(_good(tmp_path)))


def test_runtime_env_is_allowlisted(tmp_path, monkeypatch):
    r = DockerRunner(image="img", uid=1000, gid=1000)
    monkeypatch.setenv(RUNTIME_ENV, "runsc")
    assert "--runtime=runsc" in r.command(["yosys"], tmp_path, 60, "n")
    monkeypatch.setenv(RUNTIME_ENV, "nvidia")
    with pytest.raises(SandboxPolicyError):
        r.command(["yosys"], tmp_path, 60, "n")


def _flow_invocations(script: Path) -> list[list[str]]:
    """`docker run` commands in a shell script that execute the flow (have `timeout`)."""
    text = script.read_text().replace("\\\n", " ")
    out = []
    for line in text.splitlines():
        if "docker run" in line and " timeout " in line:
            cmd = line.split("||")[0].strip()
            cmd = re.sub(r"\$\(([^)]*)\)", "1000", cmd)  # $(id -u) -> uid placeholder
            argv = shlex.split(cmd.replace("$PWD/$RUN", "/w").replace('"$IMAGE_TAG"', "img"))
            out.append(["docker", "run", *argv[argv.index("run") + 1 :]])
    return out


@pytest.mark.parametrize("script", ["tools/baseline/run_baseline.sh", "tools/flows/run_block.sh"])
def test_shell_entrypoints_match_policy(script):
    runs = _flow_invocations(ROOT / script)
    assert runs, f"{script}: no sandboxed docker run found"
    for argv in runs:
        validate_docker_argv(argv)


def test_policy_doc_and_checklist_exist():
    doc = (ROOT / "docs/sandbox-policy.md").read_text()
    for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "no-new-privileges"):
        assert flag in doc
    assert "[x] Sandbox policy" in (ROOT / "docs/phase-0-checklist.md").read_text()
