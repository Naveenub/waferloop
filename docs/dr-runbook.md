# DR runbook (logical drill run on a local Postgres only; nothing applied to a cluster)

## Targets (`infra/dr/targets.json`, checked against the manifests by `infra/dr/test_dr.py`)

| | Target | How it is met |
|---|---|---|
| RTO, full restore | 60 min | `make dr-drill` fails if dump+restore exceeds it; PITR restore uses the same bound |
| RPO, node loss | 0 | CloudNativePG synchronous standby (`minSyncReplicas: 1`) |
| RPO, site loss (Postgres) | 5 min | WAL archived at least every 120 s (`archive_timeout`) to `waferloop-pg-wal` and copied off-site |
| RPO, site loss (objects) | 15 min | `s3-dr-replicate` CronJob copies every 10 min; it never deletes at the destination |

Changing a target means editing `targets.json`; the test fails until the manifests agree.

## Set up (production overlay, never part of the k3d dev cluster)

1. Deploy the data plane so `wl-data` has SeaweedFS and `s3-credentials`.
2. Create the secrets out of band (never committed): `pg-ha-owner` (`kubernetes.io/basic-auth`, username `waferloop`) and          `s3-dr-credentials` (`DR_S3_ENDPOINT`, `DR_ACCESS_KEY_ID`, `DR_SECRET_ACCESS_KEY`) in `wl-data`.
3. The off-site endpoint must encrypt at rest by default: the copy reads tenant buckets decrypted, so per-tenant KMS
   keys do not carry over. Object Lock does not carry over either; create `waferloop-audit` there with it first.
4. `make dr-apply DR_CONTEXT=<context>`. It installs the pinned operator (1.24.1; move to a supported release before
   production), applies `infra/dr`, and waits for `cluster/pg` Ready and one completed `Backup`.
5. Cut over: point the `postgres` aliases in `infra/k3s/pg-aliases.yaml` and the DSNs at `pg-rw.wl-data`, then re-run           migrations.

## Drills

1. **Logical restore (quarterly)**: `make dr-drill SRC_DSN=$SRC ADMIN_DSN=$ADMIN`. Both DSNs use the superuser in secret        `pg-superuser` (port-forward `svc/pg-rw`); client tools must be >= Postgres 16. Pass = report `passed: true`. Commit the     report path in `docs/phase-5-checklist.md`.
2. **Failover**: delete the primary pod; confirm a standby is promoted and a write made before the delete is present.
3. **PITR**: insert a marker row, note the time `T`, insert a second row after `T`. Render `infra/dr/pitr-restore.yaml.tmpl`    with `__TARGET_TIME__` = `T`, apply, wait for `pg-restore` Ready. The marker must be present, the second row absent, and     the elapsed time within the RTO. Delete `pg-restore` afterwards.
4. **Object store**: `rclone check --one-way src:waferloop-artifacts dst:waferloop-artifacts` (remotes as in the CronJob        env); restore one artifact from the DR endpoint and compare its sha256 to the run manifest.
5. **Audit log**: restore the log, run `audit_log.verify(path, anchor)` with the last saved anchor.
6. After any drill: record elapsed time, what was manual, and fixes.
