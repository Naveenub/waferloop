"""OPA wiring for the fab MCP server (README: OPA for agent policy).

`build_authorizer` always applies the pinned-identity check from `mcp_fab.policy`. When
`WL_OPA_URL` is set, OPA must also allow the call (both must say yes). Any OPA error, timeout or
non-boolean answer denies. `WL_OPA_REQUIRED=1` refuses to start without OPA. Only argument names
go to OPA, never values (they may be customer process data). Each decision goes to the audit log
when `WL_AUDIT_PATH` is set.

`python -m mcp_fab.opa export` prints the OPA data document from `POLICY`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping

from mcp_fab.policy import POLICY, pinned_authorizer

OPA_URL_ENV = "WL_OPA_URL"
OPA_REQUIRED_ENV = "WL_OPA_REQUIRED"
AUDIT_PATH_ENV = "WL_AUDIT_PATH"
DECISION_PATH = "v1/data/waferloop/fab/allow"

Post = Callable[[str, dict, float], object]  # (url, body, timeout) -> decoded JSON


def _http_post(url: str, body: dict, timeout: float) -> object:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - operator-set URL
        return json.loads(r.read())


def opa_authorizer(url: str, pinned: str, timeout: float = 2.0, post: Post = _http_post):
    endpoint = f"{url.rstrip('/')}/{DECISION_PATH}"

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        body = {
            "input": {"agent": claimed, "pinned": pinned, "tool": tool, "arg_names": sorted(args)}
        }
        try:
            result = post(endpoint, body, timeout)
        except Exception:  # noqa: BLE001 - fail closed on any transport or decode error
            return False
        return isinstance(result, dict) and result.get("result") is True

    return authorize


def _required(value: str | None) -> bool:
    """`WL_OPA_REQUIRED` fails closed: any spelling of "yes" requires OPA, and an unrecognised
    value is an error, not a silent "no" (it used to start without OPA for `true`)."""
    v = (value or "").strip().lower()
    if v in ("", "0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    raise RuntimeError(f"{OPA_REQUIRED_ENV}={value!r} must be 1/true/yes/on or 0/false/no/off")


def build_authorizer(
    agent: str,
    env: Mapping[str, str] | None = None,
    post: Post = _http_post,
    audit=None,
):
    env = os.environ if env is None else env
    local = pinned_authorizer(agent)
    url = env.get(OPA_URL_ENV, "").strip()
    if not url and _required(env.get(OPA_REQUIRED_ENV)):
        raise RuntimeError(f"{OPA_REQUIRED_ENV}=1 but {OPA_URL_ENV} is not set")
    remote = opa_authorizer(url, agent, post=post) if url else None
    if audit is None and env.get(AUDIT_PATH_ENV):
        from audit_log import AuditLog

        key = env.get("WL_AUDIT_HMAC_KEY", "").encode() or None
        audit = AuditLog(env[AUDIT_PATH_ENV], key=key).append

    def authorize(claimed: str, tool: str, args: dict) -> bool:
        ok = local(claimed, tool, args) and (remote is None or remote(claimed, tool, args))
        if audit is not None:
            audit(
                actor=f"agent:{claimed}",
                action="mcp.fab.call",
                resource=tool,
                outcome="allow" if ok else "deny",
                detail={"pinned": agent, "arg_names": sorted(args), "opa": remote is not None},
            )
        return ok

    return authorize


def export_data() -> dict:
    return {"fab_tools": {a: sorted(t) for a, t in sorted(POLICY.items())}}


if __name__ == "__main__":
    if sys.argv[1:] != ["export"]:
        sys.exit("usage: python -m mcp_fab.opa export")
    print(json.dumps(export_data(), indent=2))
