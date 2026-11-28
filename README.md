# waferloop

Open-source multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU,
IHP SG13G2), plus fab-operations copilots (SPC, FDC, yield, excursions).

Principles: tools verify, the LLM proposes; every artifact reproducible from
(inputs, tool versions, config hash); humans approve irreversible actions; hard tenant isolation;
OSI-licensed components only; self-hostable and air-gappable.

## Status
P0 foundation in progress. See `docs/phase-0-checklist.md`.
P3 fab plane implemented against simulated data: see `docs/phase-3-checklist.md` (`make fab-demo fab-eval`).

P4 analog: LDO passes the 45-corner gate on real SKY130 (host run); real DRC/LVS/Xschem exercised on a test layout; the LDO itself has no layout yet: see `docs/phase-4-checklist.md` (`make analog-gate`).

## Quickstart
    make install
    make lint test eval

## Layout
`apps/` UI and API, `services/` domain services, `agents/` agent roles and LangGraph graphs,
`mcp/` MCP servers, `adapters/` tool backends and log parsers, `eval/` benchmark harness,
`data/` schemas and migrations, `infra/` IaC, `images/` tool containers, `docs/` ADRs and runbooks.
