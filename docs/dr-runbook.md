# DR runbook (draft: no drill has been run)

Targets are not set: decide RTO and RPO first (`tools/dr/restore_drill.py` requires `--rto-min`).

1. **Logical restore drill (quarterly)**:
   `python -m tools.dr.restore_drill --source-dsn $SRC --admin-dsn $ADMIN --rto-min $RTO --report dr/$(date +%F).json`
   Pass = report `passed: true`. Commit the report path in `docs/phase-5-checklist.md`.
2. **PITR** (needs CloudNativePG/pgBackRest, not deployed): restore to a timestamp before a test write, confirm the write is      absent and earlier rows are present.
3. **Object store**: confirm S3 replication lag, restore one artifact and compare its sha256 to the run manifest.
4. **Audit log**: the writers' file is not the record of truth; the shipped copies are. With the `audit-credentials` settings     exported, `python -m audit_ship verify` checks the Postgres table, the object-lock segments and (when `WL_AUDIT_PATH`          points at a restored file) the file against every anchor, and fails if any copy lacks one. To rebuild the writers' file        from the object-lock bucket, concatenate `audit/segments/*.jsonl` in name order, then verify. Anchors lag the log by up to     an hour, so records newer than the last anchor are only protected by the HMAC chain.
5. After any drill: record elapsed time, what was manual, and fixes.
