"""Which agent may call which tool (blueprint section 12; OPA later, this is the dev stand-in)."""

from __future__ import annotations

POLICY: dict[str, frozenset[str]] = {
    "signoff_fixer": frozenset({"place_route"}),
    "testbench": frozenset({"simulate"}),
    "formal": frozenset({"formal"}),
    "flow_tuner": frozenset({"synthesize", "place_route"}),
}


def authorize(agent: str, tool: str, args: dict) -> bool:
    return tool in POLICY.get(agent, frozenset())
