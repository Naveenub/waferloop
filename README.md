# waferloop

Multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU,
IHP SG13G2), plus fab-operations copilots (SPC, FDC, yield, excursions).

## Charter

- **Goal:** a multi-agent platform that takes a chip spec to verified GDSII on open PDKs, and gives fab teams yield, SPC      and excursion copilots.
- **Process nodes:** SKY130 (130nm), GF180MCU (180nm), IHP SG13G2 (130nm SiGe BiCMOS).
- **Non-goals:** advanced-node signoff (NDA PDKs and commercial signoff only), autonomous equipment control, tapeout          guarantee without human signoff.
- **Principles:** tools verify, the LLM proposes; every artifact reproducible from (inputs, tool versions, config hash);      humans approve irreversible actions; hard tenant isolation; OSI-licensed components only; self-hostable and air-gappable.

## Architecture

This is the target architecture from the blueprint. What exists today is under [Status](#status) and [Layout](#layout). Not built yet: the Next.js UI (`apps/web` is a static stopgap page), running the Keycloak/OpenFGA/OPA/Apicurio stack (manifests in `infra/k3s/identity.yaml` are validated offline but not yet seen running, and nothing is called by the API), and Kafka, ClickHouse, Argo and Kueue in the dev cluster.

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

The target is one Temporal activity per step, with retries, timeouts and idempotency keys. Today `services/design/design_wf` runs one workflow per (block, PDK) with one heartbeating activity per node of the design graph (`agents/graphs/design_flow.py`), state in the LangGraph checkpointer; the workflow id is the idempotency key. Agent decisions are meant to be logged to `agent_step`: the table exists, but no code writes to it yet. Tool output is treated as untrusted text.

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
| P4 Analog and mixed | M8-11 | Xschem/ngspice flows, OpenRAM, layout assist | One analog block through sim and DRC/LVS (chosen block: LDO; bandgap not started) |
| P5 Hardening and GA | M10-14 | Multi-tenant, RBAC, audit, air-gap bundle, SLOs, docs | Pen test closed, DR drill passed, air-gapped install in under 1 day |
| P6 Fab pilot | M12+ | Real fab or lab partner, read-only first | Partner data ingested, one excursion root-caused with human confirmation |
| P7 API and UI | M12+ | Authenticated API and web UI over the design and fab planes | An authenticated user starts a design run and watches it from the browser |

## Status

The pinned tool image (`make image`) has not been built yet, so no phase exit criterion that depends on real EDA results is met. Unit tests and eval gates use fakes or simulated data: they prove the plumbing and the gate arithmetic, not performance. The exception is the P4 LDO gate, which has run on real ngspice with the SKY130 models. `apps/api` serves repo status (PDKs, phase checklists), a static page, and authenticated design and fab endpoints (excursions, SPC charts, SOP copilot) that are tested with stubs, with the excursion routes also run against a real Postgres.

| Phase | State | Details |
|---|---|---|
| P0 Foundation | In progress: pinned image build, PicoRV32 baseline, a real k3s cluster run and the gVisor/Kata sandbox sign-off are pending | `docs/phase-0-checklist.md`, `docs/baseline.md`, `docs/runtime-escape-review.md` |
| P1 Design MVP | Code and tests in, plus the 20-block x 3-PDK suite and a 6-case spec-to-RTL benchmark; neither has run (they need the image, and the gateway for the LLM pass) | `docs/phase-1-checklist.md` |
| P2 Verify and signoff | Code, tests and eval gates in (3 signoff, 7 coverage and 10 formal cases); stages run once on real sby/Verilator/Netgen outside the image; exit criteria not met, nothing run on the real image | `docs/phase-2-checklist.md` |
| P3 Fab plane | Implemented against simulated data, including HSMS ingest and forced row-level security; SECOM run (AUC near chance, see checklist); WM-811K run, SOP threshold calibration and a real-tool run are still open; live ClickHouse test passed | `docs/phase-3-checklist.md` |
| P4 Analog | Block: LDO (chosen); bandgap not started. LDO passes the 45-corner gate on real SKY130 models, on the host and through the sandboxed `DockerRunner` (on a stand-in image, not the pinned one); the LDO has a scripted layout that is DRC/LVS-clean on dev tools, and `make analog-signoff` chains gate, layout, DRC and LVS, but it has not run on the pinned image, so exit not met | `docs/phase-4-checklist.md` |
| P5 Hardening and GA | Building blocks in and tested against stubs (OPA on fab MCP, audit log, RBAC, Avro/Apicurio, air-gap bundle, SLO rules, DR drill tool and DR manifests); production OpenBao overlay, SBOM/cosign/Trivy CI gate and GA docs written but never run; nothing deployed, no pen test, no drill, exit not met | `docs/phase-5-checklist.md`, `docs/threat-model.md`, `docs/sandbox-policy.md` |
| P6 Fab pilot | Path built and tested on simulator-generated partner-shaped CSVs; no real partner, exit not met | `docs/phase-6-checklist.md` |
| P7 API and UI | Status API, Keycloak OIDC + OpenFGA on the tenant endpoints, UI sign-in (PKCE) in, tested with stubs only; design endpoints and the approval endpoint for the human gates (stubs only), fab endpoints (excursions with the human decision, SPC charts, SOP copilot; stubs plus a real Postgres for the excursion routes), exit not met | `docs/phase-7-checklist.md` |

## Tool adapter contract

Every EDA tool sits behind one interface (`adapters/contract.py`). Agents never see raw commands, and customers can swap in other backends later.

```python
class StageResult(BaseModel):
    status: str                 # ok | fail | error
    exit_code: int
    artifacts: dict[str, str]   # kind -> s3 uri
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

`OpenBackend` wraps Yosys, LibreLane/OpenROAD, OpenSTA, Magic, KLayout, Netgen, Verilator and SymbiYosys. The MCP server exposes each method as a tool with a JSON schema. Log parsers turn tool output into `violations` and `metrics`. `AnalogBackend` (same file) adds `spice`, `xschem_netlist` and `openram` for the analog plane; `adapters/open/analog.py` implements it with ngspice, Xschem and OpenRAM.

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

`agents/graphs/design_flow.py` sequences the spec, RTL, testbench and flow-tuner agents, and ends in the reviewer gate when given a `Reviewer` (opt-in; a rejection stops the run with `review_rejected`, an approval is still only a recommendation to the human release gate). The planner runs before the graph: `PlannerAgent.draft(spec)` then `to_verify_plan(...)`; nothing calls it automatically yet. The coverage, formal, signoff-fix and PPA-sweep loops live in `services/verify`; the design graph runs them as gates when given a `VerifyPlan` (opt-in; without one the graph is unchanged), and `eval/p2.py` still drives them directly for the P2 gates. The testbench coverage and mutation gates are opt-in (off by default).

Memory: short-term in LangGraph state (checkpointed to Postgres); long-term per tenant in Qdrant. Never shared across tenants. Today only the SOP index follows this (one Qdrant collection per tenant); no code checkpoints graph state to Postgres yet.

## Data model

PostgreSQL schema v0 (`data/schema_v0.sql`; Alembic migrations in `data/migrations/versions/`: 0001 schema v0, 0002 `track_event.chamber`, 0003 RLS on the fab child tables, 0004 forced RLS and the `wl_app` role):

- **Design plane:** `tenant`, `project`, `design`, `design_version`, `flow_run`, `stage_run`, `artifact`, `ppa_metric`,      `violation`
- **Agent plane:** `agent_run`, `agent_step`, `tool_call`, `approval`, `eval_run`
- **Fab plane:** `fab`, `equipment`, `process_step`, `lot`, `wafer`, `track_event`, `measurement`, `spc_chart`,              `excursion`, `wafer_map`
- **ClickHouse** (`data/clickhouse_v0.sql`): `sensor_trace(equipment_id, chamber, param, ts, value, tenant_id)`, ordered     by (equipment_id, param, ts), partitioned by month. Per-tenant row policies come from the DDL that                         `fab_ingest/clickhouse_sink.py` emits.
- **Isolation:** Postgres row-level security is enforced on 16 tables: `project`, `agent_run`, the ten fab-plane tables      (`fab` and its children) and `design`, `design_version`, `flow_run`, `approval`, via migrations 0001, 0003 and 0006.       Migration 0004 forces it, so even the table owner is subject to the policies, and creates the non-owner `wl_app`           role. `data/rls_guard.py` refuses a superuser, BYPASSRLS or unforced-owner connection. The other tables (`stage_run`,      `artifact`, `ppa_metric`, `violation`, `agent_step`, `tool_call`, `eval_run`) have no policies yet and are not granted     to `wl_app`. The guard runs in `tools/fab_pilot/persist.connect` and at `apps/api` startup when `WL_APP_PG_URL` is set
  (the API refuses to start on a connection that bypasses RLS). `metrology.results`, `agent.events`, `flow.events`. All      six have an Avro schema generated from a pydantic model in `fab_ingest/events.py` and are published with `AvroKafkaSink`   (Confluent wire format, Apicurio, BACKWARD compatibility); there is no JSON sink. Tested against stubs; not run against    a live Kafka or Apicurio.

## Tool inventory

Candidate inventory. The image definition (`images/tools-sky130.Dockerfile`, not built yet) installs Yosys, OpenROAD, OpenSTA, Magic, KLayout, Netgen and Verilator from LibreLane 3.0.17's Nix closure, SymbiYosys with Boolector, Z3 and Yices, ngspice, Xschem and OpenRAM, plus the SKY130, GF180MCU and IHP SG13G2 PDKs. KLayout only runs inside LibreLane's own signoff steps.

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

## Evaluation

- **Suites:** VerilogEval, RTLLM, own RTL-to-GDS set (20 blocks, growing to 100), formal-property set, DRC/LVS fix set,      wafer-map classification (WM-811K), SECOM FDC, synthetic excursion injection.
- **Metrics:** pass@k for RTL, flow success rate, DRC/LVS-clean rate, PPA vs reference, cost per clean block, iterations     to close, hallucinated-claim rate, latency.
- **In the repo today:** `rtl_to_gds_smoke` (5 blocks, SKY130), `p1_rtl_to_gds` (20 blocks x 3 PDKs, gate 0.70 per PDK),     `p1_spec_to_rtl` (6 cases), `p2_verify_signoff` (3 signoff, 7 coverage and 10 formal cases) and the fab eval (synthetic    wafer maps, excursion injection, optional SECOM and WM-811K files), `verilogeval` (156 cases) and `rtllm` (50 cases),      fetched at pinned revs (`make eval-hdl`), and `rtl_to_gds_100` (the P1 20 plus 80 more, `make eval-100`). No model or      P&R run has been recorded for these three.
- **Gates:** every model, prompt or tool-version change runs the suite in CI; regressions over threshold block merge.        Today CI runs the suites as `--dry-run` plus the synthetic fab gates; the real runs need the tool image (and the gateway   for LLM passes).
- **Model selection:** measured pass rate and cost decide routing; fine-tune small models for narrow tasks once there are
  5-10k verified examples.

## Security and compliance

- **Isolation:** namespace and network policy per tenant, Postgres RLS, per-tenant buckets and vector collections,           separate encryption keys.
- **Sandbox:** tool containers run non-root, read-only root filesystem, no network, CPU/memory/time limits, seccomp          (`docs/sandbox-policy.md`).
- **Identity:** Keycloak (OIDC), OpenFGA for resource permissions, OPA for agent policy (which agent may call which tool,    spend caps, approval-required actions).
- **Prompt injection:** RTL comments, logs, PDFs and datasheets are untrusted; fence them, never let them alter system       prompts or tool permissions, require approval for side effects.
- **Secrets:** OpenBao; none in prompts or logs.
- **Supply chain:** pinned tool images, Syft SBOMs, Trivy scans, cosign signatures, reproducible builds.
- **Audit:** immutable log of agent steps, tool calls, approvals and data access.
- **IP protection:** customer RTL and process data never leave their deployment; the air-gapped bundle includes models,      images and docs. See `docs/threat-model.md`.
- **Enforced in code today:** sandbox policy validation in `adapters/open/runner.py` (a command that fails it never runs;    `WAFERLOOP_TENANCY=multi` refuses plain runc); default-deny per-agent tool allowlists and call caps (`agents/policy.py`,   enforced by the EDA and fab MCP servers, one server per agent via `WL_MCP_AGENT`); forced Postgres RLS on 16 tables with   the non-owner `wl_app` role and a startup guard; ClickHouse per-tenant row policies; mutual TLS around HSMS;
  `make licence-check` and the secsgem LGPL boundary. Built and tested against stubs only, not deployed or run for real:     Keycloak realm and token verification, OpenFGA model and checks (`data/authz.py`, `infra/auth/`), OPA on the fab MCP
  server, the hash-chained audit log (`data/audit_log.py`; fab/EDA MCP calls, authorization decisions, spec and excursion    approvals; shipped to Postgres and an object-lock bucket with scheduled anchors by `data/audit_ship.py`, tested against    fakes and a throwaway Postgres only), the air-gap bundle (`tools/airgap/`), SLO rules (`infra/slo/`), the DR restore       drill (`tools/dr/`), and the pen test scope (`docs/pentest-scope.md`; no test has been run). Not built yet: OpenBao,       SBOM/cosign/Trivy gating, and a recorded gVisor/Kata smoke run. Per-tenant namespace, network policy, quota, bucket, S3    identity and key-path rendering exists (`tools/tenancy/`) and is unit tested only; it has not been applied to a cluster.   See `docs/phase-5-checklist.md`.
  
## DevOps and SRE targets

- **Environments:** local (kind or k3d), dev, staging, prod, air-gap bundle.
- **CI/CD:** lint, type check, unit, integration (testcontainers), tool-image build and scan, eval suite, deploy via Argo    CD (GitOps).
- **Tool images:** one pinned image per tool family; PDK installs cached.
- **SLOs:** API p95 under 500 ms, workflow start under 30 s, flow success rate tracked per PDK, 99.5% control-plane          availability.
- **Capacity:** CPU-heavy P&R on Kueue batch pools; GPUs only for vLLM and training; KEDA autoscaling.
- **DR:** Postgres HA on CloudNativePG with PITR, off-site S3 copy, quarterly restore drill. Targets: RTO 60 min,
  RPO 5 min (0 on node loss), objects 15 min (`infra/dr/targets.json`); manifests in `infra/dr`, not deployed.
- **Today:** `.github/workflows/ci.yml` has five jobs (`python`, `sandbox-smoke` on runc, `infra` manifest validation,
  `k3s-cluster` on a real k3d cluster, `sandbox-gvisor` on runsc), and the only environment is the local k3d dev cluster     in `infra/k3s`.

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

- Several core tools are copyleft (OpenSTA, KLayout, Xyce are GPL; Grafana is AGPL). Run them as separate processes or       containers; never link them into proprietary code. Have counsel confirm before distributing any bundle.
- Check each model's license and acceptable-use terms before redistributing in an air-gap bundle.
- secsgem (LGPL-2.1+) is the one copyleft Python dependency: optional `secs` extra, imported only in `fab_ingest/hsms.py`,   checked by `make licence-check`. Counsel sign-off is still pending (`docs/legal/secsgem-lgpl.md`).
- Check PDK licenses (SKY130, GF180MCU and IHP are open, but read each one).
- Track every dependency in an SBOM and gate CI on a license allowlist.

## Quickstart

Python 3.12 or newer.

    make install                 # pip install -e ".[all]"
    make lint test               # ruff, then pytest
    make ci                      # lint, test, licence check, smoke eval dry run, fab eval, analog surrogate gate

`make eval` runs the smoke suite for real, so it needs Docker and the tool image like the targets below.
`make licence-check REQUIRE_SIGNOFF=1` is the release-pipeline variant (fails while counsel sign-off is pending).

CI (`.github/workflows/ci.yml`) runs its own steps rather than `make ci`: ruff, pytest, `--dry-run` of the smoke, P1, P2 and spec-to-RTL suites, and `make fab-eval`, plus separate `sandbox-smoke` (real containers on runc) and `infra` (manifest validation) jobs. The dry runs:

    python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run
    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --dry-run
    python -m eval.spec_bench --suite eval/suites/p1_spec_to_rtl.yaml --dry-run

Targets that need Docker and the tool image: `make image-digest`, `make image`, `make baseline`, `make flow-<block>` (`ibex`, `uart_tx`, `fifo_sync`, `alu32`), `make flow-all`, `make eval-p1` (needs `WL_GATEWAY_URL` for the LLM pass), 
`make eval-p2` (`ARGS=--llm` adds the gateway proposers), `make eval-p2-fixer` (fixer closure only), `make eval-spec`, `make analog-gate-sky130`, `make sram-sky130`. `make sandbox-smoke` starts real containers; set `WL_SMOKE_IMAGE` to any pulled image with `sh` and coreutils (CI uses `ubuntu:24.04`).

Dev cluster (needs k3d and kubectl): `make cluster-up`, `make infra-apply`, `make db-migrate`, `make infra-smoke`, 
`make cluster-down`; `make infra-validate` is offline (`infra/k3s/README.md`).

Fab plane: `make fab-demo`, `make fab-demo-hsms`, `make fab-eval`. The partner pilot (read-only on the partner export):

    make fab-pilot ARGS="analyze --data DIR --tenant-id UUID --agreement-ref DA-ID --baseline-vetted-by NAME --tz ZONE --columns map.json"
    make fab-pilot ARGS="confirm --file excursion.json --user NAME --rank N"

`confirm` prints a `PILOT-DECISION {...}` line (hypothesis, p-adjusted, who confirmed, who vetted the baseline, agreement id, input hashes); paste it into `docs/phase-6-checklist.md`. `--persist` (both commands) needs `WL_APP_PG_URL`. Tested on a live throwaway Postgres (`tools/fab_pilot/test_persist_live.py`; set `WL_PG_URL` to a superuser URL or install the Postgres 16 server binaries).

## Layout

```
LICENSE, THIRD_PARTY_NOTICES.md
apps/api            FastAPI gateway: status, design and fab endpoints (`make api`); apps/web: static page, no build
services/           design (Temporal wrapper, RTL fix loop, gateway client), verify (signoff fixer, coverage, formal, PPA 
                    sweep), fab-ingest, fab-analytics, analog (corner gate, SRAM, layout hints, gate-to-DRC/LVS signoff                         chain); the RTL-to-GDS flow driver lives in `adapters/open/flow.py`
agents/             spec, rtl, testbench, flow_tuner, fab_agents, graphs (LangGraph), policy.py
mcp/                MCP servers: eda, fab, knowledge (read-only cited retrieval)
adapters/           FlowBackend and AnalogBackend contracts, manifest, open/ (backend, sandboxed runner, PDK table, 
                    log parsers)
eval/               harness, P1 baseline, spec-to-RTL bench, P2 and fab eval, SOP calibration, suites and cases
data/               schema_v0.sql, clickhouse_v0.sql, kafka_topics.yaml, Alembic migrations, RLS guard
infra/k3s           k3d/k3s dev cluster manifests (Postgres, SeaweedFS, Temporal, Qdrant, Langfuse, LiteLLM, Prometheus,
                    Grafana)
images/             tool container Dockerfile, pinned tool versions, Magic smoke script
docs/               ADR 001, phase checklists (P0-P7), baseline, threat model, sandbox policy, runtime escape review, 
                    legal/, standards/
tools/              flows (per-block configs), baseline, analog (LDO netlist, schematic and scripted layout; surrogate),                        fab_demo, fab_pilot, sandbox smoke, licence gate
models/             LiteLLM gateway config, vLLM serving manifest (serving/, GPU node, not in the default dev cluster),                         Axolotl LoRA recipe (finetune/)
```

## License

waferloop is proprietary, closed-source software. Copyright (c) 2026 Naveen Badiger. All rights reserved. See `LICENSE`; no use, copying or distribution is permitted without a written agreement.

Third-party tools and libraries keep their own licenses (see License hygiene above). Copyleft tools (OpenSTA, KLayout, Xyce: GPL; Grafana: AGPL) must stay separate processes or containers and never be linked into waferloop code. Have counsel review before shipping any customer bundle.

## Process

Trunk-based development with short-lived branches; an ADR for every cross-cutting decision (`docs/adr/`); RFC for new agents or schema changes; weekly eval report; release train every two weeks with semantic versioning and a public changelog.
