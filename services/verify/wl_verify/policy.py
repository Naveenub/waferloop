"""Which agent may call which tool (blueprint section 12; OPA later, this is the dev stand-in).

Single source of truth is `agents.policy.ALLOWED_TOOLS`, the same table the MCP server enforces, so
the P2 eval exercises the production allowlist instead of a private copy that can drift from it.
Stateless: per-run call caps live in `agents.policy.Policy`.
"""

from __future__ import annotations

from agents.policy import ALLOWED_TOOLS

POLICY = ALLOWED_TOOLS


def authorize(agent: str, tool: str, args: dict) -> bool:
    return tool in ALLOWED_TOOLS.get(agent, frozenset())
