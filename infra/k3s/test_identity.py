"""Static checks that infra/k3s/identity.yaml agrees with the code and config it deploys.

`make infra-validate` checks the schema; the k3s-cluster CI job and `make infra-smoke` run it.
"""

import json
import re
import subprocess
from pathlib import Path

import yaml
from mcp_eda.opa import DECISION_PATH as EDA_DECISION_PATH
from mcp_fab.opa import DECISION_PATH

ROOT = Path(__file__).resolve().parents[2]
DOCS = [d for d in yaml.safe_load_all((Path(__file__).parent / "identity.yaml").read_text()) if d]


def _deploy(name):
    return next(d for d in DOCS if d["kind"] == "Deployment" and d["metadata"]["name"] == name)


def _containers(name):
    spec = _deploy(name)["spec"]["template"]["spec"]
    return spec.get("initContainers", []) + spec["containers"]


def test_every_image_is_pinned():
    for d in DOCS:
        if d["kind"] not in ("Deployment", "Job"):
            continue
        for c in (
            _containers(d["metadata"]["name"])
            if d["kind"] == "Deployment"
            else (d["spec"]["template"]["spec"]["containers"])
        ):
            assert ":" in c["image"] and not c["image"].endswith(":latest"), c["image"]


def test_all_objects_are_in_wl_identity():
    assert {d["metadata"]["namespace"] for d in DOCS} == {"wl-identity"}


def test_each_database_is_created_before_it_is_used():
    uses = {
        "keycloak": "jdbc:postgresql://postgres:5432/keycloak",
        "apicurio": "jdbc:postgresql://postgres:5432/apicurio",
    }
    for name, url in uses.items():
        env = {e["name"]: e.get("value") for c in _containers(name) for e in c.get("env", [])}
        assert url in env.values()
        db = next(e["value"] for e in _containers(name)[0]["env"] if e["name"] == "DB")
        assert url.endswith("/" + db)
    secrets = [
        d for d in yaml.safe_load_all((ROOT / "infra/k3s/secrets-dev.yaml").read_text()) if d
    ]
    uri = next(
        s["stringData"]["OPENFGA_DATASTORE_URI"]
        for s in secrets
        if s["metadata"]["name"] == "openfga-secrets"
    )
    assert uri.split("?")[0].endswith("/openfga")
    assert [e["value"] for e in _containers("openfga")[0]["env"] if e["name"] == "DB"] == [
        "openfga"
    ]


def test_opa_serves_the_package_the_fab_server_queries():
    rego = (ROOT / "mcp/fab/policy/fab.rego").read_text()
    pkg = re.search(r"^package (\S+)", rego, re.M).group(1)
    assert DECISION_PATH == "v1/data/" + pkg.replace(".", "/") + "/allow"
    c = _deploy("opa")["spec"]["template"]["spec"]["containers"][0]
    assert {"/policy/fab.rego", "/policy/data.json"} <= set(c["args"])
    assert "--server" in c["args"] and c["ports"][0]["containerPort"] == 8181
    # Every policy file in args must sit under a mounted volume, or OPA exits at start and the
    # identity rollout in `make infra-apply` never completes.
    spec = _deploy("opa")["spec"]["template"]["spec"]
    assert {"name": "policy", "mountPath": "/policy"} in c["volumeMounts"]
    assert {"name": "policy", "configMap": {"name": "opa-policy"}} in spec["volumes"]
    kust = yaml.safe_load((ROOT / "mcp/fab/kustomization.yaml").read_text())
    files = kust["configMapGenerator"][0]["files"]
    assert files == ["policy/fab.rego", "policy/data.json"]  # not fab_test.rego


def test_opa_also_serves_the_eda_policy():
    rego = (ROOT / "mcp/eda/policy/eda.rego").read_text()
    pkg = re.search(r"^package (\S+)", rego, re.M).group(1)
    assert EDA_DECISION_PATH == "v1/data/" + pkg.replace(".", "/") + "/allow"
    d = _deploy("opa")["spec"]["template"]["spec"]
    c = d["containers"][0]
    assert {"/policy-eda/eda.rego", "/policy-eda/data.json"} <= set(c["args"])
    assert {"name": "policy-eda", "mountPath": "/policy-eda"} in c["volumeMounts"]
    assert {"name": "policy-eda", "configMap": {"name": "opa-policy-eda"}} in d["volumes"]
    kust = yaml.safe_load((ROOT / "mcp/eda/kustomization.yaml").read_text())
    assert kust["configMapGenerator"][0]["files"] == ["policy/eda.rego", "policy/data.json"]
    top = yaml.safe_load((ROOT / "infra/k3s/kustomization.yaml").read_text())
    assert "../../mcp/eda" in top["resources"]


def test_dev_realm_patch_runs_from_the_mounted_script(tmp_path):
    init = next(c for c in _containers("keycloak") if c["name"] == "dev-realm")
    assert init["command"] == [
        "python",
        "/scripts/dev_realm.py",
        "/realm-src/keycloak-realm.json",
        "/import/waferloop-realm.json",
    ]
    auth = yaml.safe_load((ROOT / "infra/auth/kustomization.yaml").read_text())
    gen = next(g for g in auth["configMapGenerator"] if g["name"] == "keycloak-dev-realm")
    assert gen["files"] == ["dev_realm.py"]
    vols = {v["name"]: v for v in _deploy("keycloak")["spec"]["template"]["spec"]["volumes"]}
    assert vols["dev-realm-script"]["configMap"]["name"] == "keycloak-dev-realm"
    src = ROOT / "infra/auth/keycloak-realm.json"
    dst = tmp_path / "out.json"
    subprocess.run(
        ["python3", str(ROOT / "infra/auth/dev_realm.py"), str(src), str(dst)], check=True
    )
    r = json.loads(dst.read_text())
    assert r["sslRequired"] == "external" and "REPLACE-ME" not in dst.read_text()
    assert json.loads(src.read_text())["sslRequired"] == "all"  # the committed realm stays strict
    assert "users" not in json.loads(src.read_text())


def test_dev_user_matches_authz_and_openfga_fixtures():
    from importlib.util import module_from_spec, spec_from_file_location

    from authz import ROLE_PERMISSIONS

    spec = spec_from_file_location("dev_realm", ROOT / "infra/auth/dev_realm.py")
    dev = module_from_spec(spec)
    spec.loader.exec_module(dev)
    realm = json.loads((ROOT / "infra/auth/keycloak-realm.json").read_text())
    (u,) = dev.patch(realm)["users"]
    fx = json.loads((ROOT / "infra/auth/openfga-dev-tuples.json").read_text())["tuples"]
    assert u["id"] == u["username"] == "dev-engineer"  # token `sub` is what OpenFGA is asked about
    assert {"user": "user:" + u["id"], "relation": "member", "object": "tenant:acme"} in fx
    assert u["attributes"]["tenant_id"] == ["acme"]
    assert set(u["realmRoles"]) <= set(ROLE_PERMISSIONS)
    assert u["emailVerified"] and not u.get("requiredActions")  # else password grant is refused


def test_kustomization_lists_the_identity_pieces():
    kust = yaml.safe_load((Path(__file__).parent / "kustomization.yaml").read_text())
    assert {"identity.yaml", "../auth", "../../mcp/fab"} <= set(kust["resources"])
    auth = yaml.safe_load((ROOT / "infra/auth/kustomization.yaml").read_text())
    for g in auth["configMapGenerator"]:
        for f in g["files"]:
            assert (ROOT / "infra/auth" / f).exists(), f


def test_bootstrap_role_can_only_touch_its_own_configmap():
    role = next(d for d in DOCS if d["kind"] == "Role")
    for rule in role["rules"]:
        assert rule["resources"] == ["configmaps"]
        if "update" in rule["verbs"] or "get" in rule["verbs"]:
            assert rule["resourceNames"] == ["openfga-ids"]
