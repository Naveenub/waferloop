# P0 checklist (blueprint section 18)

Exit: CI green; one flow run reproducible end to end by hand.

- [x] Monorepo, CI (python + infra-validate), pre-commit, ADR 001
- [x] Model gateway: LiteLLM manifest + `models/litellm-config.yaml` + `rtl_fix/gateway.py` client
- [x] Eval harness skeleton; 5 block sources named
- [x] Schema v0 (Postgres, ClickHouse, Kafka topics)
- [~] k3s dev cluster: manifests validated in CI; `make cluster-up infra-apply infra-smoke` on a real cluster pending
- [~] Tool image: `make baseline` (build image, PicoRV32 to GDS, writes docs/baseline.json) pending first run
- [~] FlowBackend: synthesis/P&R wiring pending
- [x] All 5 eval blocks pinned to upstream commits (ibex = v2.1.0)
- [~] Per-block flow configs pending (ibex needs sv2v or yosys-slang plus the prim_buf rename)
- [~] Sandbox policy pending (threat model drafted)
