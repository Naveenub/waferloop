# P0 checklist (blueprint section 18)

- [x] Monorepo, CI, pre-commit, ADR 001
- [ ] k3s dev cluster: Postgres, S3 store, Temporal, Qdrant, Langfuse, Grafana stack (infra/)
- [~] Tool image pinned (images/tools.lock.env) and PicoRV32 runner + recorder written; image build, `make baseline` run and docs/baseline.json commit pending
- [~] FlowBackend: contract + parsers done; synthesis and P&R wiring pending
- [~] MCP EDA server: dispatch and policy hook done; LangGraph RTL fix loop pending
- [~] Eval harness skeleton done; all 5 block sources named, uart_tx/fifo_sync/alu32 pinned to upstream commits (ibex still unpinned); per-block flow configs and first baseline report pending
- [~] Threat model drafted; sandbox policy pending
