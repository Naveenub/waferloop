# k3s dev cluster

Postgres, SeaweedFS (S3), Qdrant, Temporal, Langfuse, Prometheus, Grafana and the identity stack (Keycloak, OpenFGA, OPA, Apicurio) on k3s (via k3d). Dev only: credentials in `secrets-dev.yaml` are throwaway; real environments use OpenBao (`../openbao`, not applied by this overlay).

    make cluster-up      # k3d cluster (k3s v1.30, traefik disabled)
    make infra-apply     # kubectl apply -k infra/k3s, waits for rollouts
    make db-migrate      # alembic upgrade head via temporary port-forward
    make infra-smoke     # in-cluster health checks
    make infra-validate  # offline schema check (also runs in CI)

| Namespace | Services |
| --- | --- |
| wl-data | postgres (db `waferloop`, plus `temporal`, `temporal_visibility`, `langfuse`), seaweedfs-s3:8333, qdrant:6333/6334 |
| wl-workflow | temporal:7233 (namespace `waferloop`), temporal-ui:8080 |
| wl-obs | langfuse:3000, prometheus:9090 (SLO rules from `infra/slo`), alertmanager:9093, grafana:3000 |
| wl-identity | keycloak:8080, openfga:8080/8081, opa:8181, apicurio:8080 (Confluent API at `/apis/ccompat/v7`) |

Identity stack (`identity.yaml`; config comes from `infra/auth` and `mcp/fab/policy` via kustomize):
- Keycloak runs `start-dev` on database `keycloak` and imports `infra/auth/keycloak-realm.json`. A dev-only init step          (`infra/auth/dev_realm.py`) rewrites `sslRequired` to `external` and the placeholder redirect URI (the committed realm,      `all`, would refuse plain HTTP), enables password grant and adds the user `dev-engineer` (tenant `acme`, role `engineer`,    id = username so `sub` matches the OpenFGA tuples). `tenant_id` is declared in the realm's user profile (admin-only):        Keycloak >= 24 drops undeclared attributes. Issuer: `http://keycloak.wl-identity:8080/realms/waferloop` (fixed with          `KC_HOSTNAME`). Admin login: `keycloak-admin` secret.
- OpenFGA (database `openfga`, no authn: `data.authz.OpenFga` sends no credentials). Job `openfga-bootstrap` creates the       `waferloop` store, loads `openfga-model.json`, writes the dev tuples (`openfga-dev-tuples.json`), runs the fixture checks    against the live server and publishes `store_id` / `model_id` to `cm/openfga-ids`:                                           `kubectl -n wl-identity get cm openfga-ids -o yaml`.
- OPA serves `mcp/fab/policy/fab.rego` + `data.json` and `mcp/eda/policy/eda.rego` + `data.json` (two ConfigMaps; re-apply     and restart `deploy/opa` after regenerating either `data.json`). Point the fab and EDA MCP servers and the agent graphs      at `WL_OPA_URL=http://opa.wl-identity:8181`.
- Apicurio uses Postgres storage (database `apicurio`).

Sign-in and design runs from the host (needs the `api,auth,temporal,flow` extras, `make web-build`, and the tool image
for real EDA results). The token issuer is the in-cluster name, so the browser and the API must resolve it:
1. Add `127.0.0.1 keycloak.wl-identity` to `/etc/hosts`.
2. `kubectl -n wl-identity port-forward svc/keycloak 8080:8080`,                                                                `kubectl -n wl-identity port-forward svc/openfga 18081:8080`,                                                                `kubectl -n wl-workflow port-forward svc/temporal 7233:7233` (one terminal each).
3. Export `WL_OIDC_ISSUER=http://keycloak.wl-identity:8080/realms/waferloop`, `WL_OPENFGA_URL=http://localhost:18081`,
   `WL_OPENFGA_STORE_ID` and `WL_OPENFGA_MODEL_ID` (from `cm/openfga-ids`), `WL_AUDIT_PATH` and `WL_AUDIT_HMAC_KEY`.
4. `make worker` as a non-root user (the sandbox refuses root) and `make api`, then open `http://localhost:8000`
   and sign in as `dev-engineer` / `waferloop-dev`; the dev project id is `demo`.

Buckets created by a Job: `waferloop-artifacts`, `waferloop-logs`, `langfuse-events`.
UIs: `kubectl -n wl-obs port-forward svc/grafana 3001:3000` (admin / waferloop-dev), same pattern for Temporal UI and  Langfuse.

## Known limits
- Langfuse is v2 (Postgres only). v3 needs ClickHouse, Redis and a worker.
- Loki and Tempo are not deployed yet; Grafana has Prometheus and Postgres datasources only.
- Only `apps/api` calls the identity stack (P7: `apps/api/auth.py`, tested with stubs, not yet run against this cluster).     `make infra-smoke` gets a token for the dev user and checks its claims; `make infra-verify-token`                            (`infra/auth/verify_live.py`) runs `verify_token` on it against the live JWKS   and checks that a wrong audience, wrong      issuer and tampered payload are refused. Run against Keycloak 26.0.7 outside the cluster (see docs/phase-5-checklist.md);    not yet seen passing in k3d.
- `wl-api` (`api.yaml`, image from `make api-image`) runs in `wl-data`; `make db-migrate` ends with `make api-wire`, which copies the OpenFGA ids and restarts it. No design worker is deployed, so submitted runs stay queued and the `wl-design-worker` scrape target is down. Alertmanager webhook URLs are dev placeholders (secret `alertmanager-receivers`).
- Single replicas, no backups. HA and CloudNativePG/pgBackRest belong to P5.
- Image tags are pinned by hand and were not pulled during authoring; confirm on first `infra-apply`.
- Grafana is AGPL: it runs as its own container and is never linked into our code.
