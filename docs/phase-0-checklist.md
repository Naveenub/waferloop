# P0 checklist (blueprint section 18)

- [x] Monorepo, CI, pre-commit, ADR 001
- [ ] k3s dev cluster: Postgres, S3 store, Temporal, Qdrant, Langfuse, Grafana stack (infra/)
- [~] Tool image pinned (images/tools.lock.env) and PicoRV32 runner + recorder written; image build, `make baseline` run and docs/baseline.json commit pending
- [~] FlowBackend: contract, parsers, Yosys synthesis and LibreLane P&R wired (unit-tested with a fake runner; first real run in the tool image pending). sta/drc/lvs/simulate/formal pending
- [~] MCP EDA server: dispatch and policy hook done; LangGraph RTL fix loop done (services/design/rtl_fix, synthesis as oracle; LLM provider wiring pending)
- [~] Eval harness skeleton done; 5 blocks and first baseline report pending
- [~] Threat model drafted; sandbox policy pending
