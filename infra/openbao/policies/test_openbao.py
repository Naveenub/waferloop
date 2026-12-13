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
