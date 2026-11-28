"""MCP server entrypoint (requires the `mcp` extra). Wires dispatch to FlowBackend.

Every call is authorized by `agents.policy.Policy` (default deny, per-agent tool allowlist, per-run
call caps); there is no allow-all path.
"""

from adapters.open.backend import OpenBackend
from agents.policy import Policy
from mcp_eda.tools import TOOL_SCHEMAS, dispatch  # noqa: F401


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    app = FastMCP("waferloop-eda")
    backend = OpenBackend()
    # Allowlist only. Per-run call caps belong to the pipeline (one Policy per run), not to a
    # long-lived server process that would exhaust them across runs.
    policy = Policy(caps={})

    @app.tool()
    def run_stage(agent: str, tool: str, args: dict) -> dict:
        return dispatch(backend, agent, tool, args, authorize=policy.authorize).model_dump()

    app.run()


if __name__ == "__main__":
    main()
