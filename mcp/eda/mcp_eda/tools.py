"""MCP tool surface for the design plane. One tool per FlowBackend method, JSON-schema'd.

Policy hook: every call passes through `authorize` (OPA in production) before dispatch.
"""

import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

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
PathGuard = Callable[[str, dict], None]  # (tool, args) -> raises PermissionError

# Arguments that name host files or directories. The backend copies whatever it is given into the
# sandbox work dir, so over MCP these must be confined to operator-approved roots (PT-10).
PATH_ARGS: dict[str, tuple[str, ...]] = {
    "lint": ("rtl",), "synthesize": ("rtl",), "place_route": ("netlist",), "sta": ("db",),
    "drc": ("gds",), "lvs": ("gds", "netlist"), "simulate": ("rtl", "tb"),
    "formal": ("rtl", "props"), "spice": ("netlist",), "xschem_netlist": ("sch",),
    "openram": ("config",),
}  # fmt: skip
MAX_STR, MAX_LIST = 4_096, 1_024
ROOTS_ENV = "WL_MCP_PATH_ROOTS"


def _check_types(tool: str, args: dict) -> None:
    for name, kind in TOOL_SCHEMAS[tool].items():
        v = args[name]
        ok = (
            (kind == "str" and isinstance(v, str) and len(v) <= MAX_STR)
            or (kind == "dict" and isinstance(v, dict))
            or (
                kind == "list[str]"
                and isinstance(v, list)
                and 0 < len(v) <= MAX_LIST
                and all(isinstance(x, str) and len(x) <= MAX_STR for x in v)
            )
        )
        if not ok:
            raise ValueError(f"bad args for {tool}: {name} must be {kind} (bounded)")
    inc = args.get("cfg", {}).get("include_dirs", [])
    if not (isinstance(inc, list) and len(inc) <= 64 and all(isinstance(x, str) for x in inc)):
        raise ValueError(f"bad args for {tool}: cfg.include_dirs must be a short list of strings")


def make_path_guard(roots: Iterable[str | Path]) -> PathGuard:
    """Every host path an agent names must resolve (symlinks followed) inside one of `roots`.
    No roots means every path argument is refused: fail closed."""
    real = [os.path.realpath(r) for r in roots if str(r).strip()]

    def inside(p: str) -> bool:
        if "\0" in p:
            return False
        p = p[len("file://") :] if p.startswith("file://") else p
        full = os.path.realpath(p)
        return any(os.path.commonpath([full, r]) == r for r in real)

    def guard(tool: str, args: dict) -> None:
        named: list[str] = []
        for k in PATH_ARGS.get(tool, ()):
            v = args[k]
            named += v if isinstance(v, list) else [v]
        named += args.get("cfg", {}).get("include_dirs", [])
        for p in named:
            if not inside(p):
                raise PermissionError(f"path for {tool} is outside the approved roots")

    return guard


def guard_from_env(env: Mapping[str, str] | None = None) -> PathGuard:
    env = os.environ if env is None else env
    roots = [r for r in env.get(ROOTS_ENV, "").split(os.pathsep) if r.strip()]
    if not roots:
        raise RuntimeError(f"{ROOTS_ENV} is not set; refusing to serve host paths from anywhere")
    return make_path_guard(roots)


def deny_all(agent: str, tool: str, args: dict) -> bool:
    return False


def dispatch(
    backend: FlowBackend | AnalogBackend,
    agent: str,
    tool: str,
    args: dict,
    authorize: Authorizer = deny_all,
    guard: PathGuard | None = None,
) -> StageResult:
    """`guard` confines host paths; the MCP server always passes one. In-process callers
    (agent graphs) pass none because their paths come from trusted code, not from a request."""
    if tool not in TOOL_SCHEMAS:
        raise KeyError(f"unknown tool {tool}")
    if not isinstance(args, dict):
        raise ValueError(f"bad args for {tool}: not an object")
    # Authorize first so an unpermitted caller learns nothing about the schema (as in mcp_fab).
    if not authorize(agent, tool, args):
        raise PermissionError(f"agent {agent} not permitted to call {tool}")
    if set(args) != set(TOOL_SCHEMAS[tool]):
        raise ValueError(f"bad args for {tool}: expected {sorted(TOOL_SCHEMAS[tool])}")
    _check_types(tool, args)
    if guard is not None:
        guard(tool, args)
    return getattr(backend, tool)(**args)
