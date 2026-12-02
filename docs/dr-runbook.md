# DR runbook (draft: no drill has been run)

Targets are not set: decide RTO and RPO first (`tools/dr/restore_drill.py` requires `--rto-min`).

1. **Logical restore drill (quarterly)**:
   `python -m tools.dr.restore_drill --source-dsn $SRC --admin-dsn $ADMIN --rto-min $RTO --report dr/$(date +%F).json`
   Pass = report `passed: true`. Commit the report path in `docs/phase-5-checklist.md`.
2. **PITR** (needs CloudNativePG/pgBackRest, not deployed): restore to a timestamp before a test
   write, confirm the write is absent and earlier rows are present.
3. **Object store**: confirm S3 replication lag, restore one artifact and compare its sha256 to
   the run manifest.
4. **Audit log**: restore the log, run `audit_log.verify(path, anchor)` with the last saved anchor.
5. After any drill: record elapsed time, what was manual, and fixes.
