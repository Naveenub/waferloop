# ADR 001: Stack decisions

Status: proposed. Date: 2026-11-26.

## Decision
- Monorepo, Python 3.12 backend (FastAPI, Pydantic v2, SQLAlchemy 2 + Alembic), Next.js frontend.
- All EDA tools behind `FlowBackend` (adapters/contract.py). Agents never see raw commands.
- Tools run as separate containers or processes (copyleft hygiene); never linked into our code.
- Postgres with RLS for tenant isolation; ClickHouse for traces; Kafka for streams.
- Temporal for durable workflows, LangGraph for agent graphs, MCP for tool exposure, OPA for policy.
- Trunk-based development; ADR for cross-cutting changes.

## Consequences
Clean backend swap later; a heavier ops footprint than a single process. Revisit at end of P1.
