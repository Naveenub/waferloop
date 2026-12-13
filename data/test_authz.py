import time

import pytest
from authz import OpenFga, Principal, authorize, verify_token

jwt = pytest.importorskip("jwt")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

ISS, AUD = "https://kc/realms/waferloop", "waferloop-api"


def _key():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = k.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return k, pub


def _tok(k, **over):
    c = {"sub": "u1", "iss": ISS, "aud": AUD, "exp": time.time() + 60, "tenant_id": "t1",
         "realm_access": {"roles": ["engineer"]}}  # fmt: skip
    c.update(over)
    return jwt.encode({a: b for a, b in c.items() if b is not None}, k, algorithm="RS256")


def test_verify_token_accepts_good_and_rejects_bad():
    k, pub = _key()
    p = verify_token(_tok(k), pub, ISS, AUD)
    assert p == Principal("u1", "t1", frozenset({"engineer"}))
    _, other_pub = _key()
    for bad in (
        lambda: verify_token(_tok(k), other_pub, ISS, AUD),  # wrong signing key
        lambda: verify_token(_tok(k, exp=time.time() - 5), pub, ISS, AUD),  # expired
        lambda: verify_token(_tok(k, iss="https://evil"), pub, ISS, AUD),
        lambda: verify_token(_tok(k, aud="other"), pub, ISS, AUD),
        lambda: verify_token(_tok(k, tenant_id=None), pub, ISS, AUD),  # no tenant
        lambda: verify_token(jwt.encode({"sub": "u1"}, None, algorithm="none"), pub, ISS, AUD),
        lambda: verify_token(jwt.encode({"sub": "u1"}, "x" * 32, algorithm="HS256"), pub, ISS, AUD),
    ):
        with pytest.raises(Exception):  # noqa: B017
            bad()


def test_role_and_tenant_checks():
    eng = Principal("u1", "t1", frozenset({"engineer"}))
    assert authorize(eng, "design:run", resource_tenant="t1")
    assert not authorize(eng, "release:approve", resource_tenant="t1")  # role lacks it
    assert not authorize(eng, "design:run", resource_tenant="t2")  # cross-tenant
    assert not authorize(Principal("u", "t1", frozenset({"unknown"})), "design:read",
                         resource_tenant="t1")  # fmt: skip
    assert not authorize(Principal("u", "t1", frozenset()), "design:read", resource_tenant="t1")


def test_openfga_is_required_for_resource_checks_and_fails_closed():
    eng = Principal("u1", "t1", frozenset({"engineer"}))
    seen = {}

    def post(url, body, t):
        seen.update(url=url, body=body)
        return {"allowed": True}

    fga = OpenFga("http://fga/", "S", "M", post=post)
    kw = dict(resource_tenant="t1", resource="project:p1", relation="can_edit")
    assert authorize(eng, "design:run", fga=fga, **kw)
    assert seen["url"] == "http://fga/stores/S/check"
    assert seen["body"]["tuple_key"] == {
        "user": "user:u1",
        "relation": "can_edit",
        "object": "project:p1",
    }
    assert not authorize(eng, "design:run", **kw)  # no client: deny
    for bad in ({"allowed": "true"}, {}, None, []):
        assert not authorize(
            eng, "design:run", fga=OpenFga("http://f", "S", "M", post=lambda *_, b=bad: b), **kw
        )

    def boom(*_):
        raise TimeoutError

    assert not authorize(eng, "design:run", fga=OpenFga("http://f", "S", "M", post=boom), **kw)
    # OpenFGA cannot widen what the role forbids
    assert not authorize(eng, "release:approve", fga=fga, **kw)


def test_pentest_unset_config_and_non_access_tokens_are_refused():
    """PT-02: issuer=None used to skip the issuer check; ID/refresh tokens were accepted."""
    k, pub = _key()
    evil = _tok(k, iss="https://evil/realms/x")
    for iss, aud in ((None, AUD), ("", AUD), (ISS, None), (ISS, "")):
        with pytest.raises(ValueError):
            verify_token(evil, pub, iss, aud)
    for typ in ("ID", "Refresh", "Offline"):
        with pytest.raises(ValueError):
            verify_token(_tok(k, typ=typ), pub, ISS, AUD)
    assert verify_token(_tok(k, typ="Bearer"), pub, ISS, AUD).sub == "u1"
    for bad in ({"tenant_id": ["t1"]}, {"sub": "a#member"}, {"realm_access": ["x"]},
                {"realm_access": {"roles": "engineer"}}):  # fmt: skip
        with pytest.raises((ValueError, TypeError)):
            verify_token(_tok(k, **bad), pub, ISS, AUD)


def test_pentest_openfga_tuple_injection_is_refused():
    """PT-03: `#`, `:` and `*` in a subject or resource id must never reach a tuple key."""
    seen = []
    fga = OpenFga("http://x", "s", "m", post=lambda u, b, t: seen.append(b) or {"allowed": True})
    p = Principal("u1", "t1", frozenset({"engineer"}))
    kw = {"resource_tenant": "t1", "relation": "can_edit", "fga": fga}
    for res in ("project:p1#viewer", "project:*", "project:p1 ", "p1", "project:a:b"):
        assert not authorize(p, "design:run", resource=res, **kw)
    assert not authorize(Principal("u1#x", "t1", frozenset({"engineer"})), "design:run",
                         resource="project:p1", **kw)  # fmt: skip
    assert not seen
    assert authorize(p, "design:run", resource="project:p1", **kw) and len(seen) == 1


def test_pentest_tenant_claim_must_be_a_plain_identifier():
    """PT-12: tenant_id flows into audit records and tenant comparisons; refuse odd shapes and role floods."""
    k, pub = _key()
    for tenant in ("t1#x", "t1 ", "a:b", "*", "", "x" * 129, "t\n1"):
        with pytest.raises(ValueError):
            verify_token(_tok(k, tenant_id=tenant), pub, ISS, AUD)
    roles = {"roles": ["engineer"] * 65}
    with pytest.raises(ValueError):
        verify_token(_tok(k, realm_access=roles), pub, ISS, AUD)
    assert verify_token(_tok(k, tenant_id="acme-1.eu"), pub, ISS, AUD).tenant_id == "acme-1.eu"
