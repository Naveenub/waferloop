# Runtime escape review (gVisor / Kata / Firecracker)

Closes the "runtime escape review" item of `docs/sandbox-policy.md` and `docs/threat-model.md` as far as a desk review can. 
**Status: findings fixed in code where possible; not signed off until a gVisor or Kata PASS row is in the smoke record 
+below and the `Sandbox sign-off:` line is filled in by the security reviewer (`make sandbox-signoff-check` is the gate).**

## Scope and method

- Question: can RTL, configs, Tcl/Python plugins or tool output run by `DockerRunner` or the shell entry points reach
  the host, another tenant, or host data?
- Method: read `adapters/open/runner.py`, `tools/baseline/run_baseline.sh`, `tools/flows/run_block.sh`, every host-side
  reader of work-dir output, and the isolation properties of each runtime option.
- Not done: no pentest, no fuzzing, and nothing was run against a real runtime in this review (no Docker, gVisor or KVM
  host was available). Everything about runtime internals below is general design knowledge, not a measurement of this
  deployment. Versions, kernel and platform choices must be checked on the real host.

## Runtime options

| Option | Boundary | What an escape needs | Cost / caveats |
| --- | --- | --- | --- |
| `runc` (Docker default) | Shared host kernel; namespaces, cgroups, seccomp, dropped caps | A host kernel bug reachable through the allowed syscalls, or a runc bug (e.g. CVE-2019-5736, CVE-2024-21626 fixed in runc 1.1.12) | Fastest. Acceptable for single-tenant dev only |
| `runsc` (gVisor) | User-space kernel (Sentry) re-implements Linux; file access through a separate Gofer; Sentry itself runs under a tight host seccomp filter | A Sentry or Gofer bug **and** a way past the Sentry's reduced host syscall surface | Some syscalls/`/proc`/`/sys` behave differently; I/O-heavy flows (LibreLane, simulators) are slower. Run the real flow, not just the smoke, before choosing it |
| `kata` / `kata-runtime` | Each container in its own VM with a guest kernel | A guest kernel bug **and** a hypervisor/KVM bug | Needs `/dev/kvm` (bare metal or nested virt); VM start cost; memory overhead |
| Firecracker | microVM (KVM) with a minimal device model, run under its `jailer` | A guest kernel bug **and** a Firecracker/KVM bug | Not an OCI runtime: used here only through Kata (`kata-fc`). Kata+Firecracker has limited host-directory sharing, so verify that `-v <workdir>:/work` works before choosing it; if not, use Kata with another hypervisor or copy files in and out |

Decision: **gVisor (`runsc`) is the default for multi-tenant Docker hosts; Kata (QEMU or Cloud Hypervisor) is the alternative 
where the flows do not run correctly under gVisor or where a VM boundary is required; Firecracker only via Kata and 
only after the volume check above.** `runc` is dev-only.

## Findings

| # | Severity | Finding | Status |
| --- | --- | --- | --- |
| 1 | High | "Multi-tenant must use `runsc`/Kata" was documentation only. Unset runtime (= daemon default, usually `runc`) and `runc` were accepted everywhere. | **Fixed.** `WAFERLOOP_TENANCY=multi` makes `check_runtime` (runner) and `tools/sandbox/runtime.sh` (shell) refuse anything but `runsc`, `kata`, `kata-runtime`. A bad `WAFERLOOP_TENANCY` value is an error, not a fallback. Python and shell are tested against each other |
| 2 | High | The shell entry points (`run_baseline.sh`, `run_block.sh`) never passed `--runtime`, so `WAFERLOOP_SANDBOX_RUNTIME` was silently ignored for baseline and eval-block flows. | **Fixed.** Both source `runtime.sh` and pass `$RUNTIME_FLAG` on every `docker run` |
| 3 | High | The work dir is the one path shared with the host and is attacker-controlled, but adapters read it with `read_text()`/`glob()`, which follow symlinks. A tool could leave `sta.log -> /etc/shadow` or `final -> ~/.ssh` and have host files read into results and LLM prompts. A FIFO would hang a host read. This is a data escape that no runtime blocks. | **Fixed.** `scrub_workdir` runs after every `DockerRunner.run` (also on timeout): deletes symlinks that resolve outside the work dir and non-regular files. Tested |
| 4 | Medium | `validate_docker_argv` ignored `--runtime` entirely: `--runtime=runc` after a strong runtime, or the split form `--runtime runc`, were not examined. | **Fixed.** Both forms parsed; more than one `--runtime` is refused |
| 5 | Medium | The policy was only checked on the argv. Nothing proved the kernel enforces it. | **Fixed (needs a run on the target host).** `make sandbox-smoke`, see below |
| 6 | Medium | `DockerRunner` talks to a root Docker daemon. Validation is client-side: anything that can reach the socket (the `docker` group) can start any container and is root-equivalent on the host. | **Open.** Put the runner behind a service that accepts only validated job specs (not raw argv), or use rootless Docker/Podman; on k8s rely on the admission policy in `sandbox-policy.md` |
| 7 | Medium | Side channels (SMT, shared caches) cross every runtime boundary except dedicated hardware. | **Open.** For multi-tenant: one tenant per node pool, or SMT off / core scheduling, decided with the security reviewer |
| 8 | Medium | Runtime and kernel patch level decide whether the table above holds. Nothing pins or checks `runsc`/Kata/host kernel versions. | **Open.** Pin and record versions in the smoke record; patch cadence in the ops runbook |
| 9 | Low | Per-run disk quota is not enforced by `docker run` flags; `/work` can fill the host disk. | **Open** (already listed in `sandbox-policy.md`: XFS project quota or `ephemeral-storage`) |
| 10 | Low | `/tmp` is `exec` (tools need it). A dropped binary can run, but with no caps, no network, no new privileges and a read-only root. | Accepted |
| 11 | Info | The base image is pinned by digest (`BASE_IMAGE_DIGEST` in `images/tools.lock.env`, from docker-library/repo-info; confirm with `make image-digest`) and `make image` refuses an empty one. | Tracked separately (`make image-digest`) |

## Required configuration for a multi-tenant host

1. `WAFERLOOP_TENANCY=multi` and `WAFERLOOP_SANDBOX_RUNTIME=runsc` (or `kata`) in the worker's environment.
2. Runtime registered with the daemon (`docker info --format '{{json .Runtimes}}'` lists it); the smoke fixture fails if it is not.
3. One container per run, never shared across tenants (already true: `--rm`, unique `--name`); a work dir per run, never shared across tenants.
4. Pin and record: host kernel, Docker, `runsc`/Kata/Firecracker versions, gVisor platform.
5. Resolve findings 6-9 or record the accepted risk with the reviewer's name.

## Smoke test

`make sandbox-smoke` runs `adapters/open/test_sandbox_smoke.py` against real containers (details in `sandbox-policy.md`, 
Verification). On a gVisor host:

```
WAFERLOOP_TENANCY=multi WAFERLOOP_SANDBOX_RUNTIME=runsc make sandbox-smoke
```

Probes that gVisor/Kata may legitimately report differently (`Seccomp`, `NoNewPrivs` in `/proc/self/status`) are checked 
on runc and only checked-if-present on a strong runtime. If a probe fails on `runsc`, treat it as a finding, not as a 
test to loosen.

## Smoke record

Rows are written by `make sandbox-record RUNTIME=runsc` (or `kata`, `runc`), which runs the smoke and fills in host
kernel, Docker, runtime version, image ID and PASS/FAIL from the host. Do not type or edit rows; a FAIL row stays as
the record and the gate ignores it. CI job `sandbox-gvisor` produces the same row as the `sandbox-record` artifact and
in the job summary; copy that row here by running the make target on the host, or paste the artifact row unchanged.
Only a PASS on `runsc`, `kata` or `kata-runtime` counts; `runc` rows are informational.

| Date | Host kernel | Docker | Runtime + version | Image | Result | Who |
| --- | --- | --- | --- | --- | --- | --- |
| _not run_ | | | runc | | | |
| _not run_ | | | runsc | | | |
| _not run_ | | | kata | | | |

## Sign-off

The reviewer is a person other than whoever recorded the run. They read the PASS row and findings 6-9, then write
the lines below themselves, replacing `PENDING`. Nobody else edits them (not CI, not the recorder, not an assistant).
`make sandbox-signoff-check` fails until all five lines are filled in and a strong-runtime PASS row exists that the
reviewer did not record and that is not newer than the sign-off date.

Line formats (the gate parses these):

- `Finding N: resolved - <how, with a commit or doc link>`
- `Finding N: accepted by <name> - <why the risk is acceptable and until when>`
- `Sandbox sign-off: APPROVED by <name> on <YYYY-MM-DD>`

Finding 6: PENDING
Finding 7: PENDING
Finding 8: PENDING
Finding 9: PENDING

Sandbox sign-off: PENDING
