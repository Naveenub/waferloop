"""Default-deny tool policy for the knowledge MCP server.

Same rules as `mcp_fab.policy`: an agent may call only the tools listed for it, every tool is
read-only, and the caller's identity is pinned for the whole server process (`WL_MCP_AGENT`, one
server per agent). A request that names any other agent is refused.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

POLICY: dict[str, frozenset[str]] = {
    "sop_copilot": frozenset({"knowledge_search"}),
}

AGENT_ENV = "WL_MCP_AGENT"


def pinned_agent(env: Mapping[str, str] | None = None, table: Mapping | None = None) -> str:
    """The agent this server instance speaks for. Fails closed: unset or unknown is an error."""
    agent = (os.environ if env is None else env).get(AGENT_ENV, "").strip()
    known = POLICY if table is None else table
    if not agent:
        raise RuntimeError(f"{AGENT_ENV} is not set; refusing to start without a caller identity")
    if agent not in known:
        raise RuntimeError(f"{AGENT_ENV}={agent!r} is not in the tool policy: {sorted(known)}")
    return agent


def pinned_authorizer(agent: str, table: Mapping | None = None):
    """Authorizer that ignores the request's claimed agent and applies the pinned one."""
    allowed = POLICY if table is None else table

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        if claimed != agent:  # identity comes from the process, not the request body
            return False
        return tool in allowed.get(agent, frozenset())

    return authorize
