# waferloop

Multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU, IHP SG13G2), plus fab-operations
copilots (SPC, FDC, yield, excursions). Self-hostable and air-gappable. Proprietary ([license](#license)).

> **Pre-release (`0.0.1`).** Nothing is deployed and no phase exit criterion is met. The pinned tool image has not been
> built, so no result that depends on real EDA runs on that image exists yet. Most of the platform is built and tested
> against fakes, stubs and simulated data. [Status](#status) says exactly what ran, on what, and what did not.

## Contents

- [Charter](#charter)
- [Status](#status)
- [Architecture](#architecture)
- [Phases and exit criteria](#phases-and-exit-criteria)
- [Tool adapter contract](#tool-adapter-contract)
- [Agent catalog](#agent-catalog)
- [API and web UI](#api-and-web-ui)
- [Data model](#data-model)
- [Tool inventory](#tool-inventory)
- [Evaluation](#evaluation)
- [Security and compliance](#security-and-compliance)
- [DevOps and SRE targets](#devops-and-sre-targets)
- [Risks](#risks)
- [License hygiene](#license-hygiene)
- [Quickstart](#quickstart)
- [Start to finish](#start-to-finish)
- [Configuration](#configuration)
- [Layout](#layout)
- [Documentation index](#documentation-index)
- [Project files](#project-files)
- [License](#license)
- [Process](#process)

## Charter

- **Goal:** a multi-agent platform that takes a chip spec to verified GDSII on open PDKs, and gives fab teams yield, SPC
  and excursion copilots.
- **Process nodes:** SKY130 (130nm), GF180MCU (180nm), IHP SG13G2 (130nm SiGe BiCMOS).
- **Non-goals:** advanced-node signoff (NDA PDKs and commercial signoff only), autonomous equipment control, tapeout
  guarantee without human signoff.
- **Principles:** tools verify, the LLM proposes; every artifact reproducible from (inputs, tool versions, config hash);
  humans approve irreversible actions; hard tenant isolation; OSI-licensed components only; self-hostable and air-gappable.

## Status

The pinned tool image (`make image`) has not been built yet, so no phase exit criterion that depends on real EDA results is
met. Unit tests and eval gates use fakes or simulated data: they prove the plumbing and the gate arithmetic, not
performance. Nothing is deployed anywhere, and there has been no release.

What has run against something real, as far as the checklists record:

- the P4 LDO 45-corner gate on real ngspice 42 with the SKY130 models, on the host and through the sandboxed `DockerRunner`
  (on a stand-in image, not the pinned one)
- the P2 stages once on real SymbiYosys, Verilator and Netgen outside the image
- Postgres 16 tests (row-level security, audit shipping, pilot persistence, excursion routes), a ClickHouse 25.8 row-policy
  test, token verification against real Keycloak 26.0.7 and OpenFGA 1.8.4 binaries (outside the cluster), OPA 1.4.2 policy
  tests, and a SECOM run (PCA T2/Q near chance; the robust exceedance score reaches AUC 0.63, see the P3 checklist)
- real tool containers on plain `runc` in the sandbox smoke; two internal code-level penetration-test passes

What has **not** run: the pinned image, the 20-block x 3-PDK suite, the spec-to-RTL benchmark with a model, the gVisor/Kata
smoke and sign-off, anything in a cluster beyond the dev manifests, a disaster-recovery drill on a cluster, a clean supply-chain run, an
air-gap bundle build, an external penetration test, the web UI against the cluster, and any real partner data.

| Phase | State | Details |
|---|---|---|
| P0 Foundation | In progress: pinned image build, PicoRV32 baseline, a real k3s cluster run and the gVisor/Kata sandbox sign-off are pending | `docs/phase-0-checklist.md`, `docs/baseline.md`, `docs/runtime-escape-review.md` |
| P1 Design MVP | Code and tests in, plus the 20-block x 3-PDK suite and a 6-case spec-to-RTL benchmark; neither has run (they need the image, and the gateway for the LLM pass). Temporal wrapper, standards RAG and the optional Postgres step log and checkpointer are built, not exercised on the image | `docs/phase-1-checklist.md` |
| P2 Verify and signoff | Code, tests and eval gates in (6 signoff, 11 coverage and 16 formal cases); stages run once on real sby/Verilator/Netgen outside the image; exit criteria not met, nothing run on the real image | `docs/phase-2-checklist.md` |
| P3 Fab plane | Implemented against simulated data, including HSMS ingest and forced row-level security; SECOM run (T2/Q near chance, exceedance score AUC 0.63, see checklist); WM-811K run, SOP threshold calibration and a real-tool run are still open; live ClickHouse test passed | `docs/phase-3-checklist.md` |
| P4 Analog | Block: LDO (chosen; the exit needs one block); bandgap out of scope. LDO passes the 45-corner gate on real SKY130 models, on the host and through the sandboxed `DockerRunner` (on a stand-in image, not the pinned one); the LDO has a scripted layout that is DRC/LVS-clean on dev tools, and `make analog-signoff` chains gate, layout, DRC and LVS, but it has not run on the pinned image, so exit not met | `docs/phase-4-checklist.md` |
| P5 Hardening and GA | Building blocks in and tested against stubs (OPA on the EDA and fab MCP servers, audit log, RBAC, Avro/Apicurio, air-gap bundle, SLO rules, DR drill tool and DR manifests, tenant provisioning); production OpenBao overlay and GA docs written but never run; supply-chain scan runs in CI with time-limited image waivers; two internal pen-test passes (15 findings, all fixed), no external test; nothing deployed, local logical restore drill only, exit not met | `docs/phase-5-checklist.md`, `docs/threat-model.md`, `docs/sandbox-policy.md`, `docs/pentest-findings.md` |
| P6 Fab pilot | Path built and tested on simulator-generated partner-shaped CSVs; no real partner, exit not met | `docs/phase-6-checklist.md` |
| P7 API and UI | Status API, Keycloak OIDC + OpenFGA on the tenant endpoints, design and approval endpoints for the human gates, fab endpoints (excursions with the human decision, SPC charts, SOP copilot), layout and waveform viewer endpoints, and the Next.js UI (sign-in with PKCE, design runs, approvals, viewers) are in, tested with stubs; the excursion routes also run against a real Postgres. The UI has no fab panel, sign-in and a design run passed against live Keycloak, OpenFGA and Temporal outside the cluster (no EDA result, no Docker); layout viewer run in Chromium, Surfer itself not run; API p95 target not met on layout routes; exit not met | `docs/phase-7-checklist.md` |

The checklists in `docs/` are the source of truth: a box is ticked only when a run is recorded, and `apps/api` reads them to
report progress (`GET /v1/checklists`).

## Architecture

This is the target architecture from the blueprint. What exists today is under [Status](#status) and [Layout](#layout).
Built but not yet run for real: the Keycloak/OpenFGA/OPA/Apicurio stack (manifests in `infra/k3s/identity.yaml` are
validated offline; the API calls Keycloak and OpenFGA, run live only outside the cluster), the Next.js UI (static export, run in a browser only outside the cluster),
and the production OpenBao overlay. Not built: Kafka, ClickHouse, Loki, Tempo, Argo and Kueue in the dev cluster.

```
 +---------------------------------------------------------------------------------+
 | L6  API / UI     Next.js + TypeScript | CLI | OpenAPI | KLayout / Surfer viewers|
 +---------------------------------------+-----------------------------------------+
                                         |
 +---------------------------------------v------------------------------------------+
 | L3  Domain services   design | flow | verify | fab-ingest | fab-analytics        |
 |                       FastAPI, gRPC, Dagster pipelines                           |
 +---------------------------------------+------------------------------------------+
                                         | durable workflows (Temporal)
 +---------------------------------------v------------------------------------------+
 | L4  Agent layer      LangGraph graphs  |  OPA policy  |  memory (Postgres/Qdrant)|
 |                                                                                  |
 |   Design plane:  Planner -> Spec -> RTL -> Testbench || Formal -> Flow-tuner     |
 |                  -> Signoff-fixer -> Reviewer -> [human approval]                |
 |   Fab plane:     Fab-analyst | Yield-copilot | SOP-copilot                       |
 +------------------+-----------------------------------------------+---------------+
                    | MCP tool calls (eda / fab / knowledge)        | LLM calls
 +------------------v-------------------------+   +-----------------v---------------+
 | Adapter layer: FlowBackend contract        |   | L5  Model layer                 |
 |   OpenBackend + log parsers                |   |   LiteLLM gateway               |
 |   (agents never see raw commands)          |   |   vLLM / SGLang serving         |
 +------------------+-------------------------+   |   embeddings + rerank           |
                    |                             +---------------------------------+
 +------------------v--------------------------------------------------------------+
 | L2  Tool runtime   sandboxed containers (gVisor/Firecracker), no egress,        |
 |                    Argo Workflows DAGs, job queue, artifact capture             |
 |   Yosys | LibreLane/OpenROAD | OpenSTA | Magic | KLayout | Netgen | Verilator   |
 |   SymbiYosys | Xschem | ngspice                                                 |
 +------------------+--------------------------------------------------------------+
                    | artifacts (GDS, reports, logs)        | metrics, events
 +------------------v---------------------------------------v-------------------------+
 | L1  Data    S3 store | PostgreSQL (RLS) | ClickHouse | Kafka | Qdrant | OpenLineage|
 +------------------+-----------------------------------------------------------------+
                    |
 +------------------v---------------------------------------------------------------+
 | L0  Infra   Kubernetes (k3s dev) | Cilium | Kueue | SeaweedFS/Ceph | OpenBao     |
 +----------------------------------------------------------------------------------+

 Cross-cutting: Keycloak + OpenFGA (authN/Z) | OpenTelemetry, Prometheus, Loki, Tempo,
                Grafana, Langfuse (observability) | cosign, Trivy, Syft (supply chain) | audit log
```

### Request path

```
 UI/API
   |
   v
 design service --> Temporal workflow --> LangGraph agent graph --> MCP tool call
                                                                        |
                                                                        v
                                                                     adapter
                                                                        |
                                                                        v
                                                          sandboxed tool container
                                                                        |
                                    artifacts -> S3, metrics -> Postgres/ClickHouse
                                                                        |
                                                                        v
                                         agent reads structured result (StageResult)
                                                                        |
                                                                        v
                                              reviewer gate --> human approval (if required)
```

### Design-plane orchestration

```
 [1] Spec accepted (human gate)
        |
 [2] RTL agent drafts --> lint + elaboration gate
        |
 [3] Testbench  ||  Formal      (failures loop back to RTL agent, max 5 loops)
        |
 [4] Synthesis --> Flow-tuner sweeps config under a budget
        |
 [5] P&R --> STA --> DRC --> LVS      (Signoff-fixer loops, max N, then escalate)
        |
 [6] Reviewer gate --> human approval --> release bundle
                                          (GDS, reports, tool SBOM, run manifest)
```

The target is one Temporal activity per step, with retries, timeouts and idempotency keys. Today
`services/design/design_wf` runs one workflow per (block, PDK) with one heartbeating activity per node of the design graph
(`agents/graphs/design_flow.py`); the workflow id is the idempotency key. Graph state lives in the LangGraph checkpointer:
when the request carries a `tenant_id` and `WL_APP_PG_URL` is set, the worker checkpoints to Postgres and writes one
`agent_step` row per node (`agents/graphs/persist.py`, under row-level security); otherwise state stays in worker memory.
That path is tested but has not run against a cluster. Tool output is treated as untrusted text.

### Layers and open-source picks

| Layer | Responsibility | Picks |
|---|---|---|
| L0 Infra | Compute, network, storage, secrets | Kubernetes (k3s dev), Cilium, Kueue, Slurm (HPC option), Ceph or SeaweedFS, OpenBao, cert-manager |
| L1 Data | OLTP, analytics, streams, objects, vectors, lineage | PostgreSQL, ClickHouse, Kafka, S3 API store, Qdrant or pgvector, DVC or lakeFS, OpenLineage |
| L2 Tool runtime | Sandboxed EDA execution, queue, artifact capture | gVisor or Firecracker containers, Argo Workflows, Temporal, no network egress |
| L3 Domain services | Design, flow, verification, fab ingest, SPC, FDC, yield | FastAPI, gRPC, Dagster |
| L4 Agent layer | Planner, specialists, reviewer, memory, policies | LangGraph, MCP servers over L2/L3, OPA |
| L5 Model layer | Gateway, serving, fine-tuning, embeddings, rerank | vLLM or SGLang, LiteLLM, Qwen3-Coder, DeepSeek, gpt-oss, bge-m3, bge-reranker, Axolotl or Unsloth |
| L6 API/UI | Web app, CLI, API, waveform and layout viewers | Next.js, TypeScript, KLayout web embed or GDS tiles, Surfer, OpenAPI |
| Cross-cutting | AuthN/Z, observability, audit, billing | Keycloak, OpenFGA, OpenTelemetry, Prometheus, Loki, Tempo, Grafana, Langfuse, cosign, Trivy, Syft |

## Phases and exit criteria

| Phase | Window | Scope | Exit criteria |
|---|---|---|---|
| P0 Foundation | Wk 0-4 | Monorepo, CI, K8s dev cluster, model gateway, eval harness skeleton, schema v0 | CI green, one flow run reproducible end to end by hand |
| P1 Design MVP | M1-4 | RTL to GDS on SKY130/GF180/IHP via LibreLane; agents: spec, RTL, testbench, flow-tuner | 20 benchmark blocks: >=70% reach DRC/LVS-clean GDS with no human edits |
| P2 Verify and signoff | M4-7 | Formal, coverage closure, STA/DRC/LVS fixer, PPA sweeps | Coverage and formal agents beat baseline; fixer closes >=50% of DRC/LVS violations unaided |
| P3 Fab plane | M5-10 (parallel) | Ingestion, SPC, FDC, wafer-map classifier, digital twin, copilots | Public datasets (SECOM, WM-811K) plus simulated SECS/GEM line demo |
| P4 Analog and mixed | M8-11 | Xschem/ngspice flows, OpenRAM, layout assist | One analog block through sim and DRC/LVS (chosen block: LDO; bandgap out of scope, one block meets the exit) |
| P5 Hardening and GA | M10-14 | Multi-tenant, RBAC, audit, air-gap bundle, SLOs, docs | Pen test closed, DR drill passed, air-gapped install in under 1 day |
| P6 Fab pilot | M12+ | Real fab or lab partner, read-only first | Partner data ingested, one excursion root-caused with human confirmation |
| P7 API and UI | M12+ | Authenticated API and web UI over the design and fab planes | An authenticated user starts a design run and watches it from the browser |

## Tool adapter contract

Every EDA tool sits behind one interface (`adapters/contract.py`). Agents never see raw commands, and customers can swap in
other backends later.

```python
class StageResult(BaseModel):
    status: str  # ok | fail | error
    exit_code: int
    artifacts: dict[str, str]  # kind -> s3 uri
    metrics: dict[str, float]
    violations: list[dict]
    log_uri: str
    tool_version: str


class FlowBackend(Protocol):
    def lint(self, rtl: list[str], top: str, cfg: dict) -> StageResult: ...
    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult: ...
    def place_route(self, netlist: str, cfg: dict) -> StageResult: ...
    def sta(self, db: str, cfg: dict) -> StageResult: ...
    def drc(self, gds: str, cfg: dict) -> StageResult: ...
    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult: ...
    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult: ...
    def formal(self, rtl: list[str], props: str, cfg: dict) -> StageResult: ...
```

`OpenBackend` wraps Yosys, LibreLane/OpenROAD, OpenSTA, Magic, KLayout, Netgen, Verilator and SymbiYosys. The MCP server
exposes each method as a tool with a JSON schema. Log parsers turn tool output into `violations` and `metrics`; an
unrecognized log is `error`, never a pass. `AnalogBackend` (same file) adds `spice`, `xschem_netlist` and `openram` for the
analog plane; `adapters/open/analog.py` implements it with ngspice, Xschem and OpenRAM. Every tool runs through the
sandboxed runner (`adapters/open/runner.py`, policy in `docs/sandbox-policy.md`).

## Agent catalog

| Agent | Output | Guardrail | Built in |
|---|---|---|---|
| Planner | Plan and sub-goals | Cannot run tools directly | `agents/planner` (no tools; picks verify gates and clamped bounds, `to_verify_plan` maps it to the graph's `VerifyPlan`) |
| Spec | Structured spec (YAML): ports, protocols, PPA targets | Human sign-off on spec | `agents/spec` |
| RTL | RTL plus lint-clean report | Must pass lint and elaborate before handoff | `agents/rtl`, `services/design/rtl_fix` |
| Testbench | Tests, coverage report | Coverage and mutation score thresholds | `agents/testbench`, `services/verify/wl_verify/coverage.py` |
| Formal | Proof or counterexample | Proof results are never overridden by the LLM | `services/verify/wl_verify/formal.py` |
| Flow-tuner | Best config and PPA table | Bounded sweep budget and cost cap | `agents/flow_tuner` |
| Signoff-fixer | Patched config or ECO | Max N iterations, then escalate to human | `services/verify/wl_verify/signoff_fix.py` |
| Analog assist | Netlist, sim corners, layout hints | Sim corners must pass before layout | `services/analog/analog_flow` (corner gate and deterministic layout hints, no LLM) |
| Reviewer | Approve or reject with reasons | Cannot approve without green tool results | `agents/reviewer` (deterministic tool-evidence check first; an optional model can only add concerns, never approve; no tools) |
| Fab-analyst | Ranked root-cause hypotheses with evidence | Read-only; cites queries and data | `agents/fab_agents`, `services/fab-analytics` |
| Yield-copilot | Yield loss attribution | Reports uncertainty | `agents/fab_agents`, `services/fab-analytics` |
| SOP-copilot | Answer with citations | Refuses if no source found | `agents/fab_agents`, `services/fab-analytics` |

`agents/graphs/design_flow.py` sequences the spec, RTL, testbench and flow-tuner agents, and ends in the reviewer gate when
given a `Reviewer` (opt-in; a rejection stops the run with `review_rejected`, an approval is still only a recommendation to
the human release gate). The planner runs before the graph: `PlannerAgent.draft(spec)` then `to_verify_plan(...)`; nothing
calls it automatically yet. The coverage, formal, signoff-fix and PPA-sweep loops live in `services/verify`; the design
graph runs them as gates when given a `VerifyPlan` (opt-in; without one the graph is unchanged), and `eval/p2.py` still
drives them directly for the P2 gates. The testbench coverage and mutation gates are opt-in (off by default).

Tool access is default-deny per agent: `agents/policy.py` (`ALLOWED_TOOLS`, `DEFAULT_CAPS`) lists what each agent may call
and how often, and the MCP servers enforce it, one server per agent (`WL_MCP_AGENT`), with OPA as a second check.

Memory: short-term in LangGraph state (checkpointed to Postgres when `WL_APP_PG_URL` is set, see above); long-term per
tenant in Qdrant. Never shared across tenants. Today only the SOP index follows the per-tenant rule (one Qdrant collection
per tenant); no agent writes long-term memory yet.

## API and web UI

`apps/api` is the FastAPI gateway (`make api`); `apps/web` is a Next.js static export that the API serves 
(`make web-build`).
Tenant endpoints verify a Keycloak access token (issuer, audience, signature, expiry, `tenant_id`), check that the role
grants the permission and that the token's tenant is the path's tenant, and, on project routes, ask OpenFGA for the
resource-level check. Every decision goes to the audit log when `WL_AUDIT_PATH` is set. Responses carry fixed texts only:
no exception message, claim or deny reason reaches the caller. Without `WL_OIDC_ISSUER` every tenant endpoint answers 503
(fail closed).
Fab data is tenant-wide, so the fab routes have no OpenFGA project check; they read Postgres through the `wl_app` connection
and answer 503 without `WL_APP_PG_URL`. Interactive docs are at `/docs`.

| Endpoint | Auth | What it does |
|---|---|---|
| `GET /healthz`, `GET /v1/pdks`, `GET /v1/checklists[/{phase}]`, `GET /v1/auth/config`, `GET /v1/viewers` | none | health, the PDK table, phase checklist progress, the UI's sign-in settings, which viewers this server offers |
| `GET /metrics` | bearer token when `WL_METRICS_TOKEN` is set | Prometheus metrics |
| `GET /v1/me` | token | the caller's identity and permissions |
| `GET /v1/tenants/{t}/projects/{p}` | token, `design:read`, `can_view` | access check for a project (there is no project store yet) |
| `GET /v1/tenants/{t}/audit` | token, `audit:read` | recent audit records for the tenant |
| `POST /v1/tenants/{t}/projects/{p}/designs` | token, `design:run`, `can_edit` | start a design run (202, run id) |
| `GET .../designs/{run}`, `.../artifacts`, `.../artifacts/{path}` | token, `design:read`, `can_view` | run status, artifact list, one artifact |
| `GET .../designs/{run}/approvals` | token, `design:read`, `can_view` | the recorded human decisions |
| `POST .../designs/{run}/approvals/{gate}` | token, `release:approve`, `can_approve` | decide a human gate (`spec` or `release`); decided once, an agent cannot approve |
| `GET .../designs/{run}/layout/info`, `.../layout/render` | token, `design:read`, `can_view` | GDS layout info and a PNG render (KLayout in a separate process) |
| `GET /v1/tenants/{t}/excursions[/{id}]` | token, `fab:read` | excursion list (no root cause) and detail with ranked hypotheses |
| `POST /v1/tenants/{t}/excursions/{id}/decision` | token, `excursion:confirm` | the human gate: confirm one hypothesis or reject all |
| `GET /v1/tenants/{t}/spc/charts` | token, `fab:read` | stored chart limits |
| `POST /v1/tenants/{t}/spc/evaluate` | token, `fab:analyze` | limits from a baseline, rule hits, CUSUM |
| `POST /v1/tenants/{t}/sop/ask` | token, `fab:read` | SOP copilot answer with citations, or a refusal (503 unless `WL_SOP_EMBEDDER` is set) |

The UI (`apps/web`) shows the PDK table and checklist progress, signs a user in with PKCE, lists and starts design runs,
shows and decides approvals, and views layouts (KLayout tiles) and waveforms (Surfer, unpacked by `make surfer-fetch`). It
has no fab panel yet. The Overview works without sign-in; the rest needs a configured Keycloak. Layout renders are not
cached and the API holds one shared database connection (see `docs/phase-7-checklist.md` for the open items). The UI has run in Chromium on one machine,
not on k3d. `make api-p95` measures the API against the `api_latency` SLO.

## Data model

PostgreSQL schema v0 is `data/schema_v0.sql`. Alembic migrations (`data/migrations/versions/`) apply it:

| Migration | Change |
|---|---|
| 0001 | schema v0, row-level security on `project` and `agent_run` |
| 0002 | `track_event.chamber` |
| 0003 | row-level security on the fab child tables |
| 0004 | forced row-level security on the 12 tables so far, and the non-owner `wl_app` role |
| 0005 | `audit_event` (shipped audit records) |
| 0006 | row-level security on `design`, `design_version`, `flow_run` and `approval` |
| 0007 | row-level security and `wl_app` access for `agent_step` and the LangGraph checkpoint tables |

- **Design plane:** `tenant`, `project`, `design`, `design_version`, `flow_run`, `stage_run`, `artifact`, `ppa_metric`,
  `violation`
- **Agent plane:** `agent_run`, `agent_step`, `tool_call`, `approval`, `eval_run`
- **Fab plane:** `fab`, `equipment`, `process_step`, `lot`, `wafer`, `track_event`, `measurement`, `spc_chart`, `excursion`,
  `wafer_map`
- **ClickHouse** (`data/clickhouse_v0.sql`): `sensor_trace(equipment_id, chamber, param, ts, value, tenant_id)`, ordered by
  (equipment_id, param, ts), partitioned by month. Per-tenant row policies come from the DDL that
  `services/fab-ingest/fab_ingest/clickhouse_sink.py` emits.
- **Kafka** (`data/kafka_topics.yaml`): six topics, including `metrology.results`, `agent.events` and `flow.events`. All
  have an Avro schema generated from a pydantic model in `services/fab-ingest/fab_ingest/events.py` and are published with
  `AvroKafkaSink` (Confluent wire format, Apicurio, BACKWARD compatibility); there is no JSON sink. Tested against stubs;
  not run against a live Kafka or Apicurio.
- **Isolation:** Postgres row-level security is enforced on 20 tables: `project`, `agent_run`, the ten fab-plane tables
  (`fab` and its children) and `design`, `design_version`, `flow_run`, `approval`, `agent_step` and the three checkpoint       tables, via migrations 0001, 0003, 0006 and 0007. Migration 0004 forces it, so even the table owner is subject to the        policies, and creates the non-owner `wl_app` role. `data/rls_guard.py` refuses a superuser, BYPASSRLS or unforced-owner      connection. The other tables (`stage_run`, `artifact`, `ppa_metric`, `violation`, `tool_call`, `eval_run`) have no           policies yet and are not granted to `wl_app`. The guard runs in `tools/fab_pilot/persist.connect` and at `apps/api`          startup when `WL_APP_PG_URL` is set (the API refuses to start on a connection that bypasses RLS).

## Tool inventory

Candidate inventory. The image definition (`images/tools-sky130.Dockerfile`, not built yet) installs Yosys, OpenROAD,
OpenSTA, Magic, KLayout, Netgen and Verilator from LibreLane 3.0.17's Nix closure, SymbiYosys with Boolector, Z3 and Yices,
ngspice, Xschem and OpenRAM, plus the SKY130, GF180MCU and IHP SG13G2 PDKs. KLayout runs inside LibreLane's own signoff
steps and, in a separate process, for the layout viewer.

| Plane | Stage | Tools |
|---|---|---|
| Design | Language / front end | Verible, slang, sv2v, Surelog/UHDM, Chisel, Amaranth, CIRCT |
| Design | Simulation | Verilator, Icarus Verilog, GHDL, cocotb, pytest, Surfer |
| Design | Formal | SymbiYosys, Yosys-SMTBMC, Boolector/Bitwuzla, Z3, ABC |
| Design | Synthesis | Yosys, ABC, yosys-slang |
| Design | Physical flow | LibreLane over OpenROAD (floorplan, place, CTS, route) |
| Design | Timing and power | OpenSTA, OpenRCX |
| Design | Layout and signoff | Magic, KLayout, Netgen, gdstk, gdsfactory |
| Design | Analog | Xschem, ngspice, Xyce, OpenRAM |
| Design | IP and SoC | Ibex, CVA6, Rocket/Chipyard, PicoRV32, OpenTitan blocks, Caravel |
| Design | PDKs | open_pdks, SKY130, GF180MCU, IHP-Open-PDK |
| Design | DFT | Fault, Yosys scan insertion |
| Fab | Equipment I/O | secsgem, open62541, Mosquitto or EMQX, Node-RED |
| Fab | Pipelines and quality | Dagster, Great Expectations, Evidently |
| Fab | SPC and FDC | numpy, scipy, statsmodels, pandas or polars, ruptures, PyOD, Western Electric/Nelson rules |
| Fab | ML | PyTorch, scikit-learn, XGBoost/LightGBM, timm, MLflow, KServe or BentoML |
| Fab | Scheduling and twin | SimPy, salabim, OR-Tools, Pyomo |
| Fab | Dashboards / knowledge | Grafana, Superset; SOP/recipe/FMEA into Qdrant via Docling or unstructured |

Licenses of the tools, libraries, services and models the repository names are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Evaluation

- **Suites:** VerilogEval, RTLLM, own RTL-to-GDS set (20 blocks, growing to 100), formal-property set, DRC/LVS fix set,
  wafer-map classification (WM-811K), SECOM FDC, synthetic excursion injection.
- **Metrics:** pass@k for RTL, flow success rate, DRC/LVS-clean rate, PPA vs reference, cost per clean block, iterations to
  close, hallucinated-claim rate, latency.
- **In the repo today:**

  | Suite | Size | Run with |
  |---|---|---|
  | `rtl_to_gds_smoke` | 5 blocks, SKY130 | `make eval` |
  | `p1_rtl_to_gds` | 20 blocks x 3 PDKs, gate 0.70 per PDK | `make eval-p1` (`WL_GATEWAY_URL` for the LLM pass) |
  | `p1_spec_to_rtl` | 6 cases | `make eval-spec` |
  | `p2_verify_signoff` | 6 signoff, 11 coverage and 16 formal cases | `make eval-p2` (`ARGS=--llm` for the gateway
  proposers), `make eval-p2-fixer` |
  | fab eval | synthetic wafer maps, excursion injection, optional SECOM and WM-811K files | `make fab-eval` |
  | `verilogeval`, `rtllm` | 156 and 50 cases, fetched at pinned revisions | `make eval-hdl` (`ARGS=--golden` scores the
  datasets' own RTL) |
  | `rtl_to_gds_100` | the P1 20 plus 80 more blocks | `make eval-100` |

  No model or P&R run has been recorded for `verilogeval`, `rtllm` and `rtl_to_gds_100`.
- **Gates:** every model, prompt or tool-version change runs the suite in CI; regressions over threshold block merge. Today
  CI runs the suites as `--dry-run` plus the synthetic fab gates; the real runs need the tool image (and the gateway for LLM
  passes). A run that cannot measure a metric writes "unmeasured", never a guess.
- **Model selection:** measured pass rate and cost decide routing; fine-tune small models for narrow tasks once there are
  5-10k verified examples (recipe in `models/finetune/`).

## Security and compliance

Read [`SECURITY.md`](SECURITY.md) for how to report a vulnerability, the scope, a control-by-control table of what is
verified and what is not, and the hardening checklist for anyone running waferloop.

- **Isolation:** namespace and network policy per tenant, Postgres RLS, per-tenant buckets and vector collections, separate
  encryption keys.
- **Sandbox:** tool containers run non-root, read-only root filesystem, no network, all capabilities dropped, no new
  privileges, CPU/memory/pid/time limits, one container per run (`docs/sandbox-policy.md`).
- **Identity:** Keycloak (OIDC), OpenFGA for resource permissions, OPA for agent policy (which agent may call which tool,
  spend caps, approval-required actions).
- **Prompt injection:** RTL comments, logs, PDFs and datasheets are untrusted; fence them (`adapters/untrusted.py`), never
  let them alter system prompts or tool permissions, require approval for side effects.
- **Secrets:** OpenBao; none in prompts or logs.
- **Supply chain:** pinned tool images, Syft SBOMs, Trivy scans, cosign signatures, reproducible builds.
- **Audit:** immutable log of agent steps, tool calls, approvals and data access.
- **IP protection:** customer RTL and process data never leave their deployment; the air-gapped bundle includes models,
  images and docs. See `docs/threat-model.md`.

**Enforced in code and tested today:** sandbox policy validation in `adapters/open/runner.py` (a command that fails it never
runs; `WAFERLOOP_TENANCY=multi` refuses plain runc); default-deny per-agent tool allowlists and call caps
(`agents/policy.py`, enforced by the EDA and fab MCP servers, one server per agent via `WL_MCP_AGENT`); OPA as a second check on both servers (an error or timeout denies); an MCP path guard (`WL_MCP_PATH_ROOTS`); forced Postgres RLS on 20 tables with the non-owner `wl_app` role and a startup guard; ClickHouse per-tenant row policies; mutual TLS around HSMS; `make licence-check` and the secsgem LGPL boundary.

**Built and tested against stubs, fakes or throwaway servers only, not deployed or run for real:** Keycloak realm and token
verification, OpenFGA model and checks (`data/authz.py`, `infra/auth/`), the hash-chained audit log (`data/audit_log.py`;
shipped to Postgres and an object-lock bucket with scheduled anchors by `data/audit_ship.py`), the air-gap bundle
(`tools/airgap/`), SLO rules (`infra/slo/`), the DR restore drill (`tools/dr/`), per-tenant namespace, network policy,
quota, bucket, S3 identity and key-path rendering (`tools/tenancy/`), the production OpenBao overlay (`infra/openbao/`), the
supply-chain workflow (`.github/workflows/supply-chain.yml`, `tools/supplychain/`), and the GA docs (`docs/ga/`).

**Penetration testing:** two internal code-level passes (2026-12-08 and 2026-12-13) produced 15 register entries (6 High,
5 Medium, 2 Low, 2 Info), all fixed with regression tests (`make pentest-retest`). There has been no external engagement,
so the P5 exit criterion "pen test closed" is not met (`make pentest-ga` fails until one is recorded). Open items, including
runtime-escape findings 6 to 9, are listed in `SECURITY.md`. See `docs/phase-5-checklist.md`.

## DevOps and SRE targets

- **Environments:** local (kind or k3d), dev, staging, prod, air-gap bundle.
- **CI/CD:** lint, type check, unit, integration (testcontainers), tool-image build and scan, eval suite, deploy via Argo CD
  (GitOps).
- **Tool images:** one pinned image per tool family; PDK installs cached.
- **SLOs:** API p95 under 500 ms, workflow start under 30 s, flow success rate tracked per PDK, 99.5% control-plane
  availability (`infra/slo/slos.yaml`, rules and alerts in `infra/slo/`).
- **Capacity:** CPU-heavy P&R on Kueue batch pools; GPUs only for vLLM and training; KEDA autoscaling.
- **DR:** Postgres HA on CloudNativePG with PITR, off-site S3 copy, quarterly restore drill. Targets: RTO 60 min, RPO 5 min
  (0 on node loss), objects 15 min (`infra/dr/targets.json`); manifests in `infra/dr`, not deployed (`docs/dr-runbook.md`).
- **Today:** `.github/workflows/ci.yml` defines six jobs: `python` (ruff, pytest, suite dry runs, fab eval), `web`
  (typecheck, static export, unit tests), `sandbox-smoke` (real containers on runc), `infra` (manifest validation),
  `k3s-cluster` (a real k3d cluster) and `sandbox-gvisor` (runsc). `.github/workflows/supply-chain.yml` adds Trivy, Syft
  and cosign (`scan` and `image` jobs). The checklists record no run of the cluster or gVisor jobs yet; the supply-chain scan has run (see `tools/supplychain/image-waivers.txt`). The
  only environment is the local k3d dev cluster in `infra/k3s`.

## Risks

| Risk | Mitigation |
|---|---|
| Open PDK scale limits (mature nodes only) | Target mature-node, analog, power, MEMS, education and startup segments; keep the adapter interface clean |
| LLM hallucinated RTL or fixes | Tool-verified gates, reviewer cannot override tool failures, loop caps |
| Open models trail frontier on long-horizon tasks | Task decomposition, tight tool schemas, fine-tuning on verified runs, continuous eval |
| Tool version drift breaks flows | Pinned images, manifest per run, canary eval on upgrades |
| No real fab data early | Public datasets, simulators, P6 design-partner pilot |
| Compute cost of sweeps | Budget caps per run, cache, early stopping, batch queues |
| Prompt injection via RTL, logs, docs | Untrusted-data handling, OPA policy, approval gates |
| Single points of expertise | Documentation, pairing, ADRs |

## License hygiene

- Several core tools are copyleft (OpenSTA, Netgen, KLayout, Xschem, Xyce: GPL; Grafana: AGPL). Run them as separate
  processes or containers; never link them into proprietary code. Have counsel confirm before distributing any bundle.
- secsgem (LGPL-2.1+) is the one copyleft Python dependency that waferloop code imports by design: optional `secs` extra,
  imported only in `services/fab-ingest/fab_ingest/hsms.py`, checked by `make licence-check`. Counsel sign-off is still
  pending (`docs/legal/secsgem-lgpl.md`).
- It is **not** the only weak-copyleft Python package. `psycopg` (LGPL-3.0-only) is a dependency of the `data`, `flow` and
  `audit` extras and is installed in the `audit-ship` image, which is in the air-gap manifest; `certifi`, `tqdm`,
  `meteorjson` and, for development, `hypothesis` and `pathspec` are MPL-2.0. `make licence-check` does not gate them yet.
  PyTorch's default Linux wheels also pull NVIDIA's proprietary CUDA packages (CI uses the CPU wheel). Details and open
  items are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- Check each model's license and acceptable-use terms before redistributing in an air-gap bundle (the bundle build refuses a
  model without a recorded review).
- Check PDK licenses (SKY130, GF180MCU and IHP are open, but read each one).
- Track every dependency in an SBOM and gate CI on a license allowlist.

## Quickstart

Python 3.12 or newer (Node 22 or newer for the web UI only).

    make install                 # pip install -e ".[all]"
    make lint test               # ruff, then pytest
    make ci                      # lint, test, licence check, air-gap manifest check, smoke eval dry run, fab eval, analog
                                 # surrogate gate

`make install` pulls every extra, PyTorch included. To avoid the CUDA build, install the CPU wheel first:                   `pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu`. The analog tests need `ngspice` on `PATH`. Tests that need a tool, server or network skip themselves when it is missing: run `pytest -rs` to see what was skipped.

`make eval` runs the smoke suite for real, so it needs Docker and the tool image like the targets below.
`make licence-check REQUIRE_SIGNOFF=1` is the release-pipeline variant (fails while counsel sign-off is pending).

CI (`.github/workflows/ci.yml`) runs its own steps rather than `make ci`. The dry runs it uses:

    python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml --dry-run
    python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run
    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --dry-run
    python -m eval.spec_bench --suite eval/suites/p1_spec_to_rtl.yaml --dry-run

### Make targets

`make` has about 70 targets; these are the ones you will use. Targets marked *image* need Docker and the pinned tool image.

| Group | Targets |
|---|---|
| Setup and quality | `install`, `lint`, `test`, `ci`, `licence-check` |
| Tool image and flows | `image-digest`, `image`, `baseline` (*image*); `flow-run`, `flow-repro` (run the flow twice and compare), `flow-<block>` (`ibex`, `uart_tx`, `fifo_sync`, `alu32`), `flow-all`; `ibex-slang-check` (*image*) |
| Evals | `eval` (smoke), `eval-p1` (`WL_GATEWAY_URL` for the LLM pass), `eval-100`, `eval-hdl`, `eval-spec`, `eval-p2` (`ARGS=--llm` adds the gateway proposers), `eval-p2-fixer` (fixer closure only) |
| Analog | `analog-gate` (surrogate, runs in CI), `analog-gate-sky130`, `analog-signoff`, `sram-sky130`, `sram-signoff` (*image*) |
| Fab plane | `fab-demo`, `fab-demo-hsms`, `fab-eval`, `fab-pilot`, `fab-real`, `sop-calibrate`, `bgem3-live`, `hsms-live`, `fab-copilots-live` |
| Sandbox | `sandbox-smoke` (set `WL_SMOKE_IMAGE` to any pulled image with `sh` and coreutils; CI uses `ubuntu:24.04`), `sandbox-record RUNTIME=...`, `sandbox-signoff-check` |
| Dev cluster (needs k3d and kubectl) | `cluster-up`, `cluster-down`, `infra-apply`, `infra-status`, `infra-smoke`, `db-migrate`, `audit-image`, `infra-verify-token`; `infra-validate` and `dr-validate` are offline (`infra/k3s/README.md`) |
| Multi-tenant and DR | `tenant-render`, `tenant-apply`, `tenant-prove`, `dr-drill` |
| API and UI | `api`, `web-install`, `web-build`, `web-test`, `api-p95`, `surfer-fetch` |
| Release and supply chain | `supply-check`, `sbom`, `image-scan`, `openbao-policy`, `airgap-check`, `airgap-pin`, `airgap-release-check`, `airgap-save`, `airgap-build`, `airgap-verify`, `airgap-install`, `pentest-retest`, `pentest-check`, `pentest-ga` |

The cluster targets refuse any kubectl context other than the local k3d one. `airgap-release-check`, `pentest-ga`,
`licence-check REQUIRE_SIGNOFF=1` and `sandbox-signoff-check` are release gates that fail today by design.

### Web UI and API

    make web-install && make web-build     # Next.js static export into apps/web/out
    make web-test                          # unit tests of the PKCE and viewport helpers
    make api                               # uvicorn on :8000, serves /v1/*, /docs and the UI

Set the variables in [Configuration](#configuration) for tenant endpoints; without `WL_OIDC_ISSUER` they answer 503.

### Fab plane

`make fab-demo`, `make fab-demo-hsms`, `make fab-eval`. The partner pilot (read-only on the partner export):

    make fab-pilot ARGS="analyze --data DIR --tenant-id UUID --agreement-ref DA-ID --baseline-vetted-by NAME --tz ZONE --columns map.json"
    make fab-pilot ARGS="confirm --file excursion.json --user NAME --rank N"

`confirm` prints a `PILOT-DECISION {...}` line (hypothesis, p-adjusted, who confirmed, who vetted the baseline, agreement
id, input hashes); paste it into `docs/phase-6-checklist.md`. `--persist` (both commands) needs `WL_APP_PG_URL`. Tested on
a live throwaway Postgres (`tools/fab_pilot/test_persist_live.py`; set `WL_PG_URL` to a superuser URL or install the
Postgres 16 server binaries).

## Start to finish

The order to take a fresh checkout to every phase exit criterion. Steps build on each other, so go top to bottom. The
commands were checked against the Makefile and config files, but **most of this path has never been run end to end**, so
expect to fix things as you go. Tick a box in `docs/phase-N-checklist.md` only for a run you recorded.

| Step | What | Phase | Needs |
|---|---|---|---|
| [0](#step-0-get-what-you-need) | Get what you need | all | hosts, accounts, people |
| [1](#step-1-local-setup) | Local setup | P0 | Python, ngspice, Node |
| [2](#step-2-tool-image-and-first-flow) | Tool image and first flow | P0 | Docker |
| [3](#step-3-model-gateway) | Model gateway | P0 | model server |
| [4](#step-4-design-benchmarks) | Design benchmarks | P1 | steps 2, 3 |
| [5](#step-5-verify-and-signoff) | Verify and signoff | P2 | steps 2, 3 |
| [6](#step-6-fab-plane) | Fab plane | P3 | datasets, bge-m3 |
| [7](#step-7-analog) | Analog | P4 | step 2 |
| [8](#step-8-dev-cluster-and-web-ui) | Dev cluster and web UI | P0, P7 | step 2, k3d |
| [9](#step-9-hardening-and-ga) | Hardening and GA | P5 | step 8, external tester |
| [10](#step-10-fab-pilot) | Fab pilot | P6 | a partner |
| [11](#step-11-finish) | Finish | all | |

Start the long lead-time items on day one, since they depend on other people: the external penetration tester, legal
review (`secsgem`, model licenses, partner data agreement) and a pilot partner.

### Step 0: get what you need

- A Linux host with Docker, about 4 cores and 12 GB RAM for the EDA flows, run as a **non-root** user (the sandbox
  refuses root).
- Python 3.12+, Node 22+, `ngspice`, `git`, `curl`, `k3d`, `kubectl`, `kubeconform`.
- An OpenAI-compatible model server (vLLM, SGLang or Ollama) serving the model named in `models/litellm-config.yaml`.
  The 30B default needs a GPU.
- Network access to Docker Hub, nixos.org, GitHub releases (PDKs), Hugging Face (bge-m3) and Kaggle (WM-811K).

### Step 1: local setup

    python -m venv .venv && . .venv/bin/activate
    pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # skips the CUDA build
    make install
    make ci

**Done when:** `make ci` passes, and CI is green on your repository.

### Step 2: tool image and first flow

    make image-digest            # must print the digest pinned in images/tools.lock.env
    make image
    make image-verify
    make sandbox-smoke WL_SMOKE_IMAGE=ubuntu:24.04
    make image-signoff-smoke     # real Magic, Netgen and OpenSTA on known-good and known-bad inputs
    make baseline                # PicoRV32 to GDS, writes docs/baseline.json and docs/baseline.md
    make flow-repro              # same flow twice; flow_repro.json must show repro.identical: true
    make ibex-slang-check
    make flow-all

For the sandbox sign-off, install gVisor or Kata, run `make sandbox-record RUNTIME=runsc`, have a reviewer add the
`Sandbox sign-off:` line to `docs/runtime-escape-review.md`, then run `make sandbox-signoff-check`.

**Done when:** the baseline is recorded and `flow-repro` exits 0. Record in `docs/phase-0-checklist.md`.

### Step 3: model gateway

The evals and agents call a LiteLLM gateway. The easiest one is in the dev cluster (`make cluster-up audit-image api-image infra-apply`,
see step 8). Before applying, set `VLLM_BASE_URL` in `infra/k3s/secrets-dev.yaml` to your model server.

    kubectl -n wl-workflow port-forward svc/litellm 4000:4000       # separate terminal
    export WL_GATEWAY_URL=http://localhost:4000
    export WL_GATEWAY_KEY=sk-waferloop-dev                          # dev cluster only

The default `VLLM_BASE_URL` uses host port 8000, which `make api` also uses. If both run on one machine, serve the model
on another port (for example 8001) and change the secret to match.

**Done when:** `make fab-copilots-live ARGS=--require-llm` passes. Paste its `COPILOTS-LIVE` line in
`docs/phase-3-checklist.md`.

### Step 4: design benchmarks

    make eval-p1                 # 20 blocks x 3 PDKs, without and with the model
    make eval-spec
    make eval-hdl ARGS=--golden  # score the reference RTL first
    make eval-hdl                # first model run; set thresholds from it
    make eval-100                # 300 runs

**Done when:** every PDK has at least 70% of the 20 blocks DRC/LVS-clean with no human edits (the table in
`docs/baseline.md`). `eval-p1` lists failures by cause: fix the config, tuner ladder or RTL fixer, never the threshold.

### Step 5: verify and signoff

    make eval-p2-fixer           # fixer closure only, no model needed
    make eval-p2 ARGS=--llm      # adds the coverage and formal criteria

At least 3 signoff cases must start with violations. If fewer do, retune `core_util` and `target_density_pct` in
`signoff_cases`; do not lower `min_dirty_signoff_cases`.

**Done when:** the fixer closes at least 50% of DRC/LVS violations, the coverage and formal agents beat the baseline,
and no stage ends as `tool_error`. The result is written into `docs/phase-2-checklist.md`.

### Step 6: fab plane

    make fab-demo
    make fab-demo-hsms
    make fab-eval
    make fab-real ARGS="--download-secom --wm811k-pkl /path/LSWMD.pkl --calibrate"
    WL_BGEM3_MODEL=BAAI/bge-m3 make bgem3-live
    make sop-calibrate SOP_DIR=eval/sop_calibration/sops QUESTIONS=eval/sop_calibration/questions.jsonl MODEL=BAAI/bge-m3

`LSWMD.pkl` is a manual Kaggle download. Loading a pickle can run code, so convert it in a throwaway environment.
With a real tool or vendor simulator, also run `make hsms-live` (needs `WL_HSMS_LIVE_ENDPOINT` and `WL_HSMS_LIVE_DICT`).
Get counsel sign-off (`docs/legal/secsgem-lgpl.md`) before shipping `secsgem`.

**Done when:** SECOM, WM-811K and the simulated line demo are all recorded in `docs/phase-3-checklist.md`.

### Step 7: analog

    make analog-gate-sky130      # 45 corners on the pinned image
    make analog-signoff          # gate, layout, DRC, LVS in one run
    make sram-signoff            # SRAM macro, not required for the exit

**Done when:** `make analog-signoff` exits 0 and `analog_signoff.json` shows `exit_criterion_met: true`. Record in
`docs/phase-4-checklist.md`.

### Step 8: dev cluster and web UI

Needs Docker, k3d and kubectl. To install the pinned k3d and kubectl (Linux, as root or with `BIN=` set):

    tools/cluster/install_tools.sh

    make cluster-up audit-image api-image
    pip install -e ".[cluster]"    # host packages for the next line; not needed after make install
    make infra-apply db-migrate infra-smoke infra-verify-token
    make web-install web-build web-test

To sign in and run a design from the host:

1. Add `127.0.0.1 keycloak.wl-identity` to `/etc/hosts`.
2. Port-forward, one terminal each:

       kubectl -n wl-identity port-forward svc/keycloak 8080:8080
       kubectl -n wl-identity port-forward svc/openfga 18081:8080
       kubectl -n wl-workflow port-forward svc/temporal 7233:7233
       kubectl -n wl-data port-forward svc/postgres 5432:5432

3. In both the worker and the API terminals:

       export WL_OIDC_ISSUER=http://keycloak.wl-identity:8080/realms/waferloop
       export WL_OPENFGA_URL=http://localhost:18081
       export WL_OPENFGA_STORE_ID=$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.store_id}')
       export WL_OPENFGA_MODEL_ID=$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.model_id}')
       export WL_APP_PG_URL=postgresql://wl_app:wl-app-dev@localhost:5432/waferloop
       export WL_AUDIT_PATH=$PWD/build/audit.jsonl
       export WL_AUDIT_HMAC_KEY=<one random value, the same in both>
       export WAFERLOOP_WORK_ROOT=$PWD/work

4. Run `mkdir -p build work`, then `make worker` and `make api`. Open `http://localhost:8000` and sign in as
   `dev-engineer` / `waferloop-dev` (project `demo`).
5. Viewers: install KLayout (or set `WL_KLAYOUT_PYTHON=1` with the `klayout` pip module), and run
   `make surfer-fetch SURFER_URL=<zip> SURFER_SHA256=<digest>` with `WL_SURFER_DIR=$PWD/build/surfer`.
6. Latency: `make api-p95` (set `WL_API_TOKEN` to include signed-in routes).

The dev realm has only an engineer. To try release approval or excursion decisions, add a user with the `approver` role
in Keycloak and the matching OpenFGA tuple.

**Done when:** a signed-in user starts a design run from the browser and watches it finish with a real GDS. Record in
`docs/phase-7-checklist.md`.

### Step 9: hardening and GA

| Item | Commands | Done when |
|---|---|---|
| Deploy and tenant isolation | `make p5-deploy` then `make p5-prove` | both logs in `build/p5/` end with PASSED |
| Disaster recovery | `make dr-apply DR_CONTEXT=...`, `make dr-drill SRC_DSN=... ADMIN_DSN=...` | restore, failover and point-in-time drills pass (`docs/dr-runbook.md`) |
| Secrets | `make openbao-bootstrap` (`docs/ga/secrets.md`) | production OpenBao is unsealed and no dev secret is left |
| Supply chain | `make supply-check`, run `supply-chain.yml` | the workflow passes |
| Air-gap | `airgap-pin`, `airgap-save`, `airgap-build`, `airgap-install` (`docs/airgap-install.md`) | a clean install is timed at under 1 day |
| Pen test | `make pentest-retest`, `make pentest-ready RENDERED=...`, `make pentest-ga` | an external test is closed and `pentest-ga` passes |

Before `airgap-save`, record a license review and revision for each model in `infra/airgap/manifest.yaml`.

### Step 10: fab pilot

Sign the data agreement, get a read-only export, and have a partner engineer vet the baseline window. Then:

    make fab-pilot ARGS="analyze --data DIR --tenant-id UUID --agreement-ref DA-ID --baseline-vetted-by NAME --tz ZONE --columns map.json"
    make fab-pilot ARGS="confirm --file excursion.json --user NAME --rank N"

**Done when:** one excursion is confirmed by the partner. Paste the `PILOT-DECISION` line in
`docs/phase-6-checklist.md`.

### Step 11: finish

    make ci
    make licence-check REQUIRE_SIGNOFF=1
    make airgap-release-check
    make sandbox-signoff-check
    make pentest-ga

**Finished when:** all five pass, every phase exit criterion has a recorded run, and [Status](#status) is updated from
the checklists.

### Work that still needs code

Running the steps above does not cover these:

- Design runs started from the API or UI do not use the planner, reviewer, coverage, formal, signoff fixer or PPA sweep.
- The web UI has no screens for excursions, SPC charts or the SOP copilot.
- No design worker is deployed in the cluster, so runs submitted to the in-cluster API stay queued.
- OpenFGA permissions are not written when users or projects are created.
- Kafka, ClickHouse, Loki, Tempo, Argo and Kueue are not in the dev cluster.
- There is no OPC UA or MQTT ingestion, OR-Tools dispatch, cocotb, Verible, DFT, or long-term design-agent memory.

## Configuration

waferloop is configured through environment variables only. Unset security settings fail closed.

| Variable | Used by | Meaning |
|---|---|---|
| `WAFERLOOP_TENANCY` | sandbox runner | `multi` refuses plain `runc` and needs a strong runtime |
| `WAFERLOOP_SANDBOX_RUNTIME` | sandbox runner | Docker runtime for tool containers: `runsc`, `kata`, `kata-runtime` or `runc` |
| `WAFERLOOP_TOOLS_IMAGE` | sandbox runner | tool image to run (default: the pinned tag) |
| `WAFERLOOP_WORK_ROOT` | evals, API | root of per-run work directories; the API reads artifacts from `$WAFERLOOP_WORK_ROOT/<run_id>/` |
| `WL_GATEWAY_URL`, `WL_GATEWAY_KEY`, `WL_GATEWAY_MODEL` | evals, agents | LiteLLM gateway for LLM passes (model default `wl-coder`); unset means no LLM |
| `WL_MCP_AGENT` | MCP servers | the one agent identity a server serves; a request cannot choose another |
| `WL_MCP_PATH_ROOTS` | EDA MCP server | directories host paths in a request must lie under; keep them read-only |
| `WL_OPA_URL`, `WL_OPA_REQUIRED` | MCP servers | OPA address; `1` makes OPA mandatory (an error denies) |
| `WL_KNOWLEDGE_DIR`, `WL_STANDARDS_DIR` | knowledge MCP, spec agent | the SOP/FMEA markdown corpus and the standards excerpts you supply; nothing is bundled |
| `WL_OIDC_ISSUER`, `WL_OIDC_AUDIENCE` | API | token issuer (required) and audience (default `waferloop-api`) |
| `WL_OIDC_JWKS_URL`, `WL_OIDC_BROWSER_URL`, `WL_OIDC_WEB_CLIENT_ID` | API, UI | key set location, the realm URL the browser reaches, the UI's public PKCE client (default `waferloop-web`) |
| `WL_OPENFGA_URL`, `WL_OPENFGA_STORE_ID`, `WL_OPENFGA_MODEL_ID` | API | OpenFGA; unset means every resource-level check is denied |
| `WL_APP_PG_URL` | API, workers, pilot | Postgres connection as `wl_app`; the guard rejects a connection that bypasses RLS |
| `WL_AUDIT_PATH`, `WL_AUDIT_HMAC_KEY`, `WL_AUDIT_REQUIRED` | API, MCP servers | audit log file, chain key, and whether an unauditable action is refused |
| `WL_AUDIT_PG_URL`, `WL_AUDIT_S3_BUCKET`, `WL_AUDIT_S3_ENDPOINT`, `WL_AUDIT_S3_PREFIX`, `WL_AUDIT_RETENTION_DAYS`, `WL_AUDIT_ALLOW_UNKEYED` | audit shipper | sinks and retention (no default), and an explicit opt-out of the chain key |
| `WL_METRICS_TOKEN`, `WL_METRICS_PORT` | API, design worker | bearer token for `/metrics`; port for a process with no HTTP server |
| `WL_TEMPORAL_ADDR`, `WL_TEMPORAL_NAMESPACE` | API, design worker | Temporal frontend and namespace (default `localhost:7233`, `waferloop`) |
| `WL_KLAYOUT_BIN`, `WL_KLAYOUT_PYTHON`, `WL_SURFER_DIR`, `WL_VIEWER_MAX_GDS_MB` | API viewers | KLayout binary (default `klayout`; routes answer 503 without it), `1` = render with the `klayout` pip module instead (no application; about 0.2 s a render against 1.4 s or more for `klayout -b` to start), unpacked Surfer build, GDS size limit |
| `WL_SOP_EMBEDDER`, `WL_SOP_EMBEDDER_MODEL`, `WL_SOP_CALIBRATION_FILE`, `WL_QDRANT_URL` | SOP copilot | `bge-m3` or `hash` (a lexical smoke baseline); unset means the route answers 503. The model (default `BAAI/bge-m3`) must match the one that ingested the SOPs; without a calibration file the refusal threshold is uncalibrated (`make sop-calibrate`); Qdrant address |
| `WL_PG_URL`, `WL_CH_LIVE_URL`, `WL_SMOKE_IMAGE`, `WL_BGEM3_MODEL`, `WL_HSMS_LIVE_ENDPOINT` | tests | opt-in live tests; see `CONTRIBUTING.md` |

Never set `WL_AUDIT_ALLOW_UNKEYED` or reuse the development secrets (`infra/k3s/secrets-dev.yaml`) outside a local cluster.

## Layout

```
LICENSE, README.md, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, SUPPORT.md, CHANGELOG.md, THIRD_PARTY_NOTICES.md,                         Makefile, pyproject.toml
.github/            CI and supply-chain workflows, issue forms, pull request template
apps/api            FastAPI gateway: status, auth, design, approval, fab and viewer endpoints (`make api`)
apps/web            Next.js UI, static export served by the API (`make web-build`)
services/           design (Temporal wrapper, RTL fix loop, gateway client), verify (signoff fixer, coverage, formal, PPA
                    sweep), fab-ingest, fab-analytics, analog (corner gate, SRAM, layout hints, gate-to-DRC/LVS signoff
                    chain), viewer (KLayout renderer); the RTL-to-GDS flow driver lives in `adapters/open/flow.py`
agents/             spec, rtl, testbench, flow_tuner, planner, reviewer, fab_agents, graphs (LangGraph, persistence),
                    policy.py
mcp/                MCP servers: eda, fab, knowledge (read-only cited retrieval), each with its OPA policy
adapters/           FlowBackend and AnalogBackend contracts, manifest, untrusted-text fencing, open/ (backend, sandboxed
                    runner, PDK table, log parsers)
eval/               harness, P1 baseline, spec-to-RTL bench, P2 and fab eval, SOP calibration, suites and cases
data/               schema_v0.sql, clickhouse_v0.sql, kafka_topics.yaml, Alembic migrations, RLS guard, authz, audit log
infra/              k3s (dev cluster manifests), auth (Keycloak realm, OpenFGA model), openbao (production overlay), dr,
                    slo, airgap (bundle manifest)
images/             tool container Dockerfile, pinned tool versions, audit-ship image, Magic smoke script
docs/               ADR 001, phase checklists (P0-P7), baseline, threat model, sandbox policy, runtime escape review,
                    pen test scope, findings and register, DR and air-gap runbooks, ga/, legal/, standards/
tools/              flows (per-block configs), baseline, analog (LDO netlist, schematic and scripted layout; surrogate),
                    fab_demo, fab_pilot, fab_real, sandbox smoke, airgap, tenancy, supplychain, pentest, obs, dr, viewers,
                    openbao, licence gate
models/             LiteLLM gateway config, vLLM serving manifest (serving/, GPU node, not in the default dev cluster),
                    Axolotl LoRA recipe (finetune/)
```

## Documentation index

| Topic | Where |
|---|---|
| What works today, per phase | `docs/phase-0-checklist.md` to `docs/phase-7-checklist.md` |
| Decisions | `docs/adr/001-stack-decisions.md` |
| Threat model and sandbox | `docs/threat-model.md`, `docs/sandbox-policy.md`, `docs/runtime-escape-review.md` |
| Penetration test | `docs/pentest-scope.md`, `docs/pentest-findings.md`, `docs/pentest-register.json` |
| Install, operate, secrets, supply chain (written, not yet exercised) | `docs/ga/` (`install.md`, `operations.md`, `secrets.md`, `supply-chain.md`) |
| Air-gapped install and disaster recovery | `docs/airgap-install.md`, `docs/dr-runbook.md` |
| Dev cluster | `infra/k3s/README.md` |
| Baseline flow results (not yet measured) | `docs/baseline.md` |
| Licensing questions | `docs/legal/` (secsgem LGPL notes, partner data agreement), `THIRD_PARTY_NOTICES.md` |
| Standards corpus rules | `docs/standards/README.md` |

## Project files

| File | Purpose |
|---|---|
| [`LICENSE`](LICENSE) | the proprietary license and its terms |
| [`SECURITY.md`](SECURITY.md) | reporting a vulnerability, scope, what is verified, hardening checklist |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | setup, workflow, and the rules that protect the safety properties |
| [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) | expected behavior and how to report a problem |
| [`SUPPORT.md`](SUPPORT.md) | where to ask for help and what to include |
| [`CHANGELOG.md`](CHANGELOG.md) | notable changes by phase (nothing released yet) |
| [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) | third-party components, their licenses and open items |

## License

waferloop is proprietary, closed-source software. Copyright (c) 2026 Naveen Badiger. All rights reserved. See
[`LICENSE`](LICENSE); no use, copying or distribution is permitted without a written agreement. For licensing inquiries:
badigernaveen2@gmail.com.

Third-party tools and libraries keep their own licenses (see [License hygiene](#license-hygiene) and
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)). Copyleft tools (OpenSTA, Netgen, KLayout, Xschem, Xyce: GPL; Grafana:
AGPL) must stay separate processes or containers and never be linked into waferloop code. Have counsel review before
shipping any customer bundle.

## Process

Trunk-based development with short-lived branches; an ADR for every cross-cutting decision (`docs/adr/`); RFC for new agents
or schema changes; weekly eval report; release train every two weeks with semantic versioning and a public changelog
([`CHANGELOG.md`](CHANGELOG.md)). See [`CONTRIBUTING.md`](CONTRIBUTING.md).
