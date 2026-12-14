# P5 checklist: hardening and GA (blueprint section 2)

Exit: pen test closed, DR drill passed, air-gapped install in under 1 day. **Not met.** Nothing below has run against a real cluster, Apicurio or Postgres backup. Keycloak 26.0.7, OpenFGA v1.8.4 and OPA 1.4.2 were run as release binaries outside the cluster (Keycloak `start-dev` on H2, OpenFGA in-memory): see the first Open item. Tests use stubs, local files and (where installed) the real `opa` and `promtool` binaries; they prove the code paths, not the deployment.

## Done and tested
- [x] OPA on the fab MCP server: `mcp/fab/policy/fab.rego` (default deny) + `mcp_fab/opa.py`. Pinned identity AND OPA must   both allow; OPA error, timeout or non-boolean denies; only argument names go to OPA. `WL_OPA_REQUIRED=1` refuses to        start without `WL_OPA_URL`. `policy/data.json` is generated from `POLICY` and a test fails on drift. `opa test` and
  `opa eval` ran on OPA 1.4.2. Also fixed: `mcp_fab/policy.py` had been committed as `mcp/eda/mcp_eda/policy.py`, so         `mcp_fab.server` could not import (two tests were failing).
- [x] OPA on the EDA MCP server and agent graphs: `mcp/eda/policy/eda.rego` (default deny, package `waferloop.eda`,          `data.json` generated from `agents.policy.ALLOWED_TOOLS`, drift test) + `mcp_eda/opa.py`. Same rules as fab: OPA error,    timeout or non-boolean denies, only argument names go to OPA, `WL_OPA_REQUIRED=1` refuses to start without `WL_OPA_URL`,   server decisions are audited. `mcp_eda.server` and `Policy.from_env()` (graphs) use it; per-run call caps stay in          `agents.policy` (OPA is stateless) and are not spent on a call OPA denies. The same OPA pod serves both packages
  (`opa-policy-eda` ConfigMap at `/policy-eda`, `infra/k3s/smoke.sh` probes it). `opa test` and `opa eval` ran on OPA        1.4.2 with both policies loaded; the cluster deployment was not run. Callers that build a `Policy()` by hand (tests) are   still local-only; production entrypoints must use `Policy.from_env()`.
- [x] Audit log (`data/audit_log.py`): append-only, hash-chained JSONL, file lock, fsync. Detects edit, delete, reorder,
  insert; tail truncation needs a saved `head()` anchor. Fab and EDA MCP decisions are logged when `WL_AUDIT_PATH` is set
  (names and ids only, no argument values).
- [x] Audit shipping and anchors (`data/audit_ship.py`, migration `0005_audit_event`, `infra/k3s/audit.yaml`): `ship`
  copies new records to Postgres (`audit_event`: append-only by trigger, the database re-checks `seq`/`prev` on every
  insert, only the `wl_audit` role can insert/select) and to an S3 bucket with Object Lock (one segment object per batch,
  COMPLIANCE retention, `WL_AUDIT_RETENTION_DAYS` has no default and the bucket must report Object Lock or the job fails).
  `ship` re-verifies the whole local chain with the HMAC key and refuses to ship when the log no longer contains what was
  already shipped (edited, truncated, emptied, deleted or rewritten with plain sha256). `anchor` writes (seq, hash) of the
  shipped head to the bucket, once per seq, and fails if an anchor exists with another hash. `verify` checks both copies
  and the writers' file against every anchor. CronJobs: `audit-ship` every 5 min, `audit-anchor` hourly, `audit-verify`
  daily. Tested: the object-lock sink against an in-memory S3 fake (boto3 itself not exercised), migration 0005 and the
  Postgres sink on a real Postgres 16 (update, delete, truncate, gap, replay refused, also for the superuser; the
  `wl_audit` role cannot alter the table), `kubeconform` on the manifests. Not run: the Docker image, the CronJobs, any
  real S3.
- [x] Approval and data-access events (`data/audit_events.py`): `approval.<kind>` needs an actor `user:<id>` (an agent
  cannot approve) and records spec approval (`agents.spec.agent.approve(..., audit=)`) and excursion confirm/reject
  (`tools/fab_pilot`, written inside the DB transaction so a decision that cannot be recorded is not stored);
  `data.<operation>` records every `authz.authorize(..., audit=)` decision, allow or deny (permission, relation and a fixed
  reason code, never claims or rows) and `persist_excursion` inserts. A failed audit write denies access or aborts the
  action. Detail values must be short scalars; payload- and credential-looking keys are refused.
  `WL_AUDIT_REQUIRED=1` makes `fab_pilot` refuse to run without `WL_AUDIT_PATH` and `WL_AUDIT_HMAC_KEY`.
- [x] RBAC (`data/authz.py`): Keycloak token verification (RS256/ES256 only, issuer, audience, exp, `tenant_id` required),   role -> permission map, tenant match, OpenFGA check that fails closed and cannot widen a role. Config:                     `infra/auth/keycloak-realm.json`, `infra/auth/openfga-model.json` (static checks only).
- [x] Avro + Apicurio (`fab_ingest/avro_registry.py`): schemas generated from the pydantic models, Confluent wire format,    BACKWARD compatibility per subject, `AvroKafkaSink` (round-trip tested with fastavro; the Kafka and Apicurio ends are      stubbed).
- [x] Air-gap bundle (`tools/airgap/bundle.py`, `infra/airgap/manifest.yaml`): build refuses unpinned images and missing     files; `verify` catches tamper, missing and extra files.
- [x] SLOs (`infra/slo/`): definitions and Prometheus rules; `promtool check rules` passes. The metrics are emitted
  (`tools/obs/metrics.py`): `wl_api_request_duration_seconds` by `apps/api` at `/metrics` (route template label, scrapes     not counted), `wl_workflow_start_seconds` (first-attempt schedule-to-start) and `wl_flow_runs_total{pdk,status}`           (completed runs only) by the design worker on `WL_METRICS_PORT`. The rules are mounted (`infra/slo/kustomization.yaml`
  -> `cm/prometheus-rules`, `rule_files` in `infra/k3s/observability.yaml`) and Alertmanager (`prom/alertmanager:v0.27.0`)   routes `severity=page` to `page`, everything else to `ticket`. Tested: exposition passes `promtool check metrics`,         config passes `promtool check config` and `amtool check-config`, `amtool config routes test` gives page/ticket/ticket,     kustomize output passes kubeconform; none of it has run in a cluster.
- [x] DR drill tool (`tools/dr/restore_drill.py`): dump, restore to scratch, exact row-count compare, RTO check, report      never overwritten. Logic tested with fakes.
- [x] Pen test scope and rules of engagement: `docs/pentest-scope.md`.
- [x] Identity stack manifests (`infra/k3s/identity.yaml`, `infra/auth/kustomization.yaml`, `mcp/fab/kustomization.yaml`):   Postgres-backed Keycloak (realm imported), OpenFGA (migrated by an init container), OPA with   the fab policy, Apicurio;   `openfga-bootstrap` Job loads the model, writes dev tuples, checks them against the live server and publishes the ids.
  Bootstrap logic tested against a fake; manifests schema-checked with kubeconform.
- [x] `mcp_fab/policy.py` was still committed as `mcp/eda/mcp_eda/policy.py` in this tree, so `mcp_fab` could not import;
  moved.

## Open
- [ ] **Deploy and wire**, remaining: run it. Manifests are in `infra/k3s/identity.yaml` (Keycloak, OpenFGA, OPA, Apicurio
  in `wl-identity`); `make infra-validate` and the offline tests pass, but the `k3s-cluster` CI job and `make infra-smoke`
  have not been seen passing, and the image tags (Keycloak 26.0.7, OpenFGA v1.8.4, OPA 1.4.2, Apicurio 3.0.6) were not       pulled. Done outside the cluster: real Keycloak 26.0.7 with the dev realm (`infra/auth/dev_realm.py`) issued a token for   `dev-engineer` (`tenant_id=acme`, role `engineer`) and `infra/auth/verify_live.py` verified it with `authz.verify_token`   against the live JWKS; wrong audience, wrong issuer and a tampered payload were refused. The real OPA answered the         `smoke.sh` allow/deny queries (true/false) and `openfga_bootstrap.py` loaded the model, wrote 5 tuples and passed its      fixture checks on a real OpenFGA. Apicurio was not run (its image is on quay.io, unreachable from the sandbox). Still to   do: run `make infra-verify-token` in k3d (the in-cluster Keycloak/JWKS); point `mcp_fab` at the in-cluster OPA             (`WL_OPA_URL`); register the Avro schemas in Apicurio and switch to `AvroKafkaSink` (needs Kafka);                         `verify_token`/`authorize` are wired into `apps/api` (P7); run that path against the in-cluster Keycloak and OpenFGA.
- [ ] Audit log, remaining: run it. `make audit-image` then `make infra-apply` have not been run (the image has not been
  built); nothing writes to the `audit-log` claim yet because no MCP Deployment exists (they must mount it read-write at
  the same path as UID 10001); confirm SeaweedFS 3.80 honours Object Lock and COMPLIANCE retention (unverified: if not,
  `audit_ship` fails at preflight and the bucket needs a store that does); decide the retention period and the HMAC key
  source (dev values are in `secrets-dev.yaml`; production: OpenBao); route alerts for failed `audit-*` jobs; a
  per-tenant read path for `audit:read` is `GET /v1/tenants/{tenant_id}/audit` (P7 API). Events not wired because no code    path exists yet: `release:approve`, reads through a service API.
- [x] Avro: models for `agent.events` (`AgentEvent`) and `flow.events` (`FlowEvent`) in `fab_ingest/events.py`;              `KafkaSink` (JSON) removed, `AvroKafkaSink` is the only Kafka sink and raises on broker delivery failures. No Kafka        consumer exists in the repo, so none reads JSON; any future one must use `avro_registry.decode`. Nothing in the repo       emits these two topics yet. Still open: run against a live Kafka and Apicurio (see the Deploy item).
- [ ] Air-gap: tooling done, bundle not built, install not timed. In place and tested against fakes (`tools/airgap/`,
  `docs/airgap-install.md`): `pin` writes registry digests and the tool image ID into the manifest; `save` pulls
  `repo@digest` and refuses a different local tool image; models and the tool image are in `infra/airgap/manifest.yaml`;
  `build` refuses unpinned images, models without a revision, a licence outside `LICENCE_ALLOW`, and a model without
  `review: <name> on <date>`; `tools/airgap/install.py` verifies against the out-of-band root, loads images, extracts
  models, refuses dev secrets, applies, migrates offline from bundled wheels, smoke-tests, and writes a timed report.
  Still to do: (1) run `make airgap-pin` on a connected host (every `digest: null` is still null: Docker Hub was not
  reachable here, none was guessed); (2) fill in the three models' `revision` and `review`; (3) add the model-serving
  image and manifest (nothing serves `/srv/waferloop/models` yet); (4) build the bundle and time a clean install on a
  real host, then paste the report in `docs/airgap-install.md`. Target is under 1 day.
- [ ] SLOs, remaining: nothing deploys `apps/api` or the design worker (no image, no manifest), so the `wl-api` and
  `wl-design-worker` scrape jobs have no targets and `up` is 0 (the availability alerts fire in dev); Alertmanager           receivers are dev placeholders in `alertmanager-receivers` (a real pager and ticket URL per environment); confirm          `wl_workflow_start_seconds` against the 30 s SLO on a live Temporal (it measures schedule-to-start, not workflow           submission); confirm `make infra-smoke` passes the new rule and Alertmanager probes in k3d.
- [ ] DR: targets decided in `infra/dr/targets.json`: RTO 60 min, RPO 0 on node loss (synchronous standby) and 5 min on
  site loss (WAL archived every 120 s), objects 15 min (copy every 10 min). Written: CloudNativePG 3-instance cluster,
  daily backup and `waferloop-pg-wal` bucket (`infra/dr/postgres-ha.yaml`, `infra/k3s/seaweedfs.yaml`), off-site
  `rclone copy` CronJob (`infra/dr/s3-replication.yaml`), PITR template, `make dr-validate`, `make dr-drill`,
  `docs/dr-runbook.md`; consistency with the targets is tested (`infra/dr/test_dr.py`). **Not done:** nothing is
  applied (no operator, cluster or DR S3 endpoint); migrations (role `wl_app`), Temporal, Langfuse and Keycloak have not
  run against `pg-rw` and `pg-aliases.yaml` still points at the dev `postgres`; barman-cloud against SeaweedFS is
  unverified; no replication-lag alert; the drill has not run. Paste the `dr/<date>.json` report and the failover and
  PITR results here, then tick.
- [ ] Pen test: two internal code-level passes done and fixed, see `docs/pentest-findings.md` (PT-01 to PT-12, each with a   regression test; record in `docs/pentest-register.json`, `make pentest-retest` re-runs them and `make pentest-check`       validates the record). The second pass found and fixed PT-10 (High): the EDA MCP copied any host path a request named;     the server now needs `WL_MCP_PATH_ROOTS`. **Not closed:** no external tester has been engaged and nothing has run          against staging. To close: engage a tester under `docs/pentest-scope.md`, fill `engagement` in the register (tester,       window, written authorization), add each finding with `"source": "external"`, fix, retest, record the report sha256 and    `closed_on`, then `make pentest-ga` must pass and this line can be ticked. Still untested (needs a real host): live        Keycloak/OpenFGA/OPA behaviour, cross-tenant access on a cluster, gVisor/Kata escape, audit-log tail truncation,
  `runtime-  escape-review.md` findings 6-9.
- [x] Multi-tenant provisioning rendered and unit-tested (`tools/tenancy/provision.py`): namespace `wl-t-<slug>` (Pod        Security `restricted`), default-deny network policy with DNS, same-namespace and data-plane allows only,                   ResourceQuota/LimitRange (compute, PVC and ephemeral disk), no-token service account, bucket-scoped S3 identity, Qdrant    collection and JWT claim, OpenBao key paths.
- [x] Multi-tenant apply and proof written and unit-tested against fakes (`tools/tenancy/live.py`, `make tenant-apply
  TENANT=<slug>`, `make tenant-prove A=<slug> B=<slug>`): `apply` merges the tenant S3 identity into SeaweedFS, creates the
  buckets, sets default SSE-KMS with the tenant's key id and reads it back (a server that does not report it fails the
  job), and in OpenBao creates the transit key `wl-tenant-<slug>` (encrypt/decrypt round trip) and the credential paths.
  `prove` attacks B from A: network (own namespace and data plane must work; other tenant and API server must not),
  SeaweedFS (own bucket read/write/list/SSE ok; B's read, write, list, head, delete denied; B's bucket not listed; admin
  checks B's canary intact and no intruder object) and Qdrant (A's JWT works on its collection; B's read, scroll, write,
  delete 403; no token and forged token refused; B's collection not listed; admin checks B's data untouched). A check
  that prints nothing counts as failed. Qdrant now runs with `service.jwt_rbac` and an api key (`qdrant-credentials`);
  clients pass `WL_QDRANT_API_KEY`. `infra/k3s/openbao.yaml` is OpenBao in dev mode (in memory).
- [ ] Multi-tenant, still open: **none of the above has run on a cluster** (no kubectl/k3d in the build sandbox). Run
  `make cluster-up infra-apply`, `make tenant-apply TENANT=acme`, `... TENANT=globex`, `make tenant-prove A=acme B=globex`
  and paste the output here, then tick. Known risks the run will settle: SeaweedFS 3.80 may not implement
  `put-bucket-encryption`/SSE-KMS or an OpenBao KMS provider (then `apply` fails on `encryption-*` and the image needs
  bumping or the buckets need SSE-S3/CSE); k3s must enforce NetworkPolicy (kube-router does); Qdrant may list or refuse
  `GET /collections` differently for a collection-scoped JWT; `make infra-apply` overwrites `s3-credentials`, dropping
  tenant identities (rerun `tenant-apply`); OpenBao image tag 2.1.0 was not pulled. Not done: OpenBao policies/auth per
  tenant (policy template exists, auth roles do not), production OpenBao applied and unsealed, external-secrets wiring, a    Qdrant-per-tenant option.
- [x] OpenBao production overlay written (`infra/openbao/`: 3-node Raft, TLS, PVC, hardened pods, NetworkPolicy, PDB;        policies for external-secrets, platform-admin and a per-tenant template rendered by `tools/openbao/policy.py`,
  `make openbao-policy TENANT=<slug>`). Tested statically (`infra/openbao/test_openbao.py`: not dev mode, TLS, no            wildcard/delete/sudo, tenant paths match `tenancy.provision.key_refs`). **Not run:** never applied, never initialised or   unsealed, image 2.1.0 not pulled. Still to write: Kubernetes auth roles, ExternalSecret objects, Raft snapshot CronJob,    auto-unseal; `tenant-apply` still uses the dev root token. Added `openbao` and `audit-ship` to                             `infra/airgap/manifest.yaml` (the manifest-coverage test was failing for `audit-ship`).
- [x] SBOM/cosign/Trivy gating written (`.github/workflows/supply-chain.yml`, `tools/supplychain/`,
  `make supply-check|sbom|image-scan`): Trivy fs+image gates (HIGH/CRITICAL, exit 1), Syft SPDX SBOM, cosign keyless sign    SBOM attestation + verify on main. Tested: the workflow's gating properties and image pinning in every manifest            (`tools/supplychain/test_supplychain.py`).
  **Not run:** the workflow has never executed; only `audit-ship` is built and signed; no admission-time signature check.
- [x] GA docs written: `docs/ga/` (install, secrets, supply chain, operations). Procedures are unexercised until the open    items above run; the folder says so.
