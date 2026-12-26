# Changelog

All notable changes to waferloop are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/spec/v2.0.0.html).

**No release has been made.** `pyproject.toml` carries `0.0.1` as a placeholder. Everything below is `Unreleased`, grouped by the phase it belongs to. Dates come from the phase checklists and review documents; an entry without a date has none recorded there. For what is measured and what is not, the phase checklists and the README status table are the source of truth, not this file: many of the items below were built and tested against fakes, stubs or stand-ins, and say so in their checklist.

## [Unreleased]

### Added

#### Core files (2026-12-16)
- `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SUPPORT.md`, this changelog, and issue and pull request templates.

#### P0 Foundation
- Monorepo, CI, pre-commit hooks and ADR 001 (2026-11-26). LiteLLM gateway manifest, config and client. Eval harness            skeleton. Schema v0 for Postgres and ClickHouse, and the Kafka topic list.
- `FlowBackend` and `StageResult` contract (`adapters/contract.py`); `OpenBackend` with `synthesize` and `place_route` and a    flow driver that chains them (`make flow-run`, `make flow-repro` for a run-twice reproducibility check).
- Five pinned eval blocks and flow configs for `ibex`, `uart_tx`, `fifo_sync` and `alu32` (`make flow-<block>`).
- Multi-PDK tool image definition (SKY130, GF180MCU, IHP SG13G2; pins in `images/tools.lock.env`), `make image`,                `make image-digest`, `make baseline`.
- Sandbox policy v1, enforced in `adapters/open/runner.py`, with real-container smoke (`make sandbox-smoke`) and a recorder     for gVisor and Kata runs (`make sandbox-record`, `make sandbox-signoff-check`); runtime escape desk review.

#### P1 Design MVP
- PDK table, `lint` (Verilator), `simulate`, synthesis with `slang` front end and dont-use cells; "clean" is derived from       tool metrics only. Latch maps for ibex on SKY130 and IHP (2026-12-11).
- Agents: spec (human approval gate), RTL (lint gate), testbench (simulation gate, optional coverage and mutation gates),       flow-tuner (bounded sweep), planner, reviewer. LangGraph design graph. Per-agent tool policy with call caps.
- Suites: `p1_rtl_to_gds` (20 blocks x 3 PDKs, gate 0.70 per PDK), `p1_spec_to_rtl` (6 cases), `rtl_to_gds_smoke` (5            blocks), `rtl_to_gds_100` (80 more blocks), `verilogeval` (156) and `rtllm` (50) at pinned revisions (2026-12-11).
- Temporal workflow wrapper (one workflow per block and PDK), standards retrieval for the spec agent, LLM cost metering.

#### P2 Verify and signoff
- `make image-signoff-smoke` (`tools/signoff_smoke.py`, shared scripts in `adapters/open/signoff_scripts.py`): real-image       DRC/extract/LVS/STA check with controls, required by `eval-p2` and `eval-p2-fixer`; signoff stages reject incomplete tool     output.
- `p2_verify_signoff` suite (6 signoff, 11 coverage, 16 formal cases), `make eval-p2` and `make eval-p2-fixer`, and a           recorder that writes "unmeasured" rather than a guess.

#### P3 Fab plane
- Ingestion with typed records, SECS/GEM over HSMS (with TLS tunnel and per-tool data dictionaries), a simulated line with      fault injection, SPC (Western Electric, Nelson, CUSUM), FDC (PCA T2/Q), wafer-map classifiers (random forest, CNN), a         SimPy digital twin, excursion, yield and SOP copilots, read-only MCP servers for fab and knowledge, a Qdrant SOP retriever    with a refusal gate, a ClickHouse sink with row policies, Dagster assets, and the fab eval gates in CI.
- Migrations 0002 to 0004: `track_event.chamber`, row-level security on the fab child tables, forced RLS and the `wl_app`       role, and `data/rls_guard.py`.
- SECOM run (2026-12-11): AUC Q 0.545 and T2 0.513, close to chance. FDC now also reports a robust exceedance score (AUC        0.631 on the same split, gated at 0.58); `FdcModel.capped_` flags a moot `var_explained`. Live ClickHouse 25.8 row-policy     test passed.
- HSMS collector reconnect: a dropped tool session is replaced and S1F17/S2F33/S2F35/S2F37 are repeated                         (`HsmsCollector(reconnect=True)`), found by `fab_ingest/test_hsms_independent.py` running against                             `fab_ingest/hsms_peer.py`, an independent raw-socket E37/E5 tool peer. Not a real tool or vendor simulator: that run is       still open.
- `HsmsCollector.stop()` no longer hangs on a dead peer.

#### P4 Analog and mixed
- LDO block (netlist, generated schematic, scripted layout), a 45-corner simulation gate that fails closed, a surrogate gate    in CI, OpenRAM integration, `make analog-gate-sky130`, `make analog-signoff` and `make sram-signoff`.
- Real SKY130 gate on ngspice 42: 45 of 45 corners pass, on the host and through the sandboxed `DockerRunner` on a stand-in     image (2026-12-01). Phase-margin gate (re-run 2026-12-08).

#### P5 Hardening and GA
- Cluster-run preparation for the P5 exit (nothing here has run on a cluster): `make p5-deploy` and `make p5-prove` with        evidence logs; end-to-end audit probe (write, ship, anchor, verify) in `infra/k3s/smoke.sh`; kube-state-metrics and audit     alerts (`AuditShipStale`, `AuditAnchorStale`, `AuditVerifyStale`, `AuditJobMetricsMissing`) with `promtool` unit tests;       `infra-apply` keeps tenant S3 identities.
- OPA policies for the EDA and fab MCP servers; hash-chained audit log with shipping to Postgres and an Object Lock bucket,     hourly anchors and verification (migration 0005); approval and data-access audit events; Keycloak and OpenFGA                 authorization (`data/authz.py`); Avro schemas and Apicurio registry client.
- Air-gap bundle tooling and manifest; SLO definitions, Prometheus rules and metrics; DR targets, CloudNativePG and off-site    copy manifests, and a restore-drill tool; per-tenant provisioning and an isolation proof (`tools/tenancy`); production        OpenBao overlay; supply-chain workflow (Trivy, Syft, cosign); GA documentation in `docs/ga/`; pen test scope and register.
- OpenBao production overlay completed on paper (nothing has run on a cluster): transit auto-unseal, Kubernetes auth roles      (`tools/openbao/bootstrap.py`, `make openbao-bootstrap`, `make openbao-tenant`), ExternalSecrets for every platform Secret    (`infra/openbao/external-secrets`), Raft snapshot CronJob with off-site copy and the `OpenBaoSnapshotStale` alert,            per-tenant SecretStore. Fixed literal `$(HOSTNAME)` in the Raft addresses.
- Pen test engagement package (`docs/pentest-engagement.md`), `make pentest-ready`, and a stricter `make pentest-ga`. No       tester has been engaged.
- Migration 0006: row-level security on `design`, `design_version`, `flow_run` and `approval` (16 forced tables in total).
- Migration 0007: `wl_app` can write the agent step log and LangGraph checkpoints, which failed with "permission denied";
  `agent_step` and the three checkpoint tables are under forced row-level security (20 tables). `pg_checkpointer` no longer
  calls `setup()`.

#### P6 Fab pilot
- Read-only partner intake, pilot run, human confirmation gate with a named engineer, and persistence under RLS
  (`make fab-pilot`), tested on partner-shaped CSVs generated from the simulator.

#### P7 API and UI
- FastAPI gateway with Keycloak and OpenFGA on tenant routes, design, approval and fab endpoints, security headers and a        token-protected `/metrics`; Next.js static-export UI with PDK and checklist overview, PKCE sign-in, design runs,              approvals, a KLayout-backed layout viewer and a Surfer waveform viewer (the fab endpoints have no UI panel yet);
  `make api-p95`.

#### Runs and fixes after 2026-12-16
- SECOM diagnosis (2026-12-18): the robust exceedance score is the only change that helped; T2/Q stay near chance.
- Local logical restore drill passed on PostgreSQL 16.16 (2026-12-21). Not a cluster, failover or PITR drill.
- Sign-in and a PicoRV32 design run against live Keycloak, OpenFGA and Temporal outside the cluster (2026-12-21); no EDA
  result, as there was no Docker.
- Layout viewer run in Chromium (2026-12-22); Surfer itself has not run. API p95 measured: non-layout routes meet 500 ms,
  layout routes do not under load.
- Fixed: `WL_KLAYOUT_PYTHON=1` no longer requires a `klayout` executable (2026-12-22).
- CI: `sandbox-gvisor` installs gVisor from the release tarball; `trivy-action` is pinned by commit; Trivy image waivers
  added, expiring 2027-01-31 (they accept the risk and fix nothing).

### Changed
- `LICENSE`: expanded into a full proprietary license. Sections 1 to 5 keep their numbers and wording (section 2(b)'s           reverse-engineering exception and section 3's naming of secsgem are unchanged, because counsel review is pending on them);    added a definition of "Written Agreement", clauses on confidentiality, ownership and feedback, security research, your        data, export, termination, governing law and general terms, and a no-warranty note about generated designs and model          output.
- `README.md`: rewritten to match the repository (CI jobs, case counts, migrations 0001 to 0006, API and UI, security state,    pen test status, layout) and reorganized with a table of contents, a command reference, a configuration table and a           documentation index. Corrected the claim that secsgem is the only copyleft Python dependency.
- `THIRD_PARTY_NOTICES.md`: now lists the tools, libraries, services, models and PDKs the repository names, with licenses,      and records the LGPL-3.0 `psycopg` dependency and the other weak-copyleft Python packages.
- `pyproject.toml`: description no longer says "open-source" (the project is proprietary); added license, authors and readme    metadata.

### Fixed
- P5: `tools/tenancy/live.py` ran nothing (no `__main__` guard) and exited 0 on a failed proof, so `make tenant-apply` and      `make tenant-prove` could not have proved anything; its test fake polled forever (the test process was killed);               `infra/openbao/test_openbao.py` was committed under `policies/` and broke collection in `make supply-check`;                  `make infra-apply` dropped tenant S3 identities.
- Defects found only by running real tools for the first time: `sby` verdict parsing and `abc pdr` trace conversion,            Verilator coverage output, Netgen mismatch classes (P2); `pm_deg` never produced under ngspice 42, `parse_mag` returning      after one line, SKY130 `m=` and `w` handling, LVS property errors counted as a match (P4); an `mcp_fab` policy module         committed under the wrong path, and syntax errors that stopped three modules and the PPA sweep from importing (P5, PT-09,     PT-13).

### Security
- Two internal code-level penetration test passes (2026-12-08 and 2026-12-13) found and fixed 15 register entries (6 High, 5    Medium, 2 Low, 2 Info), each with a regression test; see `docs/pentest-findings.md`. Highlights: the sandbox argv check       became an allow-list (PT-01); token verification no longer fails open on an unset issuer and rejects ID and refresh tokens    (PT-02); the audit log gained an HMAC chain and refuses symlinks (PT-04); the air-gap bundle needs an out-of-band root        hash (PT-05); the EDA MCP server only copies host paths under `WL_MCP_PATH_ROOTS` (PT-10); prompt fences are defanged         everywhere (PT-07).
- No external penetration test has run. Open runtime-escape findings 6 to 9 remain (`docs/runtime-escape-review.md`).
