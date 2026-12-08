"""RBAC: Keycloak (OIDC) identity + roles, OpenFGA for per-resource permissions (README: Identity).

`verify_token` checks signature, issuer, audience and expiry of a Keycloak access token (needs the
`auth` extra). `authorize` is default deny: the role must grant the permission, the tenant claim
must match the resource's tenant, and for resource-level checks OpenFGA must also say yes. Any
OpenFGA error, timeout or non-boolean answer denies.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"design:read", "fab:read"}),
    "engineer": frozenset({"design:read", "design:run", "fab:read", "fab:analyze"}),
    "approver": frozenset({"design:read", "fab:read", "release:approve", "excursion:confirm"}),
    "auditor": frozenset({"audit:read"}),
    "tenant_admin": frozenset({"design:read", "fab:read", "tenant:admin", "audit:read"}),
}


# Characters OpenFGA treats as syntax (`#` userset, `:` type separator, `*` wildcard) or whitespace
# must never reach a tuple key through a token claim or a caller-supplied resource id.
_FGA_ID = re.compile(r"[A-Za-z0-9_.@-]{1,128}")
_FGA_OBJECT = re.compile(r"[a-z_]{1,64}:[A-Za-z0-9_.@-]{1,128}")


@dataclass(frozen=True)
class Principal:
    sub: str
    tenant_id: str
    roles: frozenset[str]


def verify_token(token: str, key, issuer: str, audience: str) -> Principal:
    """Raise on any failure. `key` is a PEM public key or a jwt.PyJWK from the realm's JWKS."""
    import jwt  # PyJWT

    # PyJWT skips the issuer check when issuer is None and fails on audience=None only by accident:
    # an unset config value must never weaken verification.
    if not issuer or not audience:
        raise ValueError("issuer and audience must be configured")
    claims = jwt.decode(
        token,
        key.key if hasattr(key, "key") else key,
        algorithms=["RS256", "ES256"],  # never "none" or HS*
        issuer=issuer,
        audience=audience,
        options={"require": ["exp", "iss", "aud", "sub"]},
    )
    # Keycloak marks ID and refresh tokens with typ ID / Refresh; only access tokens (Bearer) pass.
    if claims.get("typ", "Bearer") != "Bearer":
        raise ValueError("not an access token")
    tenant = claims.get("tenant_id")
    if not tenant or not isinstance(tenant, str):
        raise ValueError("token has no string tenant_id claim")
    sub = claims["sub"]
    if not isinstance(sub, str) or not _FGA_ID.fullmatch(sub):
        raise ValueError("token sub is not a plain identifier")
    ra = claims.get("realm_access", {})
    if not isinstance(ra, dict):
        raise ValueError("malformed realm_access")
    roles = ra.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
        raise ValueError("malformed realm_access.roles")
    return Principal(sub, tenant, frozenset(roles))


Post = Callable[[str, dict, float], object]


def _http_post(url: str, body: dict, timeout: float) -> object:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - operator-set URL
        return json.loads(r.read())


class OpenFga:
    def __init__(
        self, url: str, store_id: str, model_id: str, timeout=2.0, post: Post = _http_post
    ):
        self._url = f"{url.rstrip('/')}/stores/{store_id}/check"
        self._model, self._timeout, self._post = model_id, timeout, post

    def check(self, user: str, relation: str, obj: str) -> bool:
        body = {
            "authorization_model_id": self._model,
            "tuple_key": {"user": user, "relation": relation, "object": obj},
        }
        try:
            r = self._post(self._url, body, self._timeout)
        except Exception:  # noqa: BLE001 - fail closed
            return False
        return isinstance(r, dict) and r.get("allowed") is True


def authorize(
    p: Principal,
    permission: str,
    *,
    resource_tenant: str,
    resource: str | None = None,
    relation: str | None = None,
    fga: OpenFga | None = None,
) -> bool:
    """`resource`+`relation` (e.g. project:p1, can_edit) additionally require an OpenFGA grant."""
    if p.tenant_id != resource_tenant:
        return False
    if not any(permission in ROLE_PERMISSIONS.get(r, frozenset()) for r in p.roles):
        return False
    if resource is None:
        return True
    if fga is None or relation is None:
        return False  # a resource check was asked for but cannot be made: deny
    if not _FGA_OBJECT.fullmatch(resource) or not _FGA_ID.fullmatch(p.sub):
        return False
    return fga.check(f"user:{p.sub}", relation, resource)
