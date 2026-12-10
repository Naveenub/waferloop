# P0 checklist (blueprint section 18)

Exit: CI green; one flow run reproducible end to end by hand.

- [x] Monorepo, CI (python + infra-validate), pre-commit, ADR 001
- [x] Model gateway: LiteLLM manifest + `models/litellm-config.yaml` + `rtl_fix/gateway.py` client
- [x] Eval harness skeleton; 5 block sources named
- [x] Schema v0 (Postgres, ClickHouse, Kafka topics)
- [~] k3s dev cluster: manifests validated in CI; `make cluster-up infra-apply infra-smoke` on a real cluster pending
- [~] Tool image: `make baseline` (build image, PicoRV32 to GDS, writes docs/baseline.json) pending first run
- [x] FlowBackend: synthesize + place_route wired; `adapters.open.flow` chains them (`make flow-run RTL=... TOP=...`); real-tool run pending with the image
- [ ] Exit criterion, one flow run reproducible end to end: not run yet. With the image built, `make flow-repro RTL=... TOP=...` runs the flow twice in the sandbox and exits 0 only if the manifest (image ID, tool versions), netlist hash, GDS digest (date fields masked) and metrics match; tick this when `flow_repro.json` shows `repro.identical: true`
- [x] All 5 eval blocks pinned to upstream commits (ibex = v2.1.0)
- [x] ibex flow config (`tools/flows/ibex/`, yosys-slang + prim_buf wrapper); `make flow-ibex` run pending (image build fixed: `make image` now passes the lock pins and tags `$IMAGE_TAG`); `source.patch` fixes a yosys-slang elaboration error found by dry-running the pinned sources outside the image (yosys-slang via YoWASP 0.71, not the image's 0.62 closure)
- [x] Flow configs for uart_tx, fifo_sync, alu32 (`tools/flows/<block>/`, `make flow-<block>` / `make flow-all`); real-tool runs pending with the image
- [x] Sandbox policy: `docs/sandbox-policy.md`, enforced in `adapters/open/runner.py` and tested; runtime escape review done as a desk review (`docs/runtime-escape-review.md`; multi-tenant now refuses runc via `WAFERLOOP_TENANCY=multi`); real-Docker smoke written (`make sandbox-smoke`, CI job runs it on runc) the gVisor/Kata run is recorded by `make sandbox-record RUNTIME=runsc` (CI job `sandbox-gvisor` emits the row) and the item is ticked only when `make sandbox-signoff-check` passes (strong-runtime PASS row plus the reviewer's `Sandbox sign-off:` line); both still pending
- [~] Tool image is now multi-PDK (`waferloop/tools-multipdk:p1`: SKY130 + GF180MCU + IHP SG13G2 pins from LibreLane 3.0.17 `pdk_hashes.yaml`), matching `runner.DEFAULT_IMAGE`; `make image` rebuild with the three `ciel enable` steps pending
