# P5 checklist: hardening and GA (blueprint section 2)

Exit: pen test closed, DR drill passed, air-gapped install in under 1 day. **Not met.** Nothing below has run against a real cluster, Apicurio or Postgres backup. Keycloak 26.0.7, OpenFGA v1.8.4 and OPA 1.4.2 were run as release binaries outside the cluster (Keycloak `start-dev` on H2, OpenFGA in-memory): see the first Open item. Tests use stubs, local files and (where installed) the real `opa` and `promtool` binaries; they prove the code paths, not the deployment.

## Done and tested
- [x] OPA on the fab MCP server: `mcp/fab/policy/fab.rego` (default deny) + `mcp_fab/opa.py`. Pinned identity AND OPA must     both allow; OPA error, timeout or non-boolean denies; only argument names go to OPA. `WL_OPA_REQUIRED=1` refuses to start    without `WL_OPA_URL`. `policy/data.json` is generated from `POLICY` and a test fails on drift. `opa test` and `opa eval`     ran on OPA 1.4.2. Also fixed: `mcp_fab/policy.py` had been committed as `mcp/eda/mcp_eda/policy.py`, so `mcp_fab.server`     could not import (two tests were failing).
- [x] Audit log (`data/audit_log.py`): append-only, hash-chained JSONL, file lock, fsync. Detects edit, delete, reorder,       insert; tail truncation needs a saved `head()` anchor. Fab MCP decisions are logged when `WL_AUDIT_PATH` is set (names and   ids only, no argument values).
- [x] RBAC (`data/authz.py`): Keycloak token verification (RS256/ES256 only, issuer, audience, exp, `tenant_id` required),     role -> permission map, tenant match, OpenFGA check that fails closed and cannot widen a role. Config:                       `infra/auth/keycloak-realm.json`, `infra/auth/openfga-model.json` (static checks only).
- [x] Avro + Apicurio (`fab_ingest/avro_registry.py`): schemas generated from the pydantic models, Confluent wire format,      BACKWARD compatibility per subject, `AvroKafkaSink` (round-trip tested with fastavro; the Kafka and Apicurio ends are        stubbed).
- [x] Air-gap bundle (`tools/airgap/bundle.py`, `infra/airgap/manifest.yaml`): build refuses unpinned images and missing       files; `verify` catches tamper, missing and extra files.
- [x] SLOs (`infra/slo/`): definitions and Prometheus rules; `promtool check rules` passes.
- [x] DR drill tool (`tools/dr/restore_drill.py`): dump, restore to scratch, exact row-count compare, RTO check, report        never overwritten. Logic tested with fakes.
- [x] Pen test scope and rules of engagement: `docs/pentest-scope.md`.
- [x] Identity stack manifests (`infra/k3s/identity.yaml`, `infra/auth/kustomization.yaml`, `mcp/fab/kustomization.yaml`):     Postgres-backed Keycloak (realm imported), OpenFGA (migrated by an init container), OPA with   the fab policy, Apicurio;     `openfga-bootstrap` Job loads the model, writes dev tuples, checks them against the live server and publishes the ids.
  Bootstrap logic tested against a fake; manifests schema-checked with kubeconform.
- [x] `mcp_fab/policy.py` was still committed as `mcp/eda/mcp_eda/policy.py` in this tree, so `mcp_fab` could not import;
  moved.

## Open
- [ ] **Deploy and wire**, remaining: run it. Manifests are in `infra/k3s/identity.yaml` (Keycloak, OpenFGA, OPA, Apicurio
  in `wl-identity`); `make infra-validate` and the offline tests pass, but the `k3s-cluster` CI job and `make infra-smoke`
  have not been seen passing, and the image tags (Keycloak 26.0.7, OpenFGA v1.8.4, OPA 1.4.2, Apicurio 3.0.6) were not         pulled. Done outside the cluster: real Keycloak 26.0.7 with the dev realm (`infra/auth/dev_realm.py`) issued a token for     `dev-engineer` (`tenant_id=acme`, role `engineer`) and `infra/auth/verify_live.py` verified it with `authz.verify_token`     against the live JWKS; wrong audience, wrong issuer and a tampered payload were refused. The real OPA answered the           `smoke.sh` allow/deny queries (true/false) and `openfga_bootstrap.py` loaded the model, wrote 5 tuples and passed its        fixture checks on a real OpenFGA. Apicurio was not run (its image is on quay.io, unreachable from the sandbox). Still to     do: run `make infra-verify-token` in k3d (the in-cluster Keycloak/JWKS); point `mcp_fab` at the in-cluster OPA               (`WL_OPA_URL`); register the Avro schemas in Apicurio and switch to `AvroKafkaSink` (needs Kafka); wire                      `verify_token`/`authorize` into `apps/api` (P7).
- [ ] OPA for the EDA MCP server and agent graphs (`mcp_eda`, `agents/policy.py`): still in-process.
- [ ] Audit log: ship to Postgres/object storage with object lock, schedule the anchor, add approvals and data-access events   (only MCP fab calls are logged today).
- [ ] Avro: models for `agent.events` and `flow.events`; consumers still read JSON; switch the deployment from `KafkaSink`     to `AvroKafkaSink`.
- [ ] Air-gap: pin digests, add the tool image and models (licence check), write the install script, then time a clean         install. Target is under 1 day.
- [ ] SLOs: services must emit the metrics in `infra/slo/slos.yaml`; mount the rules in Prometheus; Alertmanager routing.
- [ ] DR: Postgres HA + PITR (CloudNativePG/pgBackRest), S3 replication, decide the RTO/RPO (the drill has no default RTO on   purpose), run the drill and paste the report here.
- [ ] Pen test: internal code-level pass done and fixed, see `docs/pentest-findings.md` (PT-01 to PT-09, each with a
  regression test). Still open: engage an external tester, run `docs/pentest-scope.md` against staging, fix and retest.
- [x] Multi-tenant provisioning rendered and unit-tested (`tools/tenancy/provision.py`): namespace `wl-t-<slug>` (Pod          Security `restricted`), default-deny network policy with DNS, same-namespace and data-plane allows only,                     ResourceQuota/LimitRange (compute, PVC and ephemeral disk), no-token service account, bucket-scoped S3 identity, Qdrant      collection and JWT claim, OpenBao key paths.
- [ ] Multi-tenant, still open: apply to a real cluster and prove a CNI that enforces NetworkPolicy blocks tenant A ->         tenant B; load the identity into SeaweedFS and show tenant A cannot list or read tenant B's bucket; run Qdrant with          `service.jwt_rbac` and show a tenant token is refused on another collection; create the OpenBao transit keys and set SSE     on the buckets (nothing creates them yet); external-secrets wiring; a Qdrant-per-tenant option if JWT scoping is not         enough.
- [ ] GA docs.
