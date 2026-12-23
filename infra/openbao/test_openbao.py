"""Static checks for the production OpenBao overlay (infra/openbao). Nothing here starts OpenBao."""

import re
from pathlib import Path

import yaml

HERE = Path(__file__).parent
DOCS = [d for d in yaml.safe_load_all((HERE / "openbao.yaml").read_text()) if d]
KIND = {(d["kind"], d["metadata"]["name"]): d for d in DOCS}
STS = KIND[("StatefulSet", "openbao")]
CFG = KIND[("ConfigMap", "openbao-config")]["data"]["config.hcl"]
POD = STS["spec"]["template"]["spec"]
C = POD["containers"][0]


def test_three_node_raft_with_tls_and_no_dev_mode():
    assert STS["spec"]["replicas"] == 3 and 'storage "raft"' in CFG
    assert CFG.count("retry_join") == 3 and "tls_cert_file" in CFG
    assert "tls_disable" not in CFG and "-dev" not in C["args"]
    assert "BAO_DEV_ROOT_TOKEN_ID" not in str(C)


def test_persistent_hardened_pod_spread_over_nodes():
    assert STS["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "data"
    assert POD["securityContext"]["runAsNonRoot"] is True
    assert C["securityContext"]["readOnlyRootFilesystem"] is True
    assert C["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert POD["automountServiceAccountToken"] is False
    assert "podAntiAffinity" in POD["affinity"]
    assert re.search(r":\d+\.\d+\.\d+$", C["image"]) and not C["image"].endswith(":latest")


def test_network_is_restricted_and_not_in_the_dev_overlay():
    pol = KIND[("NetworkPolicy", "openbao")]["spec"]
    assert pol["policyTypes"] == ["Ingress"] and len(pol["ingress"]) == 2
    assert ("PodDisruptionBudget", "openbao") in KIND
    assert "../openbao" not in (HERE.parent / "k3s" / "kustomization.yaml").read_text()


def test_policies_are_least_privilege_and_match_tenancy_paths():
    import pytest

    from tools.openbao.policy import render
    from tools.tenancy import provision as p

    hcl = render("acme")
    refs = p.key_refs("acme")
    assert 'path "transit/encrypt/' + refs["transit_key"].split("/")[-1] + '"' in hcl
    assert refs["s3_credentials"].rsplit("/", 1)[0] + "/*" in hcl
    assert "__SLUG__" not in hcl and "globex" not in hcl
    with pytest.raises(ValueError):
        render('x"; path "*')
    for f in (HERE / "policies").glob("*.hcl"):
        text = f.read_text()
        assert 'path "*"' not in text and "sudo" not in text and '"delete"' not in text
    rules = lambda n: "\n".join(  # noqa: E731
        ln for ln in (HERE / "policies" / n).read_text().splitlines() if ln.startswith("path")
    )
    eso = rules("external-secrets.hcl")
    assert "transit" not in eso and "update" not in eso and "create" not in eso
    assert "sys/policies" not in rules("platform-admin.hcl")


# ---- auto-unseal, Kubernetes auth, snapshots, ExternalSecrets (P5) ----------------------------------------------------

import yaml as _yaml  # noqa: E402

ROOT = HERE.parents[1]
SNAP = {
    (d["kind"], d["metadata"]["name"]): d
    for d in _yaml.safe_load_all((HERE / "snapshot.yaml").read_text())
    if d
}
ESO_DIR = HERE / "external-secrets"
ESO = [d for d in _yaml.safe_load_all((ESO_DIR / "platform.yaml").read_text()) if d]
SCRIPT = "\n".join(C["args"])


def test_auto_unseal_and_no_secret_in_the_config():
    assert 'seal "transit"' in CFG and 'key_name        = "waferloop-unseal"' in CFG
    assert "shamir" not in CFG.lower()
    # the token and the address are substituted at start from the openbao-unseal Secret; the ConfigMap holds placeholders
    assert "__UNSEAL_TOKEN__" in CFG and "__UNSEAL_ADDR__" in CFG and "hvs." not in CFG
    assert (
        "/unseal/token" in SCRIPT
        and "/tmp/config.hcl" in SCRIPT
        and "exec bao server -config=/tmp/config.hcl" in SCRIPT
    )
    assert {v["name"] for v in POD["volumes"]} >= {"unseal", "sa-token", "tls", "config", "tmp"}
    assert (
        next(v for v in POD["volumes"] if v["name"] == "unseal")["secret"]["secretName"]
        == "openbao-unseal"
    )


def test_pod_addresses_are_substituted_not_left_as_shell_syntax():
    """`$(HOSTNAME)` is not expanded inside a ConfigMap: api_addr/cluster_addr would have been literal text."""
    assert "$(" not in CFG
    assert "__HOSTNAME__" in CFG and "__HOSTNAME__|${HOSTNAME}" in SCRIPT
    for ph in re.findall(r"__[A-Z_]+__", CFG):
        assert ph in SCRIPT, f"placeholder {ph} is never substituted"


def test_kubernetes_auth_reviewer_is_the_pod_token_with_only_auth_delegator():
    sa = KIND[("ServiceAccount", "openbao")]
    assert sa["automountServiceAccountToken"] is False and POD["serviceAccountName"] == "openbao"
    crb = KIND[("ClusterRoleBinding", "openbao-tokenreview")]
    assert crb["roleRef"]["name"] == "system:auth-delegator"
    assert crb["subjects"] == [
        {"kind": "ServiceAccount", "name": "openbao", "namespace": "wl-identity"}
    ]
    assert [
        d for d in DOCS if d["kind"] in ("ClusterRole", "Role")
    ] == []  # nothing else is granted
    proj = next(v for v in POD["volumes"] if v["name"] == "sa-token")["projected"]["sources"]
    assert any("serviceAccountToken" in s for s in proj)
    mount = next(m for m in C["volumeMounts"] if m["name"] == "sa-token")
    assert (
        mount["mountPath"] == "/var/run/secrets/kubernetes.io/serviceaccount"
        and mount["readOnly"] is True
    )


def test_snapshot_cronjob_saves_verifies_uploads_and_never_deletes():
    cj = SNAP[("CronJob", "openbao-snapshot")]["spec"]
    assert cj["concurrencyPolicy"] == "Forbid" and cj["schedule"].split()[1] == "*/6"
    pod = cj["jobTemplate"]["spec"]["template"]["spec"]
    assert (
        pod["automountServiceAccountToken"] is False
        and pod["securityContext"]["runAsNonRoot"] is True
    )
    init, up = pod["initContainers"][0], pod["containers"][0]
    text = init["args"][0]
    assert (
        "role=wl-snapshot" in text
        and "raft snapshot save" in text
        and "raft snapshot inspect" in text
    )
    assert "token revoke -self" in text and "[ -s /snap/openbao.snap ]" in text
    body = up["args"][0]
    assert "rclone copyto" in body and "sha256sum" in body
    assert not re.search(r"rclone (delete|purge|sync|move|deletefile)", body)
    for c in (init, up):
        assert c["securityContext"]["readOnlyRootFilesystem"] is True and c["securityContext"][
            "capabilities"
        ] == {"drop": ["ALL"]}
        assert re.search(r":\d+\.\d+\.\d+$", c["image"])
    tok = next(v for v in pod["volumes"] if v["name"] == "sa-token")["projected"]["sources"][0][
        "serviceAccountToken"
    ]
    assert tok["audience"] == "openbao" and tok["expirationSeconds"] <= 600


def test_snapshot_and_unseal_policies_are_minimal():
    snap = (HERE / "policies" / "snapshot.hcl").read_text()
    assert [ln for ln in snap.splitlines() if ln.startswith("path")] == [
        'path "sys/storage/raft/snapshot" { capabilities = ["read"] }'
    ]
    unseal = [
        ln
        for ln in (HERE / "policies" / "autounseal.hcl").read_text().splitlines()
        if ln.startswith("path")
    ]
    assert len(unseal) == 3 and all("waferloop-unseal" in ln for ln in unseal)
    assert not any("sys/" in ln or "secret/" in ln for ln in unseal)
    kust = (HERE / "kustomization.yaml").read_text()
    assert (
        "snapshot.yaml" in kust
        and "policies/snapshot.hcl" in kust
        and "policies/autounseal.hcl" in kust
    )


def _secret_refs(docs):
    """(namespace, secret name, key or None) for every Secret a pod spec refers to."""

    def walk(n):
        if isinstance(n, dict):
            for k, v in n.items():
                if k == "secretKeyRef":
                    yield (v["name"], v["key"])
                elif k == "secretRef":
                    yield (v["name"], None)
                elif k == "secretName":
                    yield (v, None)
                else:
                    yield from walk(v)
        elif isinstance(n, list):
            for v in n:
                yield from walk(v)

    for d in docs:
        if d["kind"] in ("Deployment", "StatefulSet", "CronJob", "Job", "DaemonSet"):
            for name, key in walk(d["spec"]):
                yield d["metadata"].get("namespace", "default"), name, key


def _k3s_docs():
    for f in sorted((ROOT / "infra/k3s").glob("*.yaml")):
        for d in _yaml.safe_load_all(f.read_text()):
            if d and f.name not in ("kustomization.yaml",):
                yield f.name, d


def test_every_secret_the_platform_reads_has_an_external_secret():
    covered = {
        (e["metadata"]["namespace"], e["spec"]["target"]["name"]): {
            d["secretKey"] for d in e["spec"]["data"]
        }
        for e in ESO
    }
    dev_only = {"openbao-dev"}  # the dev-mode OpenBao pod, not part of the production overlay
    missing = []
    for ns, name, key in _secret_refs(d for _, d in _k3s_docs()):
        if name in dev_only:
            continue
        if (ns, name) not in covered or (key is not None and key not in covered[(ns, name)]):
            missing.append((ns, name, key))
    assert not missing, missing


def test_external_secrets_match_the_dev_secrets_key_for_key():
    dev = {
        (d["metadata"]["namespace"], d["metadata"]["name"]): set(d["stringData"])
        for f, d in _k3s_docs()
        if f == "secrets-dev.yaml" and d["kind"] == "Secret"
    }
    prod = {
        (e["metadata"]["namespace"], e["spec"]["target"]["name"]): {
            x["secretKey"] for x in e["spec"]["data"]
        }
        for e in ESO
    }
    # the dev-mode OpenBao token has no production counterpart
    assert prod == {k: v for k, v in dev.items() if k[1] != "openbao-dev"}


def test_external_secrets_use_the_read_only_store_and_stay_inside_its_policy():
    eso_policy = (HERE / "policies" / "external-secrets.hcl").read_text()
    assert 'path "secret/data/wl/*"' in eso_policy
    for e in ESO:
        assert e["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": "openbao"}
        assert e["spec"]["target"]["creationPolicy"] == "Owner"
        for d in e["spec"]["data"]:
            key = d["remoteRef"]["key"]
            assert key.startswith("wl/platform/") and ".." not in key and "tenants" not in key
    store = next(
        d for d in _yaml.safe_load_all((ESO_DIR / "cluster-secret-store.yaml").read_text()) if d
    )
    v = store["spec"]["provider"]["vault"]
    assert (
        v["server"].startswith("https://") and v["auth"]["kubernetes"]["role"] == "external-secrets"
    )
    assert v["auth"]["kubernetes"]["serviceAccountRef"]["audiences"] == ["openbao"]
    assert "wl-t-" not in str(store["spec"]["conditions"])  # tenants get their own namespaced store


def test_tenant_manifests_and_role_are_scoped_to_the_tenant():
    from tools.openbao import policy as tp
    from tools.tenancy import provision as p

    role = tp.role_body("acme")
    assert role["bound_service_account_namespaces"] == ["wl-t-acme"] == [p.namespace_name("acme")]
    assert role["bound_service_account_names"] == ["tenant-workload"] and role["policies"] == [
        "wl-tenant-acme"
    ]
    assert role["audience"] == "openbao"
    objs = tp.manifests("acme", "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n")
    assert {o["metadata"]["namespace"] for o in objs} == {"wl-t-acme"}
    store = next(o for o in objs if o["kind"] == "SecretStore")
    assert store["spec"]["provider"]["vault"]["auth"]["kubernetes"]["role"] == "wl-tenant-acme"
    refs = p.key_refs("acme")
    for o in (o for o in objs if o["kind"] == "ExternalSecret"):
        assert o["spec"]["secretStoreRef"]["kind"] == "SecretStore"
        for d in o["spec"]["data"]:
            assert "secret/data/" + d["remoteRef"]["key"] in (
                refs["s3_credentials"],
                refs["qdrant_api_key"],
            )
    import pytest

    with pytest.raises(ValueError):
        tp.role_body("a/../b")
    assert "globex" not in str(objs)
