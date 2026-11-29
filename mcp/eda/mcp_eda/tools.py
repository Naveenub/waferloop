"""MCP tool surface for the design plane. One tool per FlowBackend method, JSON-schema'd.

Policy hook: every call passes through `authorize` (OPA in production) before dispatch.
"""

from collections.abc import Callable

from adapters.contract import AnalogBackend, FlowBackend, StageResult

TOOL_SCHEMAS: dict[str, dict] = {
    "lint": {"rtl": "list[str]", "top": "str", "cfg": "dict"},
    "synthesize": {"rtl": "list[str]", "top": "str", "cfg": "dict"},
    "place_route": {"netlist": "str", "cfg": "dict"},
    "sta": {"db": "str", "cfg": "dict"},
    "drc": {"gds": "str", "cfg": "dict"},
    "lvs": {"gds": "str", "netlist": "str", "cfg": "dict"},
    "simulate": {"rtl": "list[str]", "tb": "str", "cfg": "dict"},
    "formal": {"rtl": "list[str]", "props": "str", "cfg": "dict"},
    # analog plane (AnalogBackend)
    "spice": {"netlist": "str", "cfg": "dict"},
    "xschem_netlist": {"sch": "str", "cfg": "dict"},
    "openram": {"config": "str", "cfg": "dict"},
}

Authorizer = Callable[[str, str, dict], bool]  # (agent, tool, args) -> allowed


def deny_all(agent: str, tool: str, args: dict) -> bool:
    return False


def dispatch(
    backend: FlowBackend | AnalogBackend,
    agent: str,
    tool: str,
    args: dict,
    authorize: Authorizer = deny_all,
) -> StageResult:
    if tool not in TOOL_SCHEMAS:
        raise KeyError(f"unknown tool {tool}")
    if set(args) != set(TOOL_SCHEMAS[tool]):
        raise ValueError(f"bad args for {tool}: expected {sorted(TOOL_SCHEMAS[tool])}")
    if not authorize(agent, tool, args):
        raise PermissionError(f"agent {agent} not permitted to call {tool}")
    return getattr(backend, tool)(**args)
