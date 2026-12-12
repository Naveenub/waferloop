"""OPA wiring for the EDA MCP server and the agent graphs (same rules as `mcp_fab.opa`).

When `WL_OPA_URL` is set OPA must allow every call, on top of the local allow-list and call caps.
Any OPA error, timeout or non-boolean answer denies. `WL_OPA_REQUIRED=1` refuses to start without
OPA. Only argument names go to OPA, never values. `WL_AUDIT_PATH` logs each server decision.

`python -m mcp_eda.opa export` prints the OPA data document from `agents.policy.ALLOWED_TOOLS`.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from collections.abc import Callable, Mapping

OPA_URL_ENV = "WL_OPA_URL"
OPA_REQUIRED_ENV = "WL_OPA_REQUIRED"
AUDIT_PATH_ENV = "WL_AUDIT_PATH"
DECISION_PATH = "v1/data/waferloop/eda/allow"

Post = Callable[[str, dict, float], object]  # (url, body, timeout) -> decoded JSON
Authorizer = Callable[[str, str, dict], bool]


def _http_post(url: str, body: dict, timeout: float) -> object:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - operator-set URL
        return json.loads(r.read())


def opa_authorizer(
    url: str, pinned: str | None = None, timeout: float = 2.0, post: Post = _http_post
) -> Authorizer:
    """`pinned` is the server's process identity; None (in-process graphs) pins to the caller."""
    endpoint = f"{url.rstrip('/')}/{DECISION_PATH}"

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        body = {
            "input": {
                "agent": claimed,
                "pinned": claimed if pinned is None else pinned,
                "tool": tool,
                "arg_names": sorted(args),
            }
        }
        try:
            result = post(endpoint, body, timeout)
        except Exception:  # noqa: BLE001 - fail closed on any transport or decode error
            return False
        return isinstance(result, dict) and result.get("result") is True

    return authorize


def _required(value: str | None) -> bool:
    v = (value or "").strip().lower()
    if v in ("", "0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    raise RuntimeError(f"{OPA_REQUIRED_ENV}={value!r} must be 1/true/yes/on or 0/false/no/off")


def remote_from_env(
    pinned: str | None = None, env: Mapping[str, str] | None = None, post: Post = _http_post
) -> Authorizer | None:
    """OPA authorizer from the environment; None only when OPA is neither set nor required."""
    import os

    env = os.environ if env is None else env
    url = env.get(OPA_URL_ENV, "").strip()
    if not url:
        if _required(env.get(OPA_REQUIRED_ENV)):
            raise RuntimeError(f"{OPA_REQUIRED_ENV}=1 but {OPA_URL_ENV} is not set")
        return None
    return opa_authorizer(url, pinned, post=post)


def build_authorizer(
    agent: str,
    local: Authorizer,
    env: Mapping[str, str] | None = None,
    post: Post = _http_post,
    audit=None,
) -> Authorizer:
    """Server authorizer: pinned identity, then OPA, then `local` (which counts calls toward caps,
    so it runs last and a call OPA denies does not use up the cap)."""
    import os

    env = os.environ if env is None else env
    remote = remote_from_env(agent, env, post)
    if audit is None and env.get(AUDIT_PATH_ENV):
        from audit_log import AuditLog

        key = env.get("WL_AUDIT_HMAC_KEY", "").encode() or None
        audit = AuditLog(env[AUDIT_PATH_ENV], key=key).append

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        ok = claimed == agent and (remote is None or remote(claimed, tool, args))
        ok = ok and local(claimed, tool, args)
        if audit is not None:
            audit(
                actor=f"agent:{claimed}",
                action="mcp.eda.call",
                resource=tool,
                outcome="allow" if ok else "deny",
                detail={"pinned": agent, "arg_names": sorted(args), "opa": remote is not None},
            )
        return ok

    return authorize


def export_data() -> dict:
    from agents.policy import ALLOWED_TOOLS

    return {"eda_tools": {a: sorted(t) for a, t in sorted(ALLOWED_TOOLS.items())}}


if __name__ == "__main__":
    if sys.argv[1:] != ["export"]:
        sys.exit("usage: python -m mcp_eda.opa export")
    print(json.dumps(export_data(), indent=2))
