"""The sandbox policy (docs/sandbox-policy.md) is enforced here, not just described."""

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from adapters.open.runner import (
    RUNTIME_ENV,
    TENANCY_ENV,
    DockerRunner,
    SandboxPolicyError,
    check_runtime,
    scrub_workdir,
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


def test_root_host_gets_a_non_root_container_user(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: 0)
    monkeypatch.setattr(os, "getgid", lambda: 0)
    cmd = DockerRunner(image="img").command(["yosys"], tmp_path, 60, "n")
    assert cmd[cmd.index("--user") + 1] == "10001:10001"


def test_root_host_hands_over_the_work_dir_without_following_links(tmp_path, monkeypatch):
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.v").write_text("")
    outside = tmp_path / "outside"
    outside.write_text("")
    (work / "link").symlink_to(outside)
    os.link(outside, work / "hard")
    owned: list[str] = []
    monkeypatch.setattr(os, "getuid", lambda: 0)
    monkeypatch.setattr(os, "lchown", lambda p, u, g: owned.append(os.path.relpath(p, work)))
    monkeypatch.setattr(subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 0))
    DockerRunner(image="img").run(["x"], work, 5, "log")
    assert sorted(owned) == [".", "link", "src", "src/a.v"]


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
        # pen test PT-01: spellings and duplicates the old deny-list missed
        lambda c: [*c[:2], "--volume=/:/mnt", *c[2:]],
        lambda c: [*c[:2], "-v/:/mnt", *c[2:]],
        lambda c: [
            a.replace(":/work:rw", ":/work:rw") if ":/work" not in a else "/:/work:rw" for a in c
        ],
        lambda c: [*c[:2], "--network", "host", *c[2:]],
        lambda c: [*c[:2], "--pid", "host", *c[2:]],
        lambda c: [*c[:2], "--userns", "host", *c[2:]],
        lambda c: [*c[:2], "--cgroupns=host", *c[2:]],
        lambda c: [*c[:2], "--pids-limit=-1", *c[2:]],
        lambda c: [*c[:2], "--read-only=false", *c[2:]],
        lambda c: [*c[:2], "-u", "0", *c[2:]],
        lambda c: [*c[:2], "--user=0", *c[2:]],
        lambda c: [*c[:2], "--security-opt", "seccomp=/tmp/open.json", *c[2:]],
        lambda c: [*c[:2], "--security-opt", "no-new-privileges=false", *c[2:]],
        lambda c: [*c[:2], "-e", "AWS_SECRET_ACCESS_KEY", *c[2:]],
        lambda c: [*c[:2], "--env-file", "/etc/shadow", *c[2:]],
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


def test_multi_tenant_requires_a_strong_runtime(tmp_path, monkeypatch):
    r = DockerRunner(image="img", uid=1000, gid=1000)
    monkeypatch.setenv(TENANCY_ENV, "multi")
    monkeypatch.delenv(RUNTIME_ENV, raising=False)
    with pytest.raises(SandboxPolicyError, match="multi"):
        r.command(["yosys"], tmp_path, 60, "n")  # unset runtime = daemon default = runc
    monkeypatch.setenv(RUNTIME_ENV, "runc")
    with pytest.raises(SandboxPolicyError, match="multi"):
        r.command(["yosys"], tmp_path, 60, "n")
    for strong in ("runsc", "kata", "kata-runtime"):
        monkeypatch.setenv(RUNTIME_ENV, strong)
        assert f"--runtime={strong}" in r.command(["yosys"], tmp_path, 60, "n")


def test_tenancy_value_is_validated(tmp_path, monkeypatch):
    monkeypatch.setenv(TENANCY_ENV, "Multi")  # a typo must not fall back to the weaker rule
    with pytest.raises(SandboxPolicyError, match="single"):
        DockerRunner(image="img", uid=1000, gid=1000).command(["yosys"], tmp_path, 60, "n")


def test_validate_rejects_weak_or_duplicate_runtime_flags(tmp_path, monkeypatch):
    good = _good(tmp_path)
    monkeypatch.setenv(TENANCY_ENV, "multi")
    with pytest.raises(SandboxPolicyError):
        validate_docker_argv(good)  # no --runtime at all
    with pytest.raises(SandboxPolicyError):
        validate_docker_argv([*good[:2], "--runtime=runc", *good[2:]])
    validate_docker_argv([*good[:2], "--runtime=runsc", *good[2:]])
    with pytest.raises(SandboxPolicyError, match="more than one"):
        validate_docker_argv([*good[:2], "--runtime=runsc", "--runtime", "runc", *good[2:]])


@pytest.mark.parametrize("tenancy", [None, "single", "multi", "bogus"])
@pytest.mark.parametrize("runtime", [None, "runc", "runsc", "kata", "kata-runtime", "nvidia"])
def test_shell_runtime_guard_agrees_with_python(tenancy, runtime):
    """tools/sandbox/runtime.sh (used by run_baseline.sh, run_block.sh) must accept and refuse
    exactly what runner.check_runtime does."""
    env = {"PATH": "/usr/bin:/bin"}
    if tenancy:
        env[TENANCY_ENV] = tenancy
    if runtime:
        env[RUNTIME_ENV] = runtime
    sh = subprocess.run(
        ["bash", "-c", "source tools/sandbox/runtime.sh && printf %s \"$RUNTIME_FLAG\""],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    try:
        check_runtime(runtime, tenancy)
        py_ok = True
    except SandboxPolicyError:
        py_ok = False
    assert (sh.returncode == 0) == py_ok, (tenancy, runtime, sh.stderr)
    if py_ok:
        assert sh.stdout == (f"--runtime={runtime}" if runtime else "")


def test_scrub_removes_links_that_leave_the_workdir(tmp_path):
    secret = tmp_path / "host_secret.txt"
    secret.write_text("shadow")
    work = tmp_path / "work"
    (work / "runs/t/final").mkdir(parents=True)
    (work / "runs/t/final/metrics.json").write_text("{}")
    (work / "sta.log").symlink_to(secret)  # file link out of the work dir
    (work / "runs/t/evil").symlink_to(tmp_path)  # dir link out of the work dir
    (work / "runs/t/chain").symlink_to(work / "sta.log")  # inside, but resolves outside
    (work / "runs/t/ok.json").symlink_to("final/metrics.json")  # stays inside: kept
    (work / "runs/t/dangling").symlink_to("/work/nowhere")  # absolute container path: dangling
    os.mkfifo(work / "pipe")
    removed = scrub_workdir(work)
    assert sorted(removed) == sorted(
        ["sta.log", "runs/t/evil", "runs/t/chain", "runs/t/dangling", "pipe"]
    )
    assert (work / "runs/t/ok.json").read_text() == "{}"
    assert (work / "runs/t/final/metrics.json").exists() and secret.read_text() == "shadow"
    assert scrub_workdir(work) == []  # idempotent


def test_run_scrubs_before_returning(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    secret.write_text("x")
    work = tmp_path / "w"
    work.mkdir()

    def fake_run(cmd, stdout, **_):  # stands in for `docker run`: the "tool" plants a link
        (work / "out.rpt").symlink_to(secret)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = DockerRunner(image="img", uid=1000, gid=1000).run(["yosys"], work, 5, "log")
    assert out.exit_code == 0 and not (work / "out.rpt").is_symlink()


def test_smoke_test_is_wired_up():
    assert "sandbox-smoke" in (ROOT / "Makefile").read_text()
    assert (ROOT / "docs/runtime-escape-review.md").exists()


def _flow_invocations(script: Path) -> list[list[str]]:
    """`docker run` commands in a shell script that execute the flow (have `timeout`)."""
    text = script.read_text().replace("\\\n", " ")
    out = []
    for line in text.splitlines():
        if "docker run" in line and " timeout " in line:
            cmd = line.split("||")[0].strip()
            cmd = re.sub(r"\$\(([^)]*)\)", "1000", cmd)  # $(id -u) -> uid placeholder
            argv = shlex.split(
                cmd.replace("$PWD/$RUN", "/w")
                .replace('"$IMAGE_TAG"', "img")
                .replace("$RUNTIME_FLAG", "")
            )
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


def test_image_cannot_be_a_flag_and_workdir_cannot_smuggle_mount_options(tmp_path):
    with pytest.raises(SandboxPolicyError):
        DockerRunner(image="--cgroupns=host", uid=1000, gid=1000).command(["x"], tmp_path, 5, "n")
    evil = tmp_path / "a:/work:rw,/etc"
    evil.mkdir(parents=True)
    with pytest.raises(SandboxPolicyError):
        DockerRunner(image="img", uid=1000, gid=1000).command(["x"], evil, 5, "n")


def test_timeout_removes_the_container_before_scrubbing(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[1])
        if cmd[1] == "run":
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = DockerRunner(image="img", uid=1000, gid=1000).run(["x"], tmp_path, 5, "log")
    assert out.timed_out and calls == ["run", "rm"]
