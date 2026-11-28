# waferloop

Open-source multi-agent platform: chip spec to verified GDSII on open PDKs (SKY130, GF180MCU,
IHP SG13G2), plus fab-operations copilots (SPC, FDC, yield, excursions).

Principles: tools verify, the LLM proposes; every artifact reproducible from
(inputs, tool versions, config hash); humans approve irreversible actions; hard tenant isolation;
OSI-licensed components only; self-hostable and air-gappable.

## Status
P0 foundation in progress (`docs/phase-0-checklist.md`). P1 Design MVP code is in place but its
exit criterion is unmeasured until `make eval-p1` runs on the tool image (`docs/phase-1-checklist.md`).

## Quickstart
    make install
    make lint test eval

## Layout
`apps/` UI and API, `services/` domain services, `agents/` agent roles and LangGraph graphs,
`mcp/` MCP servers, `adapters/` tool backends and log parsers, `eval/` benchmark harness,
`data/` schemas and migrations, `infra/` IaC, `images/` tool containers, `docs/` ADRs and runbooks.
