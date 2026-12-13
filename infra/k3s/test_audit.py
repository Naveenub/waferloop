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
