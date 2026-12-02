"""MCP server entrypoint for the fab plane (requires the `mcp` extra).
 
Default deny: the server starts only with a pinned caller identity (`WL_MCP_AGENT`) and authorizes
each call against `mcp_fab.policy` and, when `WL_OPA_URL` is set, OPA (`mcp/fab/policy/fab.rego`).
A request naming any other agent is refused.
"""

from mcp_fab.opa import build_authorizer
from mcp_fab.policy import pinned_agent
from mcp_fab.tools import TOOL_SCHEMAS, FabServices, dispatch  # noqa: F401


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    agent = pinned_agent()  # raises before the server opens if identity is missing or unknown
    authorize = build_authorizer(agent)  # pinned identity, plus OPA when WL_OPA_URL is set   
    app = FastMCP("waferloop-fab")
    svc = FabServices()  # tables/models are loaded by the deployment, never by agents

    @app.tool()
    def run_tool(agent: str, tool: str, args: dict) -> dict:
        return dispatch(svc, agent, tool, args, authorize=authorize)

    app.run()


if __name__ == "__main__":
    main()
