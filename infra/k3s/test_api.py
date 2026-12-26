"""Static checks that infra/k3s/api.yaml agrees with its secrets, the scrape config and the audit claim."""

from pathlib import Path

import yaml

HERE = Path(__file__).parent


def _docs(name):
    return [d for d in yaml.safe_load_all((HERE / name).read_text()) if d]


DEPLOY = next(d for d in _docs("api.yaml") if d["kind"] == "Deployment")
POD = DEPLOY["spec"]["template"]["spec"]
ENV = {e["name"]: e for e in POD["containers"][0]["env"]}


def test_every_secret_key_the_api_reads_exists_in_its_namespace():
    secrets = {
        (d["metadata"]["namespace"], d["metadata"]["name"]): d["stringData"]
        for d in _docs("secrets-dev.yaml")
        if d["kind"] == "Secret"
    }
    refs = [
        e["valueFrom"]["secretKeyRef"]
        for e in ENV.values()
        if "secretKeyRef" in e.get("valueFrom", {})
    ]
    assert refs
    for r in refs:
        assert r["key"] in secrets[(DEPLOY["metadata"]["namespace"], r["name"])], r


def test_prometheus_scrapes_the_api_with_the_same_token():
    cfg = next(
        d for d in _docs("observability.yaml") if d["metadata"]["name"] == "prometheus-config"
    )
    jobs = {
        j["job_name"]: j for j in yaml.safe_load(cfg["data"]["prometheus.yml"])["scrape_configs"]
    }
    job = jobs["wl-api"]
    assert job["static_configs"][0]["targets"] == ["wl-api.wl-data.svc.cluster.local:8000"]
    assert job["authorization"]["credentials_file"].endswith("/WL_METRICS_TOKEN")
    tokens = {
        d["metadata"]["namespace"]: d["stringData"]["WL_METRICS_TOKEN"]
        for d in _docs("secrets-dev.yaml")
        if d["metadata"]["name"] == "api-metrics"
    }
    assert tokens["wl-data"] == tokens["wl-obs"]


def test_api_writes_the_audit_claim_as_the_shippers_uid_and_cannot_run_unaudited():
    assert (
        DEPLOY["metadata"]["namespace"] == "wl-data"
        and POD["securityContext"]["runAsUser"] == 10001
    )
    assert {"name": "audit-log", "persistentVolumeClaim": {"claimName": "audit-log"}} in POD[
        "volumes"
    ]
    assert ENV["WL_AUDIT_REQUIRED"]["value"] == "1"
    assert DEPLOY["spec"]["replicas"] == 1 and DEPLOY["spec"]["strategy"]["type"] == "Recreate"
