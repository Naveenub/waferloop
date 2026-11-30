"""MCP server entrypoint for the fab plane (requires the `mcp` extra).
 
Default deny: the server starts only with a pinned caller identity (`WL_MCP_AGENT`) and authorizes
each call against `mcp_fab.policy`. A request naming any other agent is refused.
"""

from mcp_fab.policy import pinned_agent, pinned_authorizer
from mcp_fab.tools import TOOL_SCHEMAS, FabServices, dispatch  # noqa: F401


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    agent = pinned_agent()  # raises before the server opens if identity is missing or unknown
    authorize = pinned_authorizer(agent)    
    app = FastMCP("waferloop-fab")
    svc = FabServices()  # tables/models are loaded by the deployment, never by agents

    @app.tool()
    def run_tool(agent: str, tool: str, args: dict) -> dict:
        return dispatch(svc, agent, tool, args, authorize=authorize)

    app.run()


if __name__ == "__main__":
    main()
