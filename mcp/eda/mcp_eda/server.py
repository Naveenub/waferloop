"""MCP server entrypoint (requires the `mcp` extra). Wires dispatch to FlowBackend."""

from adapters.open.analog import AnalogBackend
from mcp_eda.tools import TOOL_SCHEMAS, dispatch  # noqa: F401


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    app = FastMCP("waferloop-eda")
    backend = AnalogBackend()

    @app.tool()
    def run_stage(agent: str, tool: str, args: dict) -> dict:
        return dispatch(backend, agent, tool, args, authorize=lambda *_: True).model_dump()

    app.run()


if __name__ == "__main__":
    main()
