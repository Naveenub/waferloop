"""Tool-call policy for agents (stand-in for OPA, blueprint section 12).

Default deny: an agent may call only the tools listed for it, and each tool has a per-run call cap
(the cost cap for sweeps). Pass `Policy().authorize` as the `authorize` hook of
`mcp_eda.tools.dispatch`.
Agent names come from the caller today; once the MCP server has sessions they must come from the
authenticated session, not from the request body.
"""

from __future__ import annotations

from collections import Counter

# Spec and reviewer have no tools by design: the spec agent only writes YAML for a human to approve,
# and the reviewer is read-only (blueprint section 9).
ALLOWED_TOOLS: dict[str, frozenset[str]] = {
    "spec": frozenset(),
    "rtl": frozenset({"lint"}),
    "rtl_fix": frozenset({"synthesize"}),
    "testbench": frozenset({"simulate"}),
    # flow_tuner sweeps synthesize (once per clock period) and then place_route per point
    "flow_tuner": frozenset({"synthesize", "place_route"}),
    # P2 verify and signoff: each agent gets exactly the tool its loop calls, nothing else
    "formal": frozenset({"formal"}),
    "signoff_fixer": frozenset({"place_route"}),
    "reviewer": frozenset(),
}
# place_route 16 covers the sweep's default 12 runs (wl_verify.ppa_sweep.Budget) with headroom;
# the fixer needs at most max_iters + 1 confirming run.
DEFAULT_CAPS: dict[str, int] = {
    "place_route": 16,
    "synthesize": 12,
    "simulate": 12,
    "lint": 12,
    "formal": 12,
}


class Policy:
    def __init__(
        self,
        allowed: dict[str, frozenset[str]] | None = None,
        caps: dict[str, int] | None = None,
    ) -> None:
        self.allowed = ALLOWED_TOOLS if allowed is None else allowed
        self.caps = DEFAULT_CAPS if caps is None else caps
        self.calls: Counter[tuple[str, str]] = Counter()
        self.denied: list[tuple[str, str, str]] = []

    def authorize(self, agent: str, tool: str, args: dict) -> bool:
        if tool not in self.allowed.get(agent, frozenset()):
            self.denied.append((agent, tool, "not allowed"))
            return False
        cap = self.caps.get(tool)  # no entry: uncapped
        if cap is not None and self.calls[(agent, tool)] >= cap:
            self.denied.append((agent, tool, "call cap reached"))
            return False
        self.calls[(agent, tool)] += 1
        return True
