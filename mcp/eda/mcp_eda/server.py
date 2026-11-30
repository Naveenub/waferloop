"""MCP server entrypoint (requires the `mcp` extra). Wires dispatch to FlowBackend.

Default deny: the server starts only with a pinned caller identity (`WL_MCP_AGENT`) and authorizes
each call against `agents.policy` (tool allow-list plus per-run call caps). The `agent` field in a
request body is never trusted: a request naming any other agent is refused.
"""

import os

from adapters.open.analog import AnalogBackend
from mcp_eda.tools import TOOL_SCHEMAS, dispatch  # noqa: F401

AGENT_ENV = "WL_MCP_AGENT"


def make_authorizer(agent: str):
    from agents.policy import ALLOWED_TOOLS, Policy

    if agent not in ALLOWED_TOOLS:
        raise RuntimeError(f"{AGENT_ENV}={agent!r} is not in the tool policy")
    policy = Policy()

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        return claimed == agent and policy.authorize(agent, tool, args)

    return authorize


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    agent = os.environ.get(AGENT_ENV, "").strip()
    if not agent:
        raise RuntimeError(f"{AGENT_ENV} is not set; refusing to start without a caller identity")
    authorize = make_authorizer(agent)    
    app = FastMCP("waferloop-eda")
    backend = AnalogBackend()

    @app.tool()
    def run_stage(agent: str, tool: str, args: dict) -> dict:
        return dispatch(backend, agent, tool, args, authorize=authorize).model_dump()

    app.run()


if __name__ == "__main__":
    main()
