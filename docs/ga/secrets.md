# Secrets: production OpenBao

Manifests: `infra/openbao/` (3-node Raft, TLS, PVC per node, hardened pods, transit auto-unseal, restricted NetworkPolicy, Raft snapshot CronJob) and `infra/openbao/external-secrets/` (External Secrets Operator objects). The dev-mode pod in `infra/k3s/openbao.yaml` is in-memory with a throwaway root token and must not be used outside k3d.

**Nothing below has run on a cluster.** The manifests pass `kustomize build` and `kubeconform`, the bootstrap tool runs against an in-memory fake, and the coverage tests below pass; the OpenBao 2.1.0 and External Secrets 0.10.7 images were not pulled, auto-unseal, Kubernetes auth, ExternalSecret sync and snapshot restore were never exercised. Treat every command here as unproven until the drill at the end has been done once and its result pasted into `docs/phase-5-checklist.md`.

## Pieces and who trusts whom
- **Unsealer**: a separate small OpenBao (own failure domain: another cluster, host or account) holding one transit key,       `waferloop-unseal`. The production cluster stores its root key wrapped by that key; every pod unseals itself on restart.     The unsealer never sees a platform secret. *If the unsealer and its key are lost, the production cluster cannot be           unsealed*: back the unsealer up (its own snapshot, Shamir keys held by different people) and keep it in the DR plan. A       cloud KMS can replace it: swap the `seal` stanza in `openbao-config`.
- **Production OpenBao** (`wl-identity`): holds `secret/wl/*` (kv-v2) and `transit/` (per-tenant keys). Audit device:          `stdout` (the pod log stream; retain and ship it like the app audit log).
- **Kubernetes auth**: workloads log in with a short-lived service-account token (audience `openbao`) and get only their       role's policy. OpenBao checks tokens with TokenReview using its own pod token; its service account has only                  `system:auth-delegator`.
- **External Secrets Operator**: the only reader of `secret/wl/platform/*` (read-only policy). Each tenant has its own         namespaced `SecretStore` bound to its own role, so a tenant's ExternalSecret can reach only that tenant's paths.

## One-time setup
1. **Unsealer** (on the separate OpenBao, with an admin token):
   ```
   bao secrets enable transit && bao write -f transit/keys/waferloop-unseal
   bao policy write wl-autounseal infra/openbao/policies/autounseal.hcl
   bao token create -orphan -policy=wl-autounseal -period=720h        # the unseal token; renewed by the seal itself
   kubectl -n wl-identity create secret generic openbao-unseal \
     --from-literal=address=https://<unsealer> --from-literal=token=<token> --from-file=ca.crt=<unsealer-ca.crt>
   ```
2. **TLS**: Secret `openbao-tls` (`tls.crt`, `tls.key`, `ca.crt`) from cert-manager, with SANs for `openbao`,                   `openbao.wl-identity.svc` and `*.openbao-internal`. Then `kubectl apply -k infra/openbao`.
3. **Init** (once, on `openbao-0`; pods 1 and 2 join through `retry_join` and unseal themselves):
   ```
   kubectl -n wl-identity exec openbao-0 -- bao operator init -recovery-shares=5 -recovery-threshold=3 -format=json > init.json
   ```
   Give the 5 **recovery keys** to 5 different people and keep the root token offline until step 4; delete `init.json`.         Recovery keys cannot decrypt anything: they authorize generating a root token and migrating the seal.
4. **Configure** (idempotent; every step is read back; revokes the root token at the end):
   ```
   export BAO_ADDR=https://openbao.wl-identity.svc:8200 BAO_CACERT=ca.crt BAO_TOKEN=<root token>   # via kubectl port-forward
   make openbao-bootstrap
   ```
   It enables kv-v2 `secret`, `transit`, the `stdout` audit device and Kubernetes auth, writes the policies                     `wl-external-secrets`, `wl-platform-admin`, `wl-snapshot`, and the roles `external-secrets` and `wl-snapshot`. It            refuses a sealed or uninitialised OpenBao and any non-https address. For later admin work generate a short-lived token       with the recovery keys (`bao operator generate-root`) and revoke it afterwards; do not keep a standing root token.
5. **Seed the platform secrets** (below), then install External Secrets Operator (Helm chart `external-secrets` 0.10.7,         with its CRDs) and:
   ```
   kubectl -n external-secrets create configmap openbao-ca --from-file=ca.crt=ca.crt
   kubectl apply -k infra/openbao/external-secrets            # INSTEAD of infra/k3s/secrets-dev.yaml
   ```
   Do not apply `infra/k3s` unchanged on top: it would create the dev Secrets and the dev-mode OpenBao under the same names.
   (A production kustomize overlay that drops `secrets-dev.yaml` and the dev `openbao.yaml` from `infra/k3s` is not             written.)

## Platform secrets: path and fields (every field is required; an empty path leaves the ExternalSecret in error and the pod waiting)
| `secret/` path | fields | becomes Secret(s) |
| --- | --- | --- |
| `wl/platform/postgres` | `user`, `password`, `app_password`, `audit_password` | `pg-credentials` (wl-data, wl-workflow, wl-obs, wl-identity) |
| `wl/platform/s3` | `access_key`, `secret_key`, `s3_json` | `s3-credentials` (wl-data, wl-obs) |
| `wl/platform/qdrant` | `api_key` | `qdrant-credentials` |
| `wl/platform/audit` | `wl_audit_hmac_key`, `wl_audit_pg_url`, `wl_audit_s3_bucket`, `wl_audit_s3_endpoint`, `wl_audit_retention_days` | `audit-credentials` |
| `wl/platform/langfuse` | `nextauth_secret`, `salt` | `langfuse-secrets` |
| `wl/platform/grafana` | `user`, `password` | `grafana-admin` |
| `wl/platform/alertmanager` | `page_url`, `ticket_url` | `alertmanager-receivers` |
| `wl/platform/litellm` | `master_key`, `vllm_base_url`, `vllm_api_key` | `litellm-secrets` |
| `wl/platform/keycloak` | `user`, `password` | `keycloak-admin` |
| `wl/platform/openfga` | `datastore_uri` | `openfga-secrets` |
Example: `bao kv put secret/wl/platform/qdrant api_key="$(openssl rand -base64 36)"`. Generate fresh values: the dev values in `secrets-dev.yaml` must never reach this store (a test cannot see your values; the operator must not copy them). The audit retention period (`wl_audit_retention_days`) is a policy decision with no default in the code: COMPLIANCE-mode objects cannot be shortened or deleted before it ends. The audit HMAC key lives only here and in the pods that read it. Tests (`infra/openbao/test_openbao.py`) fail if a Secret that `infra/k3s` workloads reference has no ExternalSecret, if a key differs from `secrets-dev.yaml`, or if an ExternalSecret reads outside `secret/wl/platform/` through the cluster store.

## Per tenant
```
make tenant-render TENANT=<slug>                                   # namespace, network policy, quota, service account
# create the tenant's keys and credentials in OpenBao (what `tenant-apply` does in the dev cluster; production path not wired, see below)
make openbao-tenant TENANT=<slug>                                  # policy wl-tenant-<slug>, role wl-tenant-<slug>, S3 identity merged into secret/wl/platform/s3
python -m tools.openbao.policy <slug> --manifests --ca-file ca.crt | kubectl apply -f -    # namespaced SecretStore + ExternalSecrets
```
The tenant role can log in only from service account `tenant-workload` in `wl-t-<slug>` and its policy reaches only          `transit/{encrypt,decrypt}/wl-tenant-<slug>` and `secret/data/wl/tenants/<slug>/*`. The merge into `s3_json` uses check-and-set: a concurrent change fails the command instead of being lost. External Secrets (in its own namespace) does the fetching, so the tenant's default-deny network policy needs no rule for OpenBao.

## Raft snapshots and restore
`openbao-snapshot` (every 6 h) logs in as `wl-snapshot`, saves and inspects a snapshot, copies it to the bucket              `waferloop-openbao-snapshots` on the DR S3 endpoint (secret `s3-dr-credentials`) and reads it back by checksum. Create that bucket off-site **with Object Lock and a lifecycle rule** (the job writes new keys and never deletes).                       `OpenBaoSnapshotStale` pages after 13 hours without a success. A snapshot holds barrier-encrypted data: restoring it needs the same unsealer key (or a recovery path for it). Restore (unproven; do it once as a drill, in a scratch cluster, and paste the result into the P5 checklist):
```
# 1. scratch cluster with the same openbao-unseal and openbao-tls Secrets; kubectl apply -k infra/openbao; init as in step 3
# 2. fetch the newest snapshot from the bucket, then on the active node:
kubectl -n wl-identity cp openbao.snap openbao-0:/tmp/openbao.snap
kubectl -n wl-identity exec openbao-0 -- env BAO_TOKEN=<generated root token> bao operator raft snapshot restore -force /tmp/openbao.snap
# 3. check: every pod unsealed (`bao status`), kv paths readable, a transit encrypt/decrypt with wl-tenant-<slug> round-trips, ESO syncs
```

## Rules
- Policies grant no `delete`, `sudo` or `*` paths; a test fails if one appears. The snapshot policy is one read on one path.
- A tenant policy reaches only `transit/{encrypt,decrypt}/wl-tenant-<slug>` and `secret/data/wl/tenants/<slug>/*`.
- Roles bind one service account in one namespace, audience `openbao`, tokens of 10 to 15 minutes. A role with a wildcard      fails the bootstrap tests.
- Rotating the unseal token: create a new one with `wl-autounseal`, update `openbao-unseal`, restart pods one at a time.

## Not done
- Any of the above on a cluster; OpenBao 2.1.0 / External Secrets 0.10.7 images not pulled; transit seal against a real        unsealer.
- `make tenant-apply` still talks to the dev-mode OpenBao with the dev root token and is dev-cluster only; there is no         production path that creates a tenant's transit key and writes `secret/wl/tenants/<slug>/{s3,qdrant}` with a scoped token    (the `wl-platform-admin` policy exists for it).
- A production kustomize overlay that replaces the dev secrets and dev OpenBao in `infra/k3s`.
- SeaweedFS 4.07 using OpenBao as a KMS for the SSE-KMS keys is unverified (see the multi-tenant item in the P5 checklist).
- Alert routing for ExternalSecret sync errors (`externalsecret_status_condition`) needs the operator's metrics scraped.
