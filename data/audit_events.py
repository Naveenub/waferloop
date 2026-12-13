"""Approval and data-access events for the audit log (P5).

`AuditLog.append` takes any strings, so the shape of an event is fixed here instead:

    approval.<kind>   a named human decided something (spec approval, excursion confirm/reject)
    data.<operation>  a tenant-data access check or write (authorize, insert, ...)

Records hold names and ids, never payloads or secrets: detail values must be short scalars (or lists of them), and a key 
that looks like a payload or a credential is refused. A refused event raises, and every caller treats that like a failed 
audit write (no record, no action).

`audit_from_env` builds the writer the same way `mcp_fab.opa` does (`WL_AUDIT_PATH`, `WL_AUDIT_HMAC_KEY`); 
`WL_AUDIT_REQUIRED=1` makes a missing path or key an error.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

Audit = Callable[..., dict]

MAX_STR = 256
APPROVAL_OUTCOMES = frozenset({"approved", "confirmed", "rejected"})
DATA_OUTCOMES = frozenset({"allow", "deny", "ok"})
_FORBIDDEN_KEYS = frozenset(
    {
        "payload",
        "body",
        "content",
        "value",
        "values",
        "data",
        "password",
        "secret",
        "token",
        "key",
        "credential",
        "credentials",
        "authorization",
    }
)


def _check_detail(detail: Mapping[str, object] | None) -> dict:
    out: dict = {}
    for k, v in (detail or {}).items():
        if not isinstance(k, str) or k.lower() in _FORBIDDEN_KEYS:
            raise ValueError(f"audit detail key {k!r} is not allowed")
        for x in v if isinstance(v, (list, tuple)) else [v]:
            if x is not None and not isinstance(x, (str, int, float, bool)):
                raise ValueError(f"audit detail {k!r} must be a scalar or a list of scalars")
            if isinstance(x, str) and len(x) > MAX_STR:
                raise ValueError(f"audit detail {k!r} is longer than {MAX_STR} characters")
        out[k] = list(v) if isinstance(v, (list, tuple)) else v
    return out


def _short(name: str, value: str) -> str:
    if not value or not value.strip() or len(value) > MAX_STR:
        raise ValueError(f"audit {name} must be 1-{MAX_STR} characters")
    return value


def approval(
    audit: Audit,
    *,
    actor: str,
    kind: str,
    resource: str,
    outcome: str,
    tenant_id: str | None = None,
    detail: Mapping[str, object] | None = None,
) -> dict:
    """Record a human decision. `actor` must be `user:<id>`: an agent cannot approve."""
    if not actor.startswith("user:") or not actor[5:].strip():
        raise ValueError("an approval is made by a named human: actor must be user:<id>")
    if outcome not in APPROVAL_OUTCOMES:
        raise ValueError(f"approval outcome must be one of {sorted(APPROVAL_OUTCOMES)}")
    return audit(
        actor=_short("actor", actor),
        action=f"approval.{_short('kind', kind)}",
        resource=_short("resource", resource),
        outcome=outcome,
        tenant_id=tenant_id,
        detail=_check_detail(detail),
    )


def data_access(
    audit: Audit,
    *,
    actor: str,
    operation: str,
    resource: str,
    outcome: str,
    tenant_id: str | None = None,
    detail: Mapping[str, object] | None = None,
) -> dict:
    """Record a check on, or a write to, tenant data. Names and ids only, never rows."""
    if outcome not in DATA_OUTCOMES:
        raise ValueError(f"data-access outcome must be one of {sorted(DATA_OUTCOMES)}")
    return audit(
        actor=_short("actor", actor),
        action=f"data.{_short('operation', operation)}",
        resource=_short("resource", resource),
        outcome=outcome,
        tenant_id=tenant_id,
        detail=_check_detail(detail),
    )


def _required(value: str | None) -> bool:
    v = (value or "").strip().lower()
    if v in ("", "0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    raise RuntimeError(f"WL_AUDIT_REQUIRED={value!r} must be 1/true/yes/on or 0/false/no/off")


def audit_from_env(env: Mapping[str, str] | None = None) -> Audit | None:
    """The `AuditLog.append` of `WL_AUDIT_PATH`, or None when unset and not required."""
    env = os.environ if env is None else env
    path = env.get("WL_AUDIT_PATH", "").strip()
    key = env.get("WL_AUDIT_HMAC_KEY", "").encode() or None
    if _required(env.get("WL_AUDIT_REQUIRED")) and (not path or key is None):
        raise RuntimeError("WL_AUDIT_REQUIRED=1 needs WL_AUDIT_PATH and WL_AUDIT_HMAC_KEY")
    if not path:
        return None
    from audit_log import AuditLog

    return AuditLog(path, key=key).append
