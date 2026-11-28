# waferloop

Multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU,
IHP SG13G2), plus fab-operations copilots (SPC, FDC, yield, excursions).

Source of truth for scope and design: `Semiconductor_Agent_Platform_Project_Blueprint.md` (v1.0, 2026-11-25).

## Charter

- **Goal:** a multi-agent platform that takes a chip spec to verified GDSII on open PDKs, and gives
  fab teams yield, SPC and excursion copilots.
- **Process nodes:** SKY130 (130nm), GF180MCU (180nm), IHP SG13G2 (130nm SiGe BiCMOS).
- **Non-goals:** advanced-node signoff (NDA PDKs and commercial signoff only), autonomous equipment
  control, tapeout guarantee without human signoff.
- **Principles:** tools verify, the LLM proposes; every artifact reproducible from
  (inputs, tool versions, config hash); humans approve irreversible actions; hard tenant isolation;
  OSI-licensed components only; self-hostable and air-gappable.

## Architecture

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
 +------------------v-------------------------+   +------------------v--------------+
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

Each step is a Temporal activity with retries, timeouts and idempotency keys. Agent decisions are
logged to `agent_step`. Tool output is treated as untrusted text.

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
| P4 Analog and mixed | M8-11 | Xschem/ngspice flows, OpenRAM, layout assist | One analog block (bandgap or LDO) through sim and DRC/LVS |
| P5 Hardening and GA | M10-14 | Multi-tenant, RBAC, audit, air-gap bundle, SLOs, docs | Pen test closed, DR drill passed, air-gapped install in under 1 day |
| P6 Fab pilot | M12+ | Real fab or lab partner, read-only first | Partner data ingested, one excursion root-caused with human confirmation |

## Status

Nothing here has run against the real tool image yet, so no phase exit criterion that depends on
real EDA results is met. Unit tests and eval gates use fakes or simulated data: they prove the
plumbing and the gate arithmetic, not performance.

| Phase | State | Details |
|---|---|---|
| P0 Foundation | In progress: image build, PicoRV32 baseline and a real k3s cluster run are pending | `docs/phase-0-checklist.md`, `docs/baseline.md` |
| P1 Design MVP | Code and tests in; the 20-block x 3-PDK eval has not run (needs the image) | `docs/phase-1-checklist.md` |
| P2 Verify and signoff | Code, tests and eval gates in; exit criteria not met, nothing run on the real image | `docs/phase-2-checklist.md` |
| P3 Fab plane | Implemented against simulated data; SECOM and WM-811K runs, live ClickHouse test and SOP threshold calibration still open | `docs/phase-3-checklist.md` |
| P4 Analog | LDO passes the 45-corner gate on real SKY130 (host run); the LDO has no layout, so exit not met | `docs/phase-4-checklist.md` |
| P5 Hardening and GA | No checklist yet | `docs/threat-model.md`, `docs/sandbox-policy.md` |
| P6 Fab pilot | Path built and tested on simulator-generated partner-shaped CSVs; no real partner, exit not met | `docs/phase-6-checklist.md` |

## Tool adapter contract

Every EDA tool sits behind one interface (`adapters/contract.py`). Agents never see raw commands,
and customers can swap in other backends later.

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
    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult: ...
    def place_route(self, netlist: str, cfg: dict) -> StageResult: ...
    def sta(self, db: str, cfg: dict) -> StageResult: ...
    def drc(self, gds: str, cfg: dict) -> StageResult: ...
    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult: ...
    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult: ...
    def formal(self, rtl: list[str], props: str, cfg: dict) -> StageResult: ...
```

`OpenBackend` wraps Yosys, LibreLane/OpenROAD, OpenSTA, Magic, KLayout, Netgen, Verilator and
SymbiYosys. The MCP server exposes each method as a tool with a JSON schema. Log parsers turn tool
output into `violations` and `metrics`.

## Agent catalog

| Agent | Output | Guardrail |
|---|---|---|
| Planner | Plan and sub-goals | Cannot run tools directly |
| Spec | Structured spec (YAML): ports, protocols, PPA targets | Human sign-off on spec |
| RTL | RTL plus lint-clean report | Must pass lint and elaborate before handoff |
| Testbench | Tests, coverage report | Coverage and mutation score thresholds |
| Formal | Proof or counterexample | Proof results are never overridden by the LLM |
| Flow-tuner | Best config and PPA table | Bounded sweep budget and cost cap |
| Signoff-fixer | Patched config or ECO | Max N iterations, then escalate to human |
| Analog assist | Netlist, sim corners, layout hints | Sim corners must pass before layout |
| Reviewer | Approve or reject with reasons | Cannot approve without green tool results |
| Fab-analyst | Ranked root-cause hypotheses with evidence | Read-only; cites queries and data |
| Yield-copilot | Yield loss attribution | Reports uncertainty |
| SOP-copilot | Answer with citations | Refuses if no source found |

Memory: short-term in LangGraph state (checkpointed to Postgres); long-term per tenant in Qdrant.
Never shared across tenants.

## Data model

PostgreSQL schema v0 (`data/schema_v0.sql`, Alembic migrations in `data/migrations/`):

- **Design plane:** `tenant`, `project`, `design`, `design_version`, `flow_run`, `stage_run`,
  `artifact`, `ppa_metric`, `violation`
- **Agent plane:** `agent_run`, `agent_step`, `tool_call`, `approval`, `eval_run`
- **Fab plane:** `fab`, `equipment`, `process_step`, `lot`, `wafer`, `track_event`, `measurement`,
  `spc_chart`, `excursion`, `wafer_map`
- **ClickHouse** (`data/clickhouse_v0.sql`): `sensor_trace(equipment_id, chamber, param, ts, value)`,
  ordered by (equipment_id, param, ts), partitioned by month, row-level tenant filters.
- **Isolation:** Postgres row-level security on every tenant-scoped table.
- **Kafka topics** (`data/kafka_topics.yaml`): `eqp.trace.raw`, `eqp.events`, `mes.track`,
  `metrology.results`, `agent.events`, `flow.events`; Avro or Protobuf with Apicurio schema registry.

## Tool inventory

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

- **Suites:** VerilogEval, RTLLM, own RTL-to-GDS set (20 blocks, growing to 100), formal-property
  set, DRC/LVS fix set, wafer-map classification (WM-811K), SECOM FDC, synthetic excursion injection.
- **Metrics:** pass@k for RTL, flow success rate, DRC/LVS-clean rate, PPA vs reference, cost per
  clean block, iterations to close, hallucinated-claim rate, latency.
- **Gates:** every model, prompt or tool-version change runs the suite in CI; regressions over
  threshold block merge.
- **Model selection:** measured pass rate and cost decide routing; fine-tune small models for narrow
  tasks once there are 5-10k verified examples.

## Security and compliance

- **Isolation:** namespace and network policy per tenant, Postgres RLS, per-tenant buckets and
  vector collections, separate encryption keys.
- **Sandbox:** tool containers run non-root, read-only root filesystem, no network, CPU/memory/time
  limits, seccomp (`docs/sandbox-policy.md`).
- **Identity:** Keycloak (OIDC), OpenFGA for resource permissions, OPA for agent policy (which agent
  may call which tool, spend caps, approval-required actions).
- **Prompt injection:** RTL comments, logs, PDFs and datasheets are untrusted; fence them, never let
  them alter system prompts or tool permissions, require approval for side effects.
- **Secrets:** OpenBao; none in prompts or logs.
- **Supply chain:** pinned tool images, Syft SBOMs, Trivy scans, cosign signatures, reproducible builds.
- **Audit:** immutable log of agent steps, tool calls, approvals and data access.
- **IP protection:** customer RTL and process data never leave their deployment; the air-gapped
  bundle includes models, images and docs. See `docs/threat-model.md`.

## DevOps and SRE targets

- **Environments:** local (kind or k3d), dev, staging, prod, air-gap bundle.
- **CI/CD:** lint, type check, unit, integration (testcontainers), tool-image build and scan, eval
  suite, deploy via Argo CD (GitOps).
- **Tool images:** one pinned image per tool family; PDK installs cached.
- **SLOs:** API p95 under 500 ms, workflow start under 30 s, flow success rate tracked per PDK,
  99.5% control-plane availability.
- **Capacity:** CPU-heavy P&R on Kueue batch pools; GPUs only for vLLM and training; KEDA autoscaling.
- **DR:** Postgres PITR, S3 replication, quarterly restore drill.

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

- Several core tools are copyleft (OpenSTA, KLayout, Xyce are GPL; Grafana is AGPL). Run them as
  separate processes or containers; never link them into proprietary code. Have counsel confirm
  before distributing any bundle.
- Check each model's license and acceptable-use terms before redistributing in an air-gap bundle.
- Check PDK licenses (SKY130, GF180MCU and IHP are open, but read each one).
- Track every dependency in an SBOM and gate CI on a license allowlist.

## Quickstart

    make install
    make lint test eval
    make ci                      # lint, test, smoke eval dry run, fab eval, analog surrogate gate

CI (`.github/workflows/ci.yml`) additionally dry-runs the P1 and P2 suites:

    python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run
    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --dry-run

Targets that need Docker and the tool image: `make image`, `make baseline`, `make flow-<block>`
(`ibex`, `uart_tx`, `fifo_sync`, `alu32`), `make flow-all`, `make analog-gate-sky130`.
Fab plane: `make fab-demo`, `make fab-demo-hsms`, `make fab-eval`, `make fab-pilot ARGS="..."`.

## Layout

```
apps/api            FastAPI gateway (apps/web UI planned)
services/           design, flow, verify, fab-ingest, fab-analytics, analog
agents/             spec, rtl, testbench, flow_tuner, fab_agents, graphs (LangGraph), policy.py
mcp/                MCP servers: eda, fab, knowledge
adapters/           FlowBackend contract, manifest, open/ backend + log parsers
eval/               harness, suites, P2 cases, fab eval, SOP calibration
data/               schema_v0.sql, clickhouse_v0.sql, kafka_topics.yaml, Alembic migrations
infra/k3s           k3d/k3s dev cluster manifests (Postgres, SeaweedFS, Temporal, Qdrant, Langfuse, LiteLLM)
images/             tool container Dockerfile and pinned tool versions
docs/               ADRs, phase checklists, baseline, threat model, sandbox policy
tools/              scripts, baselines, flows, fab demo and pilot
models/             gateway config, fine-tuning recipes, serving manifests
```

## License

waferloop is proprietary, closed-source software. Copyright (c) 2026 [COPYRIGHT HOLDER]. All rights
reserved. See `LICENSE`; no use, copying or distribution is permitted without a written agreement.

Third-party tools and libraries keep their own licenses (see License hygiene above). Copyleft tools
(OpenSTA, KLayout, Xyce: GPL; Grafana: AGPL) must stay separate processes or containers and never be
linked into waferloop code. Have counsel review before shipping any customer bundle.

## Process

Trunk-based development with short-lived branches; an ADR for every cross-cutting decision
(`docs/adr/`); RFC for new agents or schema changes; weekly eval report; release train every two
weeks with semantic versioning and a public changelog.
