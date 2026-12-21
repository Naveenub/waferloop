"""Static checks on the Keycloak realm and OpenFGA model (neither server is run here)."""

import json
from pathlib import Path

from authz import ROLE_PERMISSIONS

HERE = Path(__file__).parent


def test_realm_roles_match_authz_roles():
    realm = json.loads((HERE / "keycloak-realm.json").read_text())
    assert {r["name"] for r in realm["roles"]["realm"]} == set(ROLE_PERMISSIONS)
    client = realm["clients"][0]
    assert not client["publicClient"] and not client["implicitFlowEnabled"]
    assert not client["directAccessGrantsEnabled"] and realm["sslRequired"] == "all"
    assert {"tenant_id", "audience"} <= {m["name"] for m in client["protocolMappers"]}


def test_web_client_is_a_public_pkce_client_for_the_api_audience():
    realm = json.loads((HERE / "keycloak-realm.json").read_text())
    web = next(c for c in realm["clients"] if c["clientId"] == "waferloop-web")
    assert web["publicClient"] and web["standardFlowEnabled"]  # authorization code only ...
    assert not web["implicitFlowEnabled"] and not web["directAccessGrantsEnabled"]
    assert (
        not web["serviceAccountsEnabled"] and "secret" not in web
    )  # ... and no secret in a browser
    assert web["attributes"]["pkce.code.challenge.method"] == "S256"
    maps = {m["name"]: m for m in web["protocolMappers"]}
    assert (
        maps["audience"]["config"]["included.client.audience"] == "waferloop-api"
    )  # token is for the API
    assert maps["tenant_id"]["config"]["claim.name"] == "tenant_id"
    for u in web["redirectUris"] + web["webOrigins"]:  # no bare wildcard origin
        assert u.startswith("https://") and u != "*"


def test_tenant_id_is_declared_in_the_user_profile():
    # Keycloak >= 24 drops attributes that the user profile does not declare, so the tenant_id
    # mapper would emit nothing. Only admins may view or set it: a user must not pick their tenant.
    realm = json.loads((HERE / "keycloak-realm.json").read_text())
    (prov,) = realm["components"]["org.keycloak.userprofile.UserProfileProvider"]
    cfg = json.loads(prov["config"]["kc.user.profile.config"][0])
    attrs = {a["name"]: a for a in cfg["attributes"]}
    assert {"username", "email", "firstName", "lastName", "tenant_id"} <= set(attrs)
    t = attrs["tenant_id"]
    assert t["permissions"] == {"view": ["admin"], "edit": ["admin"]}
    assert t["required"] == {"roles": ["admin"]}


def _refs(node):
    if isinstance(node, dict):
        if "computedUserset" in node and "relation" in node["computedUserset"]:
            yield node["computedUserset"]["relation"]
        for v in node.values():
            yield from _refs(v)
    elif isinstance(node, list):
        for v in node:
            yield from _refs(v)


def test_openfga_model_references_resolve():
    model = json.loads((HERE / "openfga-model.json").read_text())
    assert model["schema_version"] == "1.1"
    types = {t["type"]: t for t in model["type_definitions"]}
    for t in types.values():
        rels = t.get("relations", {})
        for r, d in rels.items():
            assert all(ref in rels or ref in types["tenant"]["relations"] for ref in _refs(d)), r
            if d == {"this": {}}:  # directly assignable: needs its type restriction
                assert r in t["metadata"]["relations"]
    assert {"can_view", "can_edit", "can_approve"} <= set(types["project"]["relations"])


def test_realm_clients_have_no_comment_keys():
    # Keycloak rejects unknown fields on import and then does not start.
    realm = json.loads((Path(__file__).parent / "keycloak-realm.json").read_text())
    assert not [k for c in realm["clients"] for k in c if k.startswith("_")]
