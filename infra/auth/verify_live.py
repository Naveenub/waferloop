"""Get a real Keycloak token and run `authz.verify_token` against the live JWKS (P5 deploy check).

KC_URL is where this process reaches Keycloak (port-forward or in-cluster); WL_OIDC_ISSUER is the
issuer the API is configured with. They differ outside the cluster because the realm's `iss` is
fixed by KC_HOSTNAME. The JWKS is fetched from KC_URL, never from the discovery document.
Exit 0 only if the good token verifies and every tampered variant is refused.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data"))
import jwt  # noqa: E402
from authz import verify_token  # noqa: E402

ISSUER_DEFAULT = "http://keycloak.wl-identity:8080/realms/waferloop"


def fetch_token(base: str, client: str, secret: str, user: str, password: str) -> str:
    body = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": client,
            "client_secret": secret,
            "username": user,
            "password": password,
        }
    ).encode()
    url = f"{base}/protocol/openid-connect/token"
    with urllib.request.urlopen(url, body, timeout=10) as r:  # noqa: S310 - operator URL
        return json.loads(r.read())["access_token"]


def _refused(token: str, key, issuer: str, audience: str) -> bool:
    try:
        verify_token(token, key, issuer, audience)
    except (jwt.PyJWTError, ValueError):
        return True
    return False


def main() -> int:
    env = os.environ
    kc = env.get("KC_URL", "http://keycloak.wl-identity:8080").rstrip("/")
    realm = f"{kc}/realms/{env.get('KC_REALM', 'waferloop')}"
    issuer = env.get("WL_OIDC_ISSUER", ISSUER_DEFAULT)
    audience = env.get("WL_OIDC_AUDIENCE", "waferloop-api")
    token = fetch_token(
        realm,
        audience,
        env.get("KC_CLIENT_SECRET", "waferloop-dev-secret"),
        env.get("KC_USER", "dev-engineer"),
        env.get("KC_PASSWORD", "waferloop-dev"),
    )
    key = jwt.PyJWKClient(f"{realm}/protocol/openid-connect/certs").get_signing_key_from_jwt(token)
    p = verify_token(token, key, issuer, audience)
    assert (p.sub, p.tenant_id) == (env.get("KC_USER", "dev-engineer"), "acme"), p
    assert "engineer" in p.roles, p
    head, payload, sig = token.split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    forged["tenant_id"] = "other"
    bad_payload = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    checks = {
        "wrong audience": _refused(token, key, issuer, "not-this-api"),
        "wrong issuer": _refused(token, key, issuer + "-x", audience),
        "tampered payload": _refused(f"{head}.{bad_payload}.{sig}", key, issuer, audience),
    }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'}  refused: {name}")
    print(f"ok    verified live token: sub={p.sub} tenant={p.tenant_id} roles={sorted(p.roles)}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
