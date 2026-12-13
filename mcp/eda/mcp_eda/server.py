"""MCP server entrypoint (requires the `mcp` extra). Wires dispatch to FlowBackend.

Default deny: the server starts only with a pinned caller identity (`WL_MCP_AGENT`) and authorizes each call against 
`agents.policy` (tool allow-list plus per-run call caps) and, when `WL_OPA_URL` is set, OPA (`mcp_eda.opa`; 
`WL_OPA_REQUIRED=1` refuses to start without it). The `agent` field in a request body is never trusted: a request naming any 
other agent is refused. Host paths in a request must lie under `WL_MCP_PATH_ROOTS` (os.pathsep separated); unset means the 
server does not start.
"""

import os

from adapters.open.analog import AnalogBackend
from mcp_eda.tools import TOOL_SCHEMAS, dispatch, guard_from_env  # noqa: F401

AGENT_ENV = "WL_MCP_AGENT"


def make_authorizer(agent: str, env=None, post=None):
    from agents.policy import ALLOWED_TOOLS, Policy
    from mcp_eda.opa import _http_post, build_authorizer

    if agent not in ALLOWED_TOOLS:
        raise RuntimeError(f"{AGENT_ENV}={agent!r} is not in the tool policy")
    return build_authorizer(agent, Policy().authorize, env=env, post=post or _http_post)


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    agent = os.environ.get(AGENT_ENV, "").strip()
    if not agent:
        raise RuntimeError(f"{AGENT_ENV} is not set; refusing to start without a caller identity")
    authorize = make_authorizer(agent)
    guard = guard_from_env()  # raises before the server opens when WL_MCP_PATH_ROOTS is unset
    app = FastMCP("waferloop-eda")
    backend = AnalogBackend()

    @app.tool()
    def run_stage(agent: str, tool: str, args: dict) -> dict:
        return dispatch(backend, agent, tool, args, authorize=authorize, guard=guard).model_dump()

    app.run()


if __name__ == "__main__":
    main()
