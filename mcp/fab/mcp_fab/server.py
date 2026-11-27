"""MCP server entrypoint for the fab plane (requires the `mcp` extra)."""

from mcp_fab.tools import TOOL_SCHEMAS, FabServices, dispatch  # noqa: F401


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    app = FastMCP("waferloop-fab")
    svc = FabServices()  # tables/models are loaded by the deployment, never by agents

    @app.tool()
    def run_tool(agent: str, tool: str, args: dict) -> dict:
        return dispatch(svc, agent, tool, args, authorize=lambda *_: True)

    app.run()


if __name__ == "__main__":
    main()
