# waferloop

Open-source multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU,
IHP SG13G2), plus fab-operations copilots (SPC, FDC, yield, excursions).

Principles: tools verify, the LLM proposes; every artifact reproducible from
(inputs, tool versions, config hash); humans approve irreversible actions; hard tenant isolation;
OSI-licensed components only; self-hostable and air-gappable.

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
`apps/` UI and API, `services/` domain services, `agents/` agent roles and LangGraph graphs,
`mcp/` MCP servers, `adapters/` tool backends and log parsers, `eval/` benchmark harness,
`data/` schemas and migrations, `infra/` IaC, `images/` tool containers, `docs/` ADRs and runbooks.
