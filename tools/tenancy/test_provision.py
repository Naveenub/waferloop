import json

import pytest

from tools.tenancy import provision as p


def _by_kind(bundle, kind):
    return [m for m in bundle.manifests if m["kind"] == kind]


@pytest.mark.parametrize("bad", ["", "A", "-a", "a-", "a--b", "x" * 31, "a_b", "data", "default"])
def test_bad_slugs_rejected(bad):
    with pytest.raises(ValueError):
        p.validate_slug(bad)


def test_names_are_per_tenant_and_disjoint():
    a, b = p.render_tenant("acme"), p.render_tenant("globex")
    assert a.namespace != b.namespace and a.namespace == "wl-t-acme"
    assert not set(a.buckets) & set(b.buckets)
    assert a.qdrant_collection != b.qdrant_collection
    assert not set(a.key_refs.values()) & set(b.key_refs.values())


def test_namespace_enforces_restricted_pod_security():
    ns = _by_kind(p.render_tenant("acme"), "Namespace")[0]
    assert ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"


def test_default_deny_both_directions_with_no_rules():
    pols = {m["metadata"]["name"]: m for m in _by_kind(p.render_tenant("acme"), "NetworkPolicy")}
    d = pols["default-deny-all"]["spec"]
    assert d["podSelector"] == {} and set(d["policyTypes"]) == {"Ingress", "Egress"}
    assert "ingress" not in d and "egress" not in d


def test_no_policy_allows_another_tenant_or_the_internet():
    for m in _by_kind(p.render_tenant("acme"), "NetworkPolicy"):
        text = json.dumps(m["spec"])
        assert "ipBlock" not in text
        assert "wl-t-" not in text  # no rule names any tenant namespace, including its own
        for rule in m["spec"].get("egress", []):
            for t in rule.get("to", []):
                ns = t.get("namespaceSelector", {}).get("matchLabels", {})
                assert ns.get("kubernetes.io/metadata.name") in (None, "kube-system", "wl-data")
                assert t != {"namespaceSelector": {}}


def test_data_plane_egress_limited_to_three_apps_and_ports():
    pol = next(
        m
        for m in _by_kind(p.render_tenant("acme"), "NetworkPolicy")
        if m["metadata"]["name"] == "allow-dns-and-data-plane"
    )
    data = pol["spec"]["egress"][1]
    assert {x["port"] for x in data["ports"]} == {5432, 8333, 6333, 6334}
    assert data["to"][0]["podSelector"]["matchExpressions"][0]["values"] == [
        "postgres",
        "seaweedfs",
        "qdrant",
    ]


def test_quota_covers_disk_and_compute_and_defaults_exist():
    b = p.render_tenant("acme", p.Quota(storage="5Gi"))
    hard = _by_kind(b, "ResourceQuota")[0]["spec"]["hard"]
    assert hard["requests.storage"] == "5Gi"
    assert {"requests.cpu", "limits.memory", "limits.ephemeral-storage", "pods"} <= set(hard)
    assert _by_kind(b, "LimitRange")


def test_service_account_has_no_token():
    assert (
        _by_kind(p.render_tenant("acme"), "ServiceAccount")[0]["automountServiceAccountToken"]
        is False
    )


def test_s3_identity_is_bucket_scoped_only():
    b = p.render_tenant("acme")
    acts = b.s3_identity["actions"]
    assert acts and all(":" in a for a in acts)
    assert not any(a.split(":")[0] == "Admin" for a in acts)
    assert {a.split(":")[1] for a in acts} == set(b.buckets)
    assert not any("globex" in a for a in acts)


def test_secrets_not_in_manifests_and_not_repr_leaked():
    b = p.render_tenant("acme")
    blob = b.manifests_yaml()
    for s in (b.secrets.s3_secret_key, b.secrets.qdrant_api_key, b.secrets.s3_access_key):
        assert s not in blob
    assert b.secrets.s3_secret_key not in repr(b) and b.secrets.s3_secret_key not in repr(b.secrets)


def test_secrets_are_unique_per_tenant():
    a, b = p.new_secrets("acme"), p.new_secrets("acme")
    assert a.s3_secret_key != b.s3_secret_key and a.qdrant_api_key != b.qdrant_api_key


def test_collection_matches_sop_qdrant_naming():
    from fab_analytics.sop_qdrant import _TENANT

    for slug in ("acme", "a-b-c"):
        tenant_id = slug.replace("-", "_")
        assert _TENANT.match(tenant_id)
        assert p.qdrant_collection(slug) == f"sop_{tenant_id}"


def test_qdrant_claim_names_only_own_collection():
    iso = p.qdrant_isolation("acme")
    assert [c["collection"] for c in iso["jwt_claim"]["access"]] == ["sop_acme"]
    assert iso["requires"]["service.jwt_rbac"] is True


def test_merge_s3_config_keeps_others_and_replaces_same_tenant():
    base = json.dumps({"identities": [{"name": "waferloop", "actions": ["Admin"]}]})
    a1 = p.render_tenant("acme").s3_identity
    once = p.merge_s3_config(base, a1)
    a2 = p.render_tenant("acme").s3_identity
    twice = json.loads(p.merge_s3_config(once, a2))
    names = [i["name"] for i in twice["identities"]]
    assert names.count("tenant-acme") == 1 and "waferloop" in names
    assert p.merge_s3_config("", a1)


def test_bucket_script_is_idempotent_shape():
    s = p.make_buckets_script(p.bucket_names("acme"))
    assert s.count("head-bucket") == 2 and "|| aws" in s and s.startswith("set -e")


def test_cli_writes_manifests_not_secrets(tmp_path, capsys):
    assert p.main(["acme", "--out", str(tmp_path)]) == 0
    assert {f.name for f in tmp_path.iterdir()} == {"tenant.yaml", "buckets.sh", "refs.json"}
    secret = json.loads(capsys.readouterr().out)["qdrant_api_key"]
    assert all(secret not in f.read_text() for f in tmp_path.iterdir())
