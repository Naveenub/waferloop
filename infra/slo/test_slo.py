import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).parent
K3S = HERE.parent / "k3s"


def test_every_readme_slo_has_a_definition_and_a_rule():
    slos = {s["name"] for s in yaml.safe_load((HERE / "slos.yaml").read_text())["slos"]}
    assert slos == {
        "api_latency",
        "workflow_start",
        "control_plane_availability",
        "flow_success_rate",
    }
    rules = (HERE / "prometheus-rules.yaml").read_text()
    for needle in ("> 0.5", "> 30", "< 0.995", "by (pdk)"):
        assert needle in rules


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_rules_pass_promtool():
    r = subprocess.run(["promtool", "check", "rules", str(HERE / "prometheus-rules.yaml")],
                       capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr


def _obs():
    docs = [d for d in yaml.safe_load_all((K3S / "observability.yaml").read_text()) if d]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def _alertmanager_cfg():
    return yaml.safe_load(_obs()[("ConfigMap", "alertmanager-config")]["data"]["alertmanager.yml"])


def _receiver_for(cfg, severity):
    route = cfg["route"]
    for sub in route.get("routes", []):
        if f'severity="{severity}"' in sub["matchers"]:
            return sub["receiver"]
    return route["receiver"]


def test_every_metric_the_rules_use_is_defined_in_code():
    pytest.importorskip("prometheus_client")
    from prometheus_client import generate_latest

    import tools.obs.metrics  # noqa: F401

    exposed = generate_latest().decode()
    rules = (HERE / "prometheus-rules.yaml").read_text()
    used = {re.sub(r"_(bucket|count|sum)$", "", m) for m in re.findall(r"\bwl_[a-z_]+", rules)}
    assert used == {
        "wl_api_request_duration_seconds",
        "wl_workflow_start_seconds",
        "wl_flow_runs_total",
    }
    for name in used:
        assert f"# TYPE {name} " in exposed, name


def test_api_emits_latency_with_the_slo_bucket_and_does_not_count_scrapes():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from apps.api.main import app

    c = TestClient(app)
    c.get("/healthz")
    c.get("/v1/checklists/p99")  # 404 on a templated route: label is the template, not the raw path
    c.get("/no/such/path")
    body = c.get("/metrics").text
    assert (
        'wl_api_request_duration_seconds_bucket{le="0.5",method="GET",route="/healthz",status="200"}'
        in body
    )
    assert 'route="/v1/checklists/{phase}",status="404"' in body
    assert 'route="unmatched",status="404"' in body
    assert 'route="/metrics"' not in body and "p99" not in body


def test_workflow_start_observes_schedule_to_start():
    pytest.importorskip("prometheus_client")
    from tools.obs.metrics import WORKFLOW_START, observe_workflow_start

    def total():
        return WORKFLOW_START._sum.get()  # noqa: SLF001

    before, t0 = total(), datetime.now(UTC)
    observe_workflow_start(t0, t0 + timedelta(seconds=4))
    assert total() - before == pytest.approx(4.0)


def test_prometheus_mounts_the_rules_and_scrapes_the_job_the_rules_use():
    objs = _obs()
    cfg = yaml.safe_load(objs[("ConfigMap", "prometheus-config")]["data"]["prometheus.yml"])
    pod = objs[("Deployment", "prometheus")]["spec"]["template"]["spec"]
    mount = next(
        m["mountPath"] for m in pod["containers"][0]["volumeMounts"] if m["name"] == "rules"
    )
    assert cfg["rule_files"] == [f"{mount}/rules.yml"]
    assert (
        next(v for v in pod["volumes"] if v["name"] == "rules")["configMap"]["name"]
        == "prometheus-rules"
    )
    jobs = {j["job_name"] for j in cfg["scrape_configs"]}
    assert {"wl-api", "wl-design-worker"} <= jobs
    assert cfg["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == [
        "alertmanager:9093"
    ]
    gen = yaml.safe_load((HERE / "kustomization.yaml").read_text())["configMapGenerator"][0]
    assert gen["name"] == "prometheus-rules" and gen["files"] == ["rules.yml=prometheus-rules.yaml"]
    assert "../slo" in yaml.safe_load((K3S / "kustomization.yaml").read_text())["resources"]


def test_every_alert_severity_routes_to_a_receiver_that_delivers():
    cfg = _alertmanager_cfg()
    rules = yaml.safe_load((HERE / "prometheus-rules.yaml").read_text())
    severities = {
        r["labels"]["severity"] for g in rules["groups"] for r in g["rules"] if "alert" in r
    }
    assert severities == {"page", "ticket"}
    receivers = {r["name"]: r for r in cfg["receivers"]}
    assert _receiver_for(cfg, "page") == "page" and _receiver_for(cfg, "ticket") == "ticket"
    assert _receiver_for(cfg, "unexpected") in receivers  # unrouted alerts are not dropped
    assert all(r.get("webhook_configs") for r in receivers.values())
    secret = next(
        d for d in yaml.safe_load_all((K3S / "secrets-dev.yaml").read_text())
        if d and d["metadata"]["name"] == "alertmanager-receivers"
    )  # fmt: skip
    for r in receivers.values():
        assert Path(r["webhook_configs"][0]["url_file"]).name in secret["stringData"]


@pytest.mark.skipif(shutil.which("amtool") is None, reason="amtool not installed")
def test_alertmanager_config_passes_amtool(tmp_path):
    (tmp_path / "rec").mkdir()
    for k in ("page-url", "ticket-url"):
        (tmp_path / "rec" / k).write_text("http://127.0.0.1:9/x")
    text = yaml.safe_dump(_alertmanager_cfg()).replace(
        "/etc/alertmanager/receivers", str(tmp_path / "rec")
    )
    (tmp_path / "am.yml").write_text(text)
    r = subprocess.run(
        ["amtool", "check-config", str(tmp_path / "am.yml")], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_rule_unit_tests_pass_promtool():
    r = subprocess.run(["promtool", "test", "rules", "rules_test.yaml"], cwd=HERE,
                       capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr


def test_audit_alerts_cover_every_audit_cronjob_and_their_inputs_are_deployed():
    rules = yaml.safe_load((HERE / "prometheus-rules.yaml").read_text())
    audit = next(g for g in rules["groups"] if g["name"] == "wl-audit-alerts")["rules"]
    text = "\n".join(r["expr"] for r in audit)
    crons = {
        d["metadata"]["name"]
        for d in yaml.safe_load_all((K3S / "audit.yaml").read_text())
        if d and d["kind"] == "CronJob"
    }
    for c in crons:
        assert f'cronjob="{c}"' in text, f"no audit alert watches {c}"
    # anchor and verify are the tamper-evidence controls: stale means page, never just a ticket
    sev = {r["alert"]: r["labels"]["severity"] for r in audit}
    assert sev["AuditAnchorStale"] == sev["AuditVerifyStale"] == "page"
    # the series come from kube-state-metrics: it is deployed for wl-data jobs/cronjobs and scraped
    ksm = [d for d in yaml.safe_load_all((K3S / "kube-state-metrics.yaml").read_text()) if d]
    dep = next(d for d in ksm if d["kind"] == "Deployment")
    args = dep["spec"]["template"]["spec"]["containers"][0]["args"]
    # exact list: an unquoted comma in the YAML flow sequence splits off a stray argument and the container exits
    assert args == ["--port=8080", "--resources=jobs,cronjobs", "--namespaces=wl-data,wl-identity"]
    assert not any(d["kind"] in ("ClusterRole", "ClusterRoleBinding") for d in ksm)
    scrape = yaml.safe_load(_obs()[("ConfigMap", "prometheus-config")]["data"]["prometheus.yml"])
    jobs = {j["job_name"] for j in scrape["scrape_configs"]}
    assert "kube-state-metrics" in jobs
    assert "kube-state-metrics.yaml" in (K3S / "kustomization.yaml").read_text()
