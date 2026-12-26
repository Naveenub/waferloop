# Security policy

waferloop runs untrusted code (RTL, tool scripts, netlists), feeds untrusted text to language models, handles
multi-tenant fab and design data, and signs off chips that people may manufacture. We take reports about any of that
seriously. This file says how to report a problem, what is in scope, what the repository already enforces, and what is
**not** yet proven.

> **Status: pre-release.** Nothing in this repository is deployed to a production environment, no external penetration
> test has been run, and most security controls have been tested against stubs, fakes and throwaway services, not against
> a live cluster. Read [What is verified, and what is not](#what-is-verified-and-what-is-not) before relying on any
> control described here.

## Reporting a vulnerability

**Do not open a public issue, pull request or discussion for a security problem.**

Email **badigernaveen2@gmail.com** with the subject line `waferloop security: <short title>`. Include as much of this
as you can:

- what is affected: file, module, endpoint, manifest or workflow, and the commit or version you looked at
- what an attacker can do and what they need first (an account, a role, network position, a crafted RTL file)
- steps or a proof of concept that reproduces it, using synthetic data only
- the impact you see on confidentiality, integrity, availability, tenant isolation or the human approval gates
- a suggested fix, if you have one
- whether you want to be credited, and under what name

If you are not sure whether something is a vulnerability, report it anyway.

### What to expect

This project is maintained by one person, so these are targets, not guarantees.

| Step | Target |
| --- | --- |
| Acknowledge your report | within 5 business days |
| First assessment (accepted, needs more information, or not a vulnerability) | within 10 business days |
| Status update while the report is open | at least every 14 days |
| Fix, by severity (Critical / High / Medium / Low) | 7 / 30 / 90 days / next release |

We follow coordinated disclosure. Please keep the details private until a fix is released or 90 days have passed since
your report, whichever is first; we will agree an earlier or later date with you if the problem calls for it. When the
fix ships we credit you in `CHANGELOG.md` (under Security) unless you ask us not to. There is no bug bounty.

### Safe harbor

If you act in good faith and follow this policy, we will not pursue legal action against you for your research, and we
will treat a report made this way as authorized under section 8 of the [license](LICENSE). Good faith means:

- test only code you run yourself, or a staging environment that the Owner has authorized in writing for your test
  (see [`docs/pentest-scope.md`](docs/pentest-scope.md)); never test systems or data that belong to a customer, a partner
  or anyone else
- use synthetic tenants and synthetic data, and stop and report if you see something that looks like real customer or
  partner data
- do not read, copy, change or delete data that is not yours, and do not degrade a service for other people (no denial of
  service beyond the limits agreed in writing)
- no social engineering, phishing or physical attacks, and no testing of third-party services
- give us reasonable time to fix the problem before you tell anyone else

This policy cannot authorize testing of someone else's systems. If a third party is involved, you need their permission too.

## Supported versions

waferloop has not made a release. Security fixes go to the `main` branch only.

| Version | Supported |
| --- | --- |
| `main` (pre-release, `0.0.1` in `pyproject.toml`) | yes |
| anything else | no |

## Scope

### In scope

These are the surfaces listed in [`docs/pentest-scope.md`](docs/pentest-scope.md), plus the other code in this repository:

- **API and authentication** (`apps/api`, `data/authz.py`): Keycloak token handling, OpenFGA checks, the `tenant_id`
  claim, the role-to-permission map, security headers, `/metrics` access.
- **Tenant isolation**: Postgres row-level security and the `wl_app` role (`data/`), buckets, Qdrant collections,
  ClickHouse row policies, the per-tenant provisioning in `tools/tenancy/`.
- **MCP servers** (`mcp/eda`, `mcp/fab`, `mcp/knowledge`): agent identity pinning, OPA bypass, argument and path
  injection, authorization before schema.
- **Tool sandbox** (`adapters/open/runner.py`, `docs/sandbox-policy.md`): argv validation, runtime selection, work-directory
  scrubbing, escape from a tool container, reads of host files through the work directory.
- **Prompt injection**: text in RTL comments, tool logs, PDFs, datasheets, SOPs, partner CSVs or specs that changes tool
  permissions, bypasses a gate, forges evidence, or makes an agent approve something it must not approve.
- **Human gates and the reviewer**: anything that lets an agent, or a user without the right role, approve a spec, a
  release or an excursion decision, or that lets a gate be passed without tool evidence.
- **Audit log** (`data/audit_log.py`, `data/audit_ship.py`): edit, delete, reorder, truncate or forge a record, or make an
  action succeed without its audit record.
- **Supply chain**: the air-gap bundle and its verification, the CI workflows, image pinning, the SBOM and signing
  steps, dependency confusion in the manifests.
- **Secrets**: a secret in the repository, in a log, in a prompt, in an image layer or in an artifact.
- **Infrastructure manifests** (`infra/`): privilege escalation, missing network policy, weak defaults that would reach a
  production overlay.
- **The web UI** (`apps/web`): XSS, CSRF, token leakage, the content security policy.

### Out of scope

- customer or partner production systems, and any system you do not own
- social engineering, phishing, physical access
- denial of service beyond limits agreed in writing, and volumetric attacks
- third-party services and the upstream tools themselves (Yosys, OpenROAD, Keycloak and so on): report those upstream;
  tell us if our configuration makes an upstream issue exploitable
- the throwaway development credentials in `infra/k3s/secrets-dev.yaml` and the dev realm in `infra/auth`: they are
  public on purpose and must never reach a production cluster (see the next section)
- a language model producing a wrong answer, with no gate or permission bypassed: report it as a quality bug
- findings that need a root user, a debugger or physical access to a machine that already runs waferloop
- missing security headers on pages that serve no data, and reports from automated scanners with no demonstrated impact

## What is verified, and what is not

The honest state of each control, taken from the phase checklists ([`docs/phase-5-checklist.md`](docs/phase-5-checklist.md),
[`docs/phase-7-checklist.md`](docs/phase-7-checklist.md)) and the [threat model](docs/threat-model.md). "Tested" means an
automated test in this repository passes. "Not run" means it has never been exercised outside tests.

| Control | Where | State |
| --- | --- | --- |
| Tool sandbox: allow-listed `docker run` options, non-root, read-only root, no network, all capabilities dropped, no new privileges, pid, memory and time limits, one container per run | `adapters/open/runner.py`, `docs/sandbox-policy.md` | Tested, including real containers on `runc` in CI (`make sandbox-smoke`). A command that fails validation never runs |
| Strong runtime for multi-tenant use (`WAFERLOOP_TENANCY=multi` refuses `runc`) | `runner.py`, `tools/sandbox/runtime.sh` | Enforced in code and tested. **Not signed off:** no recorded gVisor or Kata smoke run yet, and the `Sandbox sign-off:` line in `docs/runtime-escape-review.md` is `PENDING` |
| Work-directory scrubbing (symlinks out of the work dir, FIFOs, sockets, devices) | `runner.scrub_workdir` | Tested |
| Default-deny per-agent tool allow-lists and call caps | `agents/policy.py`, `mcp/fab/mcp_fab/policy.py`, `mcp/knowledge/mcp_knowledge/policy.py` | Tested. The MCP servers pin the agent identity (`WL_MCP_AGENT`) and ignore the agent named in a request |
| OPA as a second check on the EDA and fab MCP servers (an OPA error, timeout or non-boolean answer denies) | `mcp/eda/policy/eda.rego`, `mcp/fab/policy/fab.rego`, `mcp/eda/mcp_eda/opa.py`, `mcp/fab/mcp_fab/opa.py` | `opa test` and `opa eval` run on OPA 1.4.2; the in-cluster deployment is **not run** |
| MCP path guard: request paths must lie under `WL_MCP_PATH_ROOTS` (pen test PT-10) | `mcp/eda/mcp_eda/tools.py` | Tested. The check-then-copy race on a root that an attacker can write is a known residual: keep the roots read-only |
| Postgres row-level security, forced, with the non-owner `wl_app` role, on 16 tenant tables, plus a startup guard that refuses a superuser, `BYPASSRLS` or unforced-owner connection | `data/migrations`, `data/rls_guard.py` | Tested on a real Postgres 16. Tables such as `stage_run`, `artifact`, `ppa_metric`, `violation`, `agent_step`, `tool_call` and `eval_run` have no policies yet and are not granted to `wl_app` |
| ClickHouse per-tenant row policies | `fab_ingest/clickhouse_sink.py` | Passed against a real ClickHouse 25.8 server |
| Authentication and authorization: Keycloak token verification (RS256/ES256, issuer, audience, `typ` Bearer, `tenant_id`), role map, tenant match, OpenFGA check that fails closed | `data/authz.py`, `apps/api/auth.py` | Tested with stubs, and token verification against real Keycloak 26.0.7 and OpenFGA 1.8.4 binaries outside the cluster. Sign-in from Chromium passed outside the cluster (2026-12-21). **Not run** against the in-cluster stack |
| Hash-chained, HMAC-keyed audit log; shipping to Postgres and an Object Lock bucket; hourly anchors | `data/audit_log.py`, `data/audit_ship.py` | Tested against fakes and a throwaway Postgres 16. **Not run** against a real S3 or in a cluster. A decision that cannot be audited is refused (503) |
| Human approval gates: an agent cannot approve; `approver` role plus OpenFGA `can_approve`; decided once | `data/audit_events.py`, `apps/api/designs.py`, `tools/fab_pilot` | Tested with stubs. The once-only check is per API process; no separation-of-duties check against the submitter beyond the role split |
| Untrusted text fencing (`defang`, `safe_name`) before any prompt | `adapters/untrusted.py` | Tested. Impact of a bypass is prompt manipulation, not a permission change, because permissions are enforced in code |
| Secrets: none in prompts, logs or the sandbox; production OpenBao overlay | `infra/openbao`, `docs/ga/secrets.md` | Overlay written and checked statically. **Never applied, initialised or unsealed.** Dev secrets are in `secrets-dev.yaml` |
| Supply chain: Trivy (fs and images), Syft SBOM, cosign signing and attestation, image pinning | `.github/workflows/supply-chain.yml`, `tools/supplychain` | Workflow written and its gating properties tested. It runs in CI, but 19 third-party images are waived until 2027-01-31 (`tools/supplychain/image-waivers.txt`); `seaweedfs` and `litellm` were seen with CRITICAL findings. Only the `audit-ship` image is built and signed; no admission-time signature check |
| Air-gap bundle: pinned digests, out-of-band root hash, tamper detection (PT-05) | `tools/airgap` | Tested against fakes. **No bundle has been built**; digests are still `null` |
| Per-tenant namespace, network policy, quota, bucket, key paths | `tools/tenancy` | Unit tested. **Not applied to a cluster** |
| Disaster recovery: RTO 60 min, RPO 0 on node loss and 5 min on site loss | `infra/dr`, `docs/dr-runbook.md` | Manifests and drill tool written; **no drill has run** |
| Penetration test | [`docs/pentest-findings.md`](docs/pentest-findings.md), `docs/pentest-register.json` | Two internal code-level passes (see below). **No external engagement.** `make pentest-ga` fails until one is recorded |

### Penetration test history

Two internal passes (2026-12-08 and 2026-12-13) attacked the "must-try cases" of `docs/pentest-scope.md` directly against
the code. They produced 15 register entries: 6 High, 5 Medium, 2 Low, 2 Info (PT-01 to PT-13; PT-01b and PT-05b are
follow-ups). All are fixed and each has a regression test (`make pentest-retest` re-runs them). They are not an external
test: nothing ran against a deployed cluster, Keycloak, OpenFGA, OPA or a container runtime.

### Known open items

These are documented, not hidden. A report that repeats one of them is welcome if you can show more impact than we have
recorded.

- **Runtime escape review, findings 6 to 9** (`docs/runtime-escape-review.md`): `DockerRunner` talks to a root Docker
  daemon, so anything that can reach the socket is root-equivalent on the host; side channels (SMT, shared caches) cross
  every runtime boundary except dedicated hardware; runtime and kernel patch levels are not pinned or checked; there is
  no per-run disk quota from `docker run` flags alone.
- **Fab tables inside one MCP process** are not tenant-scoped: run one fab MCP process per tenant until they are.
- **Audit log tail truncation** beyond the last anchor is detectable only through the hourly `audit-anchor` job, which has
  not run on a cluster.
- **The analog corner gate** reads results from a simulator run whose nonce is visible to the netlist while it runs. Lint,
  tamper checks and a second barrier are in place; a bypass that prints every metric with the right nonce and exits early
  is not caught (`docs/phase-4-checklist.md`).
- **OpenBao** Kubernetes auth roles, ExternalSecret objects, the Raft snapshot job and auto-unseal are not written;
  `tenant-apply` still uses the dev root token.
- **API**: one shared database connection and one transaction at a time; the layout renderer runs KLayout per request with
  no cache; any `git:<owner>/<repo>` at a pinned revision is accepted as a design source (no allow-list yet).
- **Supply chain**: GitHub Actions are pinned by tag, not by commit SHA; `--ignore-unfixed` lets unfixed HIGH findings
  through; third-party images are scanned but not signature-verified at admission.

## Hardening checklist for anyone running waferloop

waferloop does not ship a hardened production deployment yet. If you run it anywhere that holds more than one tenant's data
or any real data, at least:

1. Set `WAFERLOOP_TENANCY=multi` and `WAFERLOOP_SANDBOX_RUNTIME=runsc` (or `kata`) on every worker that starts tool
   containers, and register that runtime with the Docker daemon.
2. Run each EDA and fab MCP server with `WL_MCP_AGENT` pinned, `WL_OPA_URL` set and `WL_OPA_REQUIRED=1`. Set
   `WL_MCP_PATH_ROOTS` on the EDA server to a read-only directory of inputs. Run one fab MCP process per tenant.
3. Connect the API to Postgres as `wl_app` (`WL_APP_PG_URL`), never as a superuser or the table owner; the API refuses to
   start on a connection that bypasses row-level security.
4. Set `WL_AUDIT_PATH`, `WL_AUDIT_HMAC_KEY` and `WL_AUDIT_REQUIRED=1`, ship the log (`audit-ship`, `audit-anchor`,
   `audit-verify`), and treat a failed `audit-verify` as a security incident. Do not rotate or truncate the log until you
   understand it.
5. Set `WL_OIDC_ISSUER`, `WL_OIDC_AUDIENCE` and the `WL_OPENFGA_*` ids on the API; without an issuer every tenant endpoint
   answers 503. Set `WL_METRICS_TOKEN` so `/metrics` needs a bearer token.
6. Never apply `infra/k3s/secrets-dev.yaml`, the dev Keycloak realm, or the in-memory dev OpenBao to a cluster that is not
   the local k3d one (the `make` targets refuse any other kubectl context).
7. Pin and record the host kernel, Docker and runtime versions, and keep them patched.
8. Verify a signed image before you deploy it: [`docs/ga/supply-chain.md`](docs/ga/supply-chain.md).

## Handling secrets and data in this repository

- No real credential belongs in the repository. `.env` files are ignored by git. If you find a secret, report it as above
  and treat it as compromised.
- `infra/k3s/secrets-dev.yaml` holds throwaway development values, excluded from the Trivy secret scan on purpose.
- Do not attach customer, partner or personal data to an issue, a pull request or a report. Use synthetic data (the
  simulator in `services/fab-ingest/fab_ingest/sim.py` and the partner-shaped generators in the tests produce it).
- Generated layout files (`*.gds`, `*.oas`) and run directories are git-ignored; do not force-add them.

## Related documents

- [`docs/threat-model.md`](docs/threat-model.md): untrusted inputs and controls
- [`docs/sandbox-policy.md`](docs/sandbox-policy.md) and [`docs/runtime-escape-review.md`](docs/runtime-escape-review.md)
- [`docs/pentest-scope.md`](docs/pentest-scope.md), [`docs/pentest-findings.md`](docs/pentest-findings.md)
- [`docs/ga/`](docs/ga/README.md): install, secrets, supply chain and operations (written, not yet exercised)
- [`docs/dr-runbook.md`](docs/dr-runbook.md) and [`docs/airgap-install.md`](docs/airgap-install.md)
- [`CONTRIBUTING.md`](CONTRIBUTING.md) for the rules that keep these controls in place when code changes
