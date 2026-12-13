# Operations

- **SLOs and alerts:** `infra/slo/`; `severity=page` goes to the pager receiver, the rest to tickets. Receivers are dev placeholders until set per environment.
- **Backup and DR:** targets in `infra/dr/targets.json` (RTO 60 min; RPO 0 node loss, 5 min site loss; objects 15 min). Procedure: [`../dr-runbook.md`](../dr-runbook.md). Drill: `make dr-drill SRC_DSN=... ADMIN_DSN=...`; keep each `dr/<date>.json`.
- **Audit log:** `audit-ship` (5 min), `audit-anchor` (hourly) and `audit-verify` (daily) CronJobs in `wl-data`. A failed `audit-verify` is a security incident: do not rotate or truncate the log until it is understood. Alert routing for failed jobs is not yet configured.
- **Tenant onboarding:** `make tenant-apply TENANT=<slug>` (dev), then `make tenant-prove A=<slug> B=<other>` and keep the output as the isolation record. Production apply must use the `wl-platform-admin` token, not root.
- **Pen test:** `make pentest-retest` re-runs the regression tests; `make pentest-ga` is the exit gate and fails until an external engagement is recorded.
- **Upgrades:** bump the image tag, run `make supply-check`, let the supply-chain workflow pass, update `infra/airgap/manifest.yaml` digests, then roll one component at a time.

Not yet written: on-call escalation roster, capacity guidance, and a tenant offboarding procedure (key destruction and bucket purge).
