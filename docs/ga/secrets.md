# Secrets: production OpenBao

Manifests: `infra/openbao/` (3-node Raft, TLS, PVC per node, hardened pods, restricted NetworkPolicy). The dev-mode pod in
`infra/k3s/openbao.yaml` is in-memory with a throwaway root token and must not be used outside k3d.

## One-time init (operator ceremony; not automated on purpose)
```
kubectl -n wl-identity exec openbao-0 -- bao operator init -key-shares=5 -key-threshold=3 -format=json > init.json
# distribute the 5 unseal keys to 5 different people, store the root token offline, then delete init.json
kubectl -n wl-identity exec -it openbao-0 -- bao operator unseal     # 3 keys, on each of openbao-0..2
```
Auto-unseal (cloud KMS or a transit OpenBao) is preferred where available: add a `seal` stanza to `openbao-config`.

## After init
```
bao secrets enable -path=secret kv-v2 && bao secrets enable transit
bao audit enable file file_path=/openbao/data/audit.log      # needs a writable path; ship it like the app audit log
bao policy write wl-external-secrets infra/openbao/policies/external-secrets.hcl
bao policy write wl-platform-admin   infra/openbao/policies/platform-admin.hcl
make openbao-policy TENANT=acme | bao policy write wl-tenant-acme -
```
Then enable Kubernetes auth bound to the external-secrets service account and the `wl-external-secrets` policy, and stop using the root token.

## Rules
- Policies grant no `delete`, `sudo` or `*` paths; a test fails if one appears.
- A tenant policy reaches only `transit/{encrypt,decrypt}/wl-tenant-<slug>` and `secret/data/wl/tenants/<slug>/*`.
- Replace `audit-credentials`, `s3-credentials` and `qdrant-credentials` dev values with ExternalSecrets reading `secret/wl/*`; decide the audit HMAC key source and retention.
- Raft backups: `bao operator raft snapshot save` on a schedule, stored off-site; restore is part of the DR drill.

Not done: nothing here has run on a cluster; Kubernetes auth roles, snapshot CronJob and the ExternalSecret objects are not written.
