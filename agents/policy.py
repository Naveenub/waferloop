"""Tool-call policy for agents (blueprint section 12).

Default deny: an agent may call only the tools listed for it, and each tool has a per-run call cap (the cost cap for 
sweeps). Pass `Policy().authorize` as the `authorize` hook of `mcp_eda.tools.dispatch`. The allow-list is also enforced 
by OPA (`mcp/eda/policy/eda.rego`): give `Policy` a `remote` authorizer, or use `Policy.from_env()` (`WL_OPA_URL`, 
`WL_OPA_REQUIRED`). The caps stay here because OPA is stateless. Agent names come from the caller today; once the MCP 
server has sessions they must come from the authenticated session, not from the request body.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping

# Spec, planner and reviewer have no tools by design: the spec agent only writes YAML for a human to approve, the planner  
# only chooses gates and bounds, and the reviewer is read-only (blueprint section 9).
ALLOWED_TOOLS: dict[str, frozenset[str]] = {
    "planner": frozenset(),
    "spec": frozenset(),
    "rtl": frozenset({"lint"}),
    "rtl_fix": frozenset({"synthesize"}),
    "testbench": frozenset({"simulate"}),
    "mutation": frozenset({"simulate"}),  # own call cap, so a mutant sweep cannot starve the loop
    "flow_tuner": frozenset({"place_route"}),
    # P2 verify plane. Each agent gets exactly the tools its loop calls, nothing broader.
    "signoff_fixer": frozenset({"place_route"}),  # search runs and the confirming run
    "formal": frozenset({"formal"}),  # prove runs and the cover (vacuity) runs
    "ppa_sweep": frozenset({"synthesize", "place_route"}),  # bounded by its own Budget as well
    "reviewer": frozenset(),
}
DEFAULT_CAPS: dict[str, int] = {
    "place_route": 8,
    "synthesize": 12,
    "simulate": 12,
    "lint": 12,
    "formal": 16,
} 


class Policy:
    def __init__(
        self,
        allowed: dict[str, frozenset[str]] | None = None,
        caps: dict[str, int] | None = None,
        remote: Callable[[str, str, dict], bool] | None = None,
    ) -> None:
        self.remote = remote
        self.allowed = ALLOWED_TOOLS if allowed is None else allowed
        self.caps = DEFAULT_CAPS if caps is None else caps
        self.calls: Counter[tuple[str, str]] = Counter()
        self.denied: list[tuple[str, str, str]] = []

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, post=None, **kw) -> Policy:
        """Policy backed by OPA when `WL_OPA_URL` is set; raises if `WL_OPA_REQUIRED` and unset."""
        from mcp_eda.opa import _http_post, remote_from_env

        return cls(remote=remote_from_env(None, env, post or _http_post), **kw)

    def authorize(self, agent: str, tool: str, args: dict) -> bool:
        if tool not in self.allowed.get(agent, frozenset()):
            self.denied.append((agent, tool, "not allowed"))
            return False
        cap = self.caps.get(tool)  # no entry: uncapped
        if cap is not None and self.calls[(agent, tool)] >= cap:
            self.denied.append((agent, tool, "call cap reached"))
            return False
        # Before counting, so a call OPA denies does not use up the cap. Fails closed in the client.
        if self.remote is not None and not self.remote(agent, tool, args):
            self.denied.append((agent, tool, "opa denied"))
            return False
        self.calls[(agent, tool)] += 1
        return True
