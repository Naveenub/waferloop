"""Static checks that infra/k3s/identity.yaml agrees with the code and config it deploys.

`make infra-validate` checks the schema; the k3s-cluster CI job and `make infra-smoke` run it.
"""

import json
import re
import subprocess
from pathlib import Path

import yaml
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
    kust = yaml.safe_load((ROOT / "mcp/fab/kustomization.yaml").read_text())
    files = kust["configMapGenerator"][0]["files"]
    assert files == ["policy/fab.rego", "policy/data.json"]  # not fab_test.rego


def test_dev_realm_rewrite_matches_the_committed_realm():
    init = next(c for c in _containers("keycloak") if c["name"] == "dev-realm")
    realm = (ROOT / "infra/auth/keycloak-realm.json").read_text()
    out = subprocess.run(
        [
            "sh",
            "-c",
            init["args"][0]
            .replace("/realm-src/", str(ROOT / "infra/auth") + "/")
            .replace("> /import/waferloop-realm.json", ""),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    r = json.loads(out)
    assert r["sslRequired"] == "external" and "REPLACE-ME" not in out
    assert '"sslRequired": "all"' in realm  # the committed realm stays strict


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
