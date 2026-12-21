"""DR manifests match the decided RTO/RPO (targets.json). Static checks; none ran in a cluster."""

import json
import re
from pathlib import Path

import yaml

D = Path(__file__).parent
K3S = D.parent / "k3s"
T = json.loads((D / "targets.json").read_text())


def _docs(name: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((D / name).read_text()) if d]


def _kind(name: str, kind: str) -> dict:
    return next(d for d in _docs(name) if d["kind"] == kind)


def test_targets_are_decided():
    assert all(isinstance(T[k], int) and T[k] > 0 for k in ("rto_min", "rpo_min", "s3_rpo_min"))


def test_cluster_is_ha_with_a_synchronous_standby():
    s = _kind("postgres-ha.yaml", "Cluster")["spec"]
    assert s["instances"] >= 3
    assert 1 <= s["minSyncReplicas"] <= s["maxSyncReplicas"] < s["instances"]


def test_wal_archive_gap_within_rpo():
    s = _kind("postgres-ha.yaml", "Cluster")["spec"]
    assert int(s["postgresql"]["parameters"]["archive_timeout"]) <= T["rpo_min"] * 60


def test_backup_is_scheduled_and_retained():
    c, b = _kind("postgres-ha.yaml", "Cluster"), _kind("postgres-ha.yaml", "ScheduledBackup")
    assert b["spec"]["cluster"]["name"] == c["metadata"]["name"]
    assert b["metadata"]["namespace"] == c["metadata"]["namespace"]
    assert int(c["spec"]["backup"]["retentionPolicy"].rstrip("d")) >= 7


def _wal_bucket(c: dict) -> str:
    return (
        c["spec"]["backup"]["barmanObjectStore"]["destinationPath"].removeprefix("s3://").strip("/")
    )


def test_wal_bucket_exists_and_is_replicated():
    bucket = _wal_bucket(_kind("postgres-ha.yaml", "Cluster"))
    assert bucket in (K3S / "seaweedfs.yaml").read_text()  # s3-make-buckets creates it
    script = _kind("s3-replication.yaml", "CronJob")["spec"]["jobTemplate"]["spec"]["template"][
        "spec"
    ]["containers"][0]["args"][0]
    assert "rclone lsf --dirs-only src:" in script  # every bucket, not a fixed list


def test_drill_prerequisites():
    assert _kind("postgres-ha.yaml", "Cluster")["spec"]["enableSuperuserAccess"] is True
    assert _kind("postgres-ha.yaml", "ScheduledBackup")["spec"]["immediate"] is True


def test_s3_replication_period_within_rpo_and_never_deletes():
    cj = _kind("s3-replication.yaml", "CronJob")
    every = int(re.fullmatch(r"\*/(\d+) \* \* \* \*", cj["spec"]["schedule"]).group(1))
    assert every <= T["s3_rpo_min"]
    assert cj["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"] <= every * 60
    assert cj["spec"]["concurrencyPolicy"] == "Forbid"
    script = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"][0]
    assert "rclone copy" in script and "sync" not in script and "--delete" not in script


def test_no_credentials_in_dr_manifests():
    for f in ("postgres-ha.yaml", "s3-replication.yaml", "pitr-restore.yaml.tmpl"):
        assert not [
            d for d in yaml.safe_load_all((D / f).read_text()) if d and d["kind"] == "Secret"
        ]


def test_pitr_template_renders_and_reads_the_same_archive():
    text = (
        (D / "pitr-restore.yaml.tmpl")
        .read_text()
        .replace("__TARGET_TIME__", "2026-12-13 10:15:00+00")
    )
    r = yaml.safe_load(text)["spec"]
    assert r["bootstrap"]["recovery"]["recoveryTarget"]["targetTime"] == "2026-12-13 10:15:00+00"
    src = r["externalClusters"][0]["barmanObjectStore"]
    c = _kind("postgres-ha.yaml", "Cluster")["spec"]["backup"]["barmanObjectStore"]
    assert (src["destinationPath"], src["endpointURL"]) == (c["destinationPath"], c["endpointURL"])


def test_overlay_is_separate_from_the_dev_cluster():
    assert "../dr" not in (K3S / "kustomization.yaml").read_text()  # k3d has no CNPG CRDs
    res = yaml.safe_load((D / "kustomization.yaml").read_text())["resources"]
    assert res == [
        "postgres-ha.yaml",
        "s3-replication.yaml",
    ]  # the restore template is never applied by default
