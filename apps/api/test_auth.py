"""AuthN/Z in front of the tenant endpoints.

Tokens are signed with a throwaway RSA key and the JWKS and OpenFGA servers are stubbed, so this proves the wiring, not a
live Keycloak/OpenFGA (see docs/phase-7-checklist.md).
"""

import json
import time
from pathlib import Path

import pytest

jwt = pytest.importorskip("jwt")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from apps.api import auth  # noqa: E402
from apps.api.main import app  # noqa: E402

ISS, AUD = "https://kc.test/realms/waferloop", "waferloop-api"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)
client = TestClient(app)


def tok(**over):
    c = {"sub": "u1", "iss": ISS, "aud": AUD, "exp": time.time() + 60, "tenant_id": "acme",
         "realm_access": {"roles": ["engineer"]}}  # fmt: skip
    c.update(over)
    return jwt.encode({k: v for k, v in c.items() if v is not None}, KEY, algorithm="RS256")


def hdr(**over):
    return {"Authorization": f"Bearer {tok(**over)}"}


class FakeFga:
    def __init__(self, allowed=True):
        self.allowed, self.asked = allowed, []

    def check(self, user, relation, obj):
        self.asked.append((user, relation, obj))
        return self.allowed


@pytest.fixture(autouse=True)
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv("WL_OIDC_ISSUER", ISS)
    monkeypatch.delenv("WL_OIDC_AUDIENCE", raising=False)
    monkeypatch.setenv("WL_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("WL_AUDIT_REQUIRED", raising=False)
    monkeypatch.setattr(auth, "signing_key", lambda token, cfg: PUB)
    fga = FakeFga()
    monkeypatch.setattr(auth, "openfga", lambda: fga)
    return fga


def test_every_tenant_route_is_guarded():
    """A route under /v1/tenants/ or /v1/me must depend on `principal` (or on `require`)."""
    seen = 0
    for r in app.routes:
        if isinstance(r, APIRoute) and (r.path.startswith("/v1/tenants/") or r.path == "/v1/me"):
            seen += 1
            calls = [d.call for d in r.dependant.dependencies]
            assert auth.principal in calls or any(
                getattr(c, "__qualname__", "").startswith("require.") for c in calls
            ), r.path
    assert seen >= 3


def test_public_routes_stay_public():
    for path in ("/healthz", "/v1/pdks", "/v1/checklists", "/"):
        assert client.get(path).status_code == 200, path


def test_no_token_or_bad_scheme_is_401():
    bad = ["", "Bearer", "Basic abc", "Bearer a b", "Bearer " + "x" * 9000]
    for h in [{}, *({"Authorization": v} for v in bad)]:
        r = client.get("/v1/me", headers=h)
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer", h


def test_forged_expired_wrong_issuer_audience_and_untyped_tokens_are_401():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"sub": "u1", "iss": ISS, "aud": AUD, "exp": time.time() + 60,
                         "tenant_id": "acme"}, other, algorithm="RS256")  # fmt: skip
    bad = [
        forged,
        tok(exp=time.time() - 5),
        tok(iss="https://evil"),
        tok(aud="other"),
        tok(tenant_id=None),
        tok(typ="ID"),
        jwt.encode({"sub": "u1"}, None, algorithm="none"),
    ]
    for t in bad:
        assert client.get("/v1/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_error_bodies_do_not_leak_reasons():
    r = client.get("/v1/me", headers=hdr(aud="other"))
    assert r.json() == {"detail": "invalid token"}


def test_me_returns_verified_claims():
    r = client.get("/v1/me", headers=hdr())
    assert r.status_code == 200
    assert r.json() == {"sub": "u1", "tenant_id": "acme", "roles": ["engineer"]}


def test_unconfigured_oidc_refuses_everything(monkeypatch):
    monkeypatch.delenv("WL_OIDC_ISSUER")
    assert client.get("/v1/me", headers=hdr()).status_code == 503
    assert client.get("/v1/auth/config").status_code == 503
    assert client.get("/healthz").status_code == 200


def test_jwks_outage_is_503_not_401(monkeypatch):
    def down(token, cfg):
        raise OSError("connection refused")

    monkeypatch.setattr(auth, "signing_key", down)
    assert client.get("/v1/me", headers=hdr()).status_code == 503


def test_unknown_signing_key_is_401(monkeypatch):
    def unknown(token, cfg):
        raise jwt.PyJWKClientError("no key")

    monkeypatch.setattr(auth, "signing_key", unknown)
    assert client.get("/v1/me", headers=hdr()).status_code == 401


def test_project_needs_role_tenant_and_openfga(configured):
    url = "/v1/tenants/acme/projects/demo"
    assert client.get(url, headers=hdr()).json() == {"tenant_id": "acme", "project_id": "demo"}
    assert configured.asked == [("user:u1", "can_view", "project:demo")]
    assert client.get("/v1/tenants/other/projects/demo", headers=hdr()).status_code == 403  # tenant
    assert (
        client.get(url, headers=hdr(realm_access={"roles": ["auditor"]})).status_code == 403
    )  # role
    configured.allowed = False
    assert client.get(url, headers=hdr()).status_code == 403  # OpenFGA says no


def test_openfga_unconfigured_or_failing_denies(monkeypatch):
    url = "/v1/tenants/acme/projects/demo"
    monkeypatch.setattr(auth, "openfga", lambda: None)
    assert client.get(url, headers=hdr()).status_code == 403
    boom = auth.OpenFga("http://x", "s", "m", post=lambda *a: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(auth, "openfga", lambda: boom)
    assert client.get(url, headers=hdr()).status_code == 403


def test_hostile_ids_never_reach_openfga(configured):
    for pid in ("a%23b", "a%3Ab", "a%2Ab", "a%20b", "x" * 129):
        r = client.get(f"/v1/tenants/acme/projects/{pid}", headers=hdr())
        assert r.status_code in (403, 422), pid
    assert configured.asked == []


def test_audit_read_is_tenant_scoped_and_needs_auditor(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("WL_AUDIT_PATH", str(path))
    rows = [{"seq": i + 1, "ts": "t", "tenant_id": t, "actor": "user:x", "action": "data.insert",
             "resource": f"r{i}", "outcome": "ok", "detail": {}, "prev": "p", "hash": "h"}
            for i, t in enumerate(["acme", "other", "acme", "acme"])]  # fmt: skip
    lines = [json.dumps(r) for r in rows]
    path.write_text(
        "\n".join([*lines[:3], "not json", lines[3]]) + "\n"
    )  # a torn line mid-file is skipped
    aud = {"realm_access": {"roles": ["auditor"]}}
    assert client.get("/v1/tenants/acme/audit", headers=hdr()).status_code == 403  # engineer
    r = client.get("/v1/tenants/acme/audit", headers=hdr(**aud))
    assert r.status_code == 200
    got = [x["resource"] for x in r.json()]
    assert got[:3] == ["r0", "r2", "r3"] and "r1" not in got  # other tenant's row is never returned
    assert all(x["tenant_id"] == "acme" and "hash" not in x for x in r.json())
    # the reads above were themselves audited (a deny for the engineer, an allow for the auditor)
    assert [(x["outcome"], x["detail"]["reason"]) for x in r.json()[3:5]] == [
        ("deny", "no_permission"),
        ("allow", "role"),
    ]
    assert len(client.get("/v1/tenants/acme/audit?limit=2", headers=hdr(**aud)).json()) == 2
    assert (
        client.get("/v1/tenants/other/audit", headers=hdr(**aud)).status_code == 403
    )  # cross-tenant
    assert client.get("/v1/tenants/acme/audit?limit=0", headers=hdr(**aud)).status_code == 422


def test_every_decision_is_audited_and_unwritable_audit_denies(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("WL_AUDIT_PATH", str(path))
    client.get("/v1/tenants/acme/projects/demo", headers=hdr())
    client.get("/v1/tenants/other/projects/demo", headers=hdr())
    recs = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["outcome"], r["detail"]["reason"]) for r in recs] == [
        ("allow", "fga"),
        ("deny", "tenant_mismatch"),
    ]
    assert "tok" not in path.read_text() and "eyJ" not in path.read_text()  # no token material
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv(
        "WL_AUDIT_PATH", str(blocker / "audit.jsonl")
    )  # parent is a file: cannot be created
    assert client.get("/v1/tenants/acme/projects/demo", headers=hdr()).status_code == 503
    monkeypatch.setattr(auth, "audit_from_env", lambda: lambda **kw: 1 / 0)  # writer that raises
    assert client.get("/v1/tenants/acme/projects/demo", headers=hdr()).status_code == 403


def test_required_audit_without_config_is_503(monkeypatch):
    monkeypatch.setenv("WL_AUDIT_REQUIRED", "1")
    monkeypatch.delenv("WL_AUDIT_PATH")
    assert client.get("/v1/tenants/acme/projects/demo", headers=hdr()).status_code == 503


def test_auth_config_and_csp_allow_only_the_realm_origin(monkeypatch):
    monkeypatch.setenv("WL_OIDC_BROWSER_URL", "http://localhost:18080/realms/waferloop")
    c = client.get("/v1/auth/config").json()
    assert c["client_id"] == "waferloop-web"
    assert (
        c["token_endpoint"]
        == "http://localhost:18080/realms/waferloop/protocol/openid-connect/token"
    )
    csp = client.get("/").headers["content-security-policy"]
    assert "connect-src 'self' http://localhost:18080;" in csp and "default-src 'none'" in csp
    monkeypatch.setenv("WL_OIDC_BROWSER_URL", "javascript:alert(1)")
    assert "connect-src 'self';" in client.get("/").headers["content-security-policy"]


def test_ui_signs_in_with_pkce_and_never_writes_api_text_as_html():
    """Source-level checks on the Next.js UI (apps/web): the build output is not needed to run the Python tests."""
    web = Path(__file__).resolve().parents[1] / "web"
    src = {
        p: p.read_text(encoding="utf-8")
        for d in ("lib", "components", "app")
        for p in (web / d).rglob("*.ts*")
    }
    text = "\n".join(src.values())
    for needle in (
        'code_challenge_method: "S256"',
        "code_verifier",
        'headers.set("Authorization", "Bearer "',
    ):
        assert needle in text, needle
    for banned in ("innerHTML", "dangerouslySetInnerHTML", "localStorage", "eval("):
        assert banned not in text, banned
    assert 'sessionStorage.setItem("access' not in text  # the access token stays in memory
    assert "sessionStorage.setItem(KEY" in text and "access_token" in text
