"""Static checks that infra/k3s/audit.yaml agrees with data/audit_ship.py and the dev secrets.

`make infra-validate` checks the schema; running the jobs needs the k3d cluster (not run here).
"""

import re
from pathlib import Path

import yaml

HERE = Path(__file__).parent
DOCS = [d for d in yaml.safe_load_all((HERE / "audit.yaml").read_text()) if d]
SECRETS = [d for d in yaml.safe_load_all((HERE / "secrets-dev.yaml").read_text()) if d]
CRONS = {d["metadata"]["name"]: d for d in DOCS if d["kind"] == "CronJob"}


def _pod(name):
    return CRONS[name]["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def test_three_jobs_with_the_commands_audit_ship_accepts():
    assert {n: _pod(n)["containers"][0]["args"] for n in CRONS} == {
        "audit-ship": ["ship"],
        "audit-anchor": ["anchor"],
        "audit-verify": ["verify"],
    }
    assert "audit.yaml" in (HERE / "kustomization.yaml").read_text()


def test_jobs_never_overlap_and_anchor_is_scheduled_off_the_ship_minute():
    for c in CRONS.values():
        assert (
            c["spec"]["concurrencyPolicy"] == "Forbid" and c["metadata"]["namespace"] == "wl-data"
        )
        assert c["spec"]["failedJobsHistoryLimit"] >= 5
    assert CRONS["audit-ship"]["spec"]["schedule"].startswith("*/5 ")
    minute = CRONS["audit-anchor"]["spec"]["schedule"].split()[0]
    assert int(minute) % 5 != 0  # never starts at the same moment as a ship run


def test_the_log_is_mounted_read_only_and_the_pod_is_locked_down():
    for name in CRONS:
        spec, c = _pod(name), _pod(name)["containers"][0]
        assert c["volumeMounts"][0]["readOnly"] is True
        assert spec["volumes"][0]["persistentVolumeClaim"] == {
            "claimName": "audit-log",
            "readOnly": True,
        }
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert c["securityContext"]["readOnlyRootFilesystem"] is True
        assert c["securityContext"]["allowPrivilegeEscalation"] is False
        assert c["securityContext"]["capabilities"] == {"drop": ["ALL"]}
        assert not c["image"].endswith(":latest") and ":" in c["image"]
        env = {e["name"]: e["value"] for e in c["env"]}
        assert env["WL_AUDIT_PATH"].startswith(c["volumeMounts"][0]["mountPath"])


def test_dev_secret_has_every_setting_the_shipper_reads_and_matches_the_bucket_job():
    secret = next(s for s in SECRETS if s["metadata"]["name"] == "audit-credentials")
    assert secret["metadata"]["namespace"] == "wl-data"
    data = secret["stringData"]
    assert {"WL_AUDIT_HMAC_KEY", "WL_AUDIT_PG_URL", "WL_AUDIT_S3_BUCKET"} <= set(data)
    assert data["WL_AUDIT_RETENTION_DAYS"].isdigit()  # no default in code, so it must be set
    assert "wl_audit:" in data["WL_AUDIT_PG_URL"]  # the shipper never connects as the owner
    pg = next(s for s in SECRETS if s["metadata"]["name"] == "pg-credentials")
    assert data["WL_AUDIT_PG_URL"].split(":")[2].split("@")[0] == pg["stringData"]["AUDIT_PASSWORD"]
    jobs = (HERE / "seaweedfs.yaml").read_text()
    assert f"b={data['WL_AUDIT_S3_BUCKET']}" in jobs
    assert "--object-lock-enabled-for-bucket" in jobs  # Object Lock can only be set at creation


def test_migrate_script_enables_the_audit_login():
    sh = (HERE / "migrate.sh").read_text()
    assert "AUDIT_PASSWORD" in sh and re.search(r"alter role wl_audit login", sh)


def test_image_pins_and_installs_only_what_the_shipper_needs():
    df = (HERE.parent.parent / "images" / "audit-ship.Dockerfile").read_text()
    assert re.search(r"^FROM python:3\.\d+\.\d+-slim$", df, re.M)
    assert "boto3==" in df and "psycopg[binary]==" in df
    assert "USER 10001" in df and "audit_log.py data/audit_ship.py" in df


def test_smoke_sends_one_record_through_every_audit_job():
    smoke = (Path(__file__).parent / "smoke.sh").read_text()
    for needle in (
        'cronjob/"$1"',
        "audit-ship",
        "audit-anchor",
        "audit-verify",
        "smoke-audit-write",
    ):
        assert needle in smoke
    # the writer mounts the claim read-write as the same UID the CronJobs expect
    assert "runAsUser: 10001" in smoke and "claimName: audit-log}" in smoke
    writer = smoke.split("<<'EOF'", 1)[1].split("\nEOF", 1)[0]  # the writer Job's manifest
    assert "readOnly:" not in writer and "audit-credentials" in writer


def test_infra_apply_keeps_tenant_s3_identities_and_waits_for_kube_state_metrics():
    mk = (Path(__file__).parents[2] / "Makefile").read_text()
    body = mk.split("infra-apply: require-dev-context", 1)[1].split("\ninfra-status", 1)[0]
    assert (
        body.index("s3-save") < body.index("kubectl apply -k infra/k3s") < body.index("s3-restore")
    )
    assert "deploy/kube-state-metrics" in body


def test_kube_state_metrics_args_are_all_flags():
    # an unquoted comma in a YAML flow list splits one flag in two, and the stray word crashes the container
    text = (Path(__file__).parent / "kube-state-metrics.yaml").read_text()
    deploy = next(d for d in yaml.safe_load_all(text) if d["kind"] == "Deployment")
    args = deploy["spec"]["template"]["spec"]["containers"][0]["args"]
    assert all(a.startswith("--") for a in args), args
    assert "--namespaces=wl-data,wl-identity" in args
