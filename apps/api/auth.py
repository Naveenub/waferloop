"""AuthN/Z for the P7 API: Keycloak OIDC bearer tokens plus OpenFGA in front of tenant endpoints.

`require(permission, ...)` is a FastAPI dependency. The checks run in this order, each fails closed:

1. The OIDC settings must be configured (`WL_OIDC_ISSUER`, `WL_OIDC_AUDIENCE`), else 503.
2. `Authorization: Bearer <access token>` must verify (`authz.verify_token`: signature against the realm JWKS, issuer, 
   audience, expiry, `tenant_id`), else 401.
3. `authz.authorize` must allow it: the role grants the permission, the token's tenant is the path's `{tenant_id}`, and 
   when a resource is named OpenFGA says yes, else 403. Every decision goes to the audit log when `WL_AUDIT_PATH` is set.

Responses carry fixed texts only: no exception message, claim or deny reason reaches the caller (the reason is in the 
audit record).

Environment:
    WL_OIDC_ISSUER         the `iss` the realm puts in tokens (required)
    WL_OIDC_AUDIENCE       `aud` the API accepts (default waferloop-api)
    WL_OIDC_JWKS_URL       where this process reads the realm keys (default <issuer>/protocol/openid-connect/certs)
    WL_OIDC_BROWSER_URL    realm URL the browser reaches, for the UI sign-in (default: the issuer)
    WL_OIDC_WEB_CLIENT_ID  public PKCE client of the UI (default waferloop-web)
    WL_OPENFGA_URL, WL_OPENFGA_STORE_ID, WL_OPENFGA_MODEL_ID
                           from ConfigMap `openfga-ids`; unset = every resource-level check denied
    WL_AUDIT_PATH, WL_AUDIT_HMAC_KEY, WL_AUDIT_REQUIRED   see data/audit_events.py
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from audit_events import audit_from_env
from authz import OpenFga, Principal, authorize, verify_token
from fastapi import Depends, HTTPException, Request

log = logging.getLogger("waferloop.api.auth")

MAX_TOKEN_CHARS = 8192
OIDC_PATH = "/protocol/openid-connect"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    audience: str
    jwks_url: str
    browser_realm_url: str
    web_client_id: str


def oidc_config() -> OidcConfig | None:
    """None when the issuer is not configured: the API then refuses every protected request."""
    issuer = _env("WL_OIDC_ISSUER").rstrip("/")
    audience = _env("WL_OIDC_AUDIENCE", "waferloop-api")
    if not issuer or not audience:
        return None
    return OidcConfig(
        issuer=issuer,
        audience=audience,
        jwks_url=_env("WL_OIDC_JWKS_URL") or f"{issuer}{OIDC_PATH}/certs",
        browser_realm_url=(_env("WL_OIDC_BROWSER_URL") or issuer).rstrip("/"),
        web_client_id=_env("WL_OIDC_WEB_CLIENT_ID", "waferloop-web"),
    )


def browser_origin() -> str | None:
    """http(s) origin of the realm the browser talks to, for CSP connect-src (None if unset/odd)."""
    cfg = oidc_config()
    if cfg is None:
        return None
    u = urlsplit(cfg.browser_realm_url)
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or any(c in cfg.browser_realm_url for c in " ;,'\"")
    ):
        return None
    return f"{u.scheme}://{u.netloc}"


def openfga() -> OpenFga | None:
    url, store, model = (
        _env(n) for n in ("WL_OPENFGA_URL", "WL_OPENFGA_STORE_ID", "WL_OPENFGA_MODEL_ID")
    )
    return OpenFga(url, store, model) if url and store and model else None


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=300, timeout=5)


def signing_key(token: str, cfg: OidcConfig):  # noqa: ANN201 - jwt.PyJWK
    """The realm key that signed `token`. PyJWKClientError: unknown key; other errors: JWKS down."""
    client = _jwks_client(cfg.jwks_url)
    client.get_jwk_set()  # cached; failing here means the realm is unreachable, not a bad token
    return client.get_signing_key_from_jwt(token)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def principal(request: Request) -> Principal:
    """Dependency: the verified caller. 401 without a valid token, 503 if auth is not set up."""
    cfg = oidc_config()
    if cfg is None:
        raise HTTPException(status_code=503, detail="authentication is not configured")
    parts = request.headers.get("authorization", "").split(" ")
    if (
        len(parts) != 2
        or parts[0].lower() != "bearer"
        or not parts[1]
        or len(parts[1]) > MAX_TOKEN_CHARS
    ):
        raise _unauthorized("bearer token required")
    token = parts[1]
    try:
        key = signing_key(token, cfg)
    except jwt.PyJWKClientError:
        raise _unauthorized("invalid token") from None
    except Exception:  # noqa: BLE001 - JWKS unreachable: fail closed, but say so
        log.exception("JWKS fetch failed")
        raise HTTPException(status_code=503, detail="identity provider unavailable") from None
    try:
        return verify_token(token, key, cfg.issuer, cfg.audience)
    except (jwt.PyJWTError, ValueError):
        raise _unauthorized("invalid token") from None


def require(
    permission: str, *, relation: str | None = None, resource_param: str | None = None
) -> Callable[..., Principal]:
    """Dependency factory for routes with a `{tenant_id}` path parameter.

    `resource_param` names a path parameter holding a project id; with it the caller also needs `relation` (e.g. can_view) 
    on `project:<id>` in OpenFGA.
    """
    if (relation is None) != (resource_param is None):
        raise ValueError("relation and resource_param go together")

    def dep(request: Request, p: Principal = Depends(principal)) -> Principal:  # noqa: B008
        try:
            audit = audit_from_env()
        except Exception:  # noqa: BLE001 - missing config or an unusable path: no audit writer, no access
            log.exception("audit log is not usable")
            raise HTTPException(status_code=503, detail="audit log is not configured") from None
        resource = f"project:{request.path_params[resource_param]}" if resource_param else None
        ok = authorize(
            p,
            permission,
            resource_tenant=str(request.path_params["tenant_id"]),
            resource=resource,
            relation=relation,
            fga=openfga(),
            audit=audit,
        )
        if not ok:
            raise HTTPException(status_code=403, detail="forbidden")
        return p

    return dep
