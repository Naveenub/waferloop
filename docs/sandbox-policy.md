# Sandbox policy (v1)

Blueprint section 12 / first-30-days item 7. Applies to every process that runs EDA tools, simulators or any other code derived from customer or agent-supplied input. Enforced in code: `adapters/open/runner.py` (`SANDBOX_FLAGS`, `validate_docker_argv`) and `adapters/open/test_sandbox_policy.py`. A command that fails validation is never executed.

## Scope and threat

RTL, configs, scripts, logs and tool plugins are untrusted. A tool run may be hostile or buggy (malicious Verilog `$system`/`$fopen`, Tcl `exec`, Makefile/yosys-script injection, fork bombs, memory/disk exhaustion, exfiltration). The sandbox must contain all of it.

## Mandatory controls (Docker / k3s Job)

| Control | Setting | Why |
| --- | --- | --- |
| Network | `--network=none` | No exfiltration, no fetching code at run time |
| Filesystem | `--read-only` root; writable only `tmpfs /tmp` (`rw,exec,nosuid,nodev`, 2g) and the per-run work dir at `/work` | Tools cannot modify the image or persist state |
| User | Explicit non-root `--user uid:gid`; uid 0 is refused | Limits blast radius of a container escape |
| Capabilities | `--cap-drop=ALL`, no `--cap-add` | |
| Privilege | `--security-opt no-new-privileges`; never `--privileged`, `seccomp=unconfined`, `apparmor=unconfined`, `label=disable` | Docker default seccomp profile stays on |
| Namespaces | `--ipc=none`; never `--pid=host`, `--ipc=host`, `--network=host`, `--userns=host` | |
| Devices / sockets | No `--device`, no `--volumes-from`, no docker socket | |
| Mounts | One bind mount only: `<run workdir>:/work:rw`. No `$HOME`, no repo root, no secrets | Inputs are copied into the work dir; outputs are read back from it |
| Image | Pinned tag/digest from `images/tools.lock.env`, `--pull=never` (built or loaded beforehand) | Reproducible; no run-time pulls |
| CPU / memory | `--cpus` (default 4), `--memory` (default 12g), `--memory-swap` = memory (no swap) | |
| Processes / files | `--pids-limit=2048`, `--ulimit nofile=4096:4096`, `--ulimit core=0` | Fork bombs, fd exhaustion, core dumps leaking data |
| Time | In-container `timeout <s>` is primary; host-side kill at `timeout + 60s` is the backstop (container killed by name) | Exit 124 = timed out |
| Disk | Work dir lives on a per-run directory with a quota in non-dev environments (XFS project quota / k8s `ephemeral-storage` limit) | Not enforceable by `docker run` flags alone |
| Identity | One container per run, `--rm`, unique `--name`; no container reuse across tenants or runs | No cross-run residue |

## Stronger isolation (opt-in now, default for multi-tenant)

Set `WAFERLOOP_SANDBOX_RUNTIME=runsc` (gVisor) or a Kata runtime. Allowlist: `runsc`, `kata`, `kata-runtime`, `runc`; anything else raises `SandboxPolicyError`. Firecracker-backed runs go through Kata. Dev (single user, local data) may use plain `runc`. **Any deployment that handles more than one tenant's data must set `WAFERLOOP_TENANCY=multi`**, which makes `runner.py` and the shell entry points (`tools/sandbox/runtime.sh`) refuse to start a container unless the runtime is `runsc`, `kata` or `kata-runtime` (unset and `runc` are refused). Any other `WAFERLOOP_TENANCY` value is an error.
Escape review: `docs/runtime-escape-review.md`.

## Kubernetes equivalent (tool Jobs, wl-tools namespace, P1)

Same controls expressed as: `runAsNonRoot: true`, explicit `runAsUser/Group`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`, `runtimeClassName: gvisor`, emptyDir for `/tmp` and `/work` with `sizeLimit`, resource requests/limits, `activeDeadlineSeconds`, and a default-deny `NetworkPolicy` (ingress and egress) in the namespace. Admission (Kyverno/Pod Security `restricted`) rejects any Job in that namespace that does not meet this.

## Data handling

- Only the work dir is writable and visible; artifacts are copied out by the adapter, then the work dir is deleted (or         retained per customer policy). The work dir is attacker-controlled: after every run `runner.scrub_workdir` deletes           symlinks that resolve outside it and any FIFO/socket/device node, before any adapter reads a file.
- Logs from tools are untrusted text: parsed by adapters into structured results, and fenced/stripped before any LLM sees      them (threat-model.md).
- No secrets are passed into the sandbox (no env vars, no mounts). Tools do not need any.
- Source fetching happens on the host, outside the sandbox, from pinned SHAs, before the run (`run_baseline.sh`,               `run_block.sh`).

## Allowed exceptions

None for network or privileges. Any change to this table requires an ADR and a security reviewer; `test_sandbox_policy.py` must be updated in the same PR.

## Verification

- `pytest adapters/open/test_sandbox_policy.py`: runner output and both shell entry points satisfy the policy; weakened        commands are rejected.
- Real-Docker smoke: `make sandbox-smoke` (`tools/sandbox/smoke.sh` -> `adapters/open/test_sandbox_smoke.py`). It starts       real containers through `DockerRunner` and checks: only loopback exists, root fs is read-only while /tmp and /work are       writable, uid/gid are the requested non-root ones, all four capability sets are zero, NoNewPrivs and the default seccomp     filter are on (runc), the docker socket and host HOME are not visible, a fork bomb is contained by `--pids-limit`, a 512m    write under a 64m limit is killed, the in-container timeout returns 124, and under `runsc`/`kata` the guest kernel release   differs from the host's. CI runs it on runc against the base image; run it with                                              `WAFERLOOP_SANDBOX_RUNTIME=runsc WAFERLOOP_TENANCY=multi` on the gVisor host and record it with                              `make sandbox-record RUNTIME=runsc`, which writes the row into `docs/runtime-escape-review.md`. Sign-off is checked by       `make sandbox-signoff-check`.

## Out of scope / open

OpenBao secrets flow, SBOM/cosign gating, per-tenant disk quotas in prod: tracked in `docs/threat-model.md`. Open runtime items (daemon trust, SMT, kernel patching, Firecracker volume support): `docs/runtime-escape-review.md`.
