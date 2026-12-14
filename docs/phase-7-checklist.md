# P7 checklist: API and web UI (blueprint L6)

Exit: an authenticated user can start a design run and watch it from the browser.
**Not met: the tenant endpoints are authenticated, but there is no design endpoint yet, so a user cannot start a run.**

## Done and verified
- [x] FastAPI gateway (`apps/api/main.py`): `/healthz`, `/v1/pdks`, `/v1/checklists[/{phase}]` (parsed from
  `docs/phase-*-checklist.md`), OpenAPI at `/docs`. Serves repo metadata only; no database, no tenant data.
- [x] Static web UI (`apps/web/index.html`): PDK list and per-phase checklist progress, no build step.
- [x] Tests (`apps/api/test_main.py`) run in `pytest -q` and CI; `make api` serves on :8000.
- [x] AuthN/Z (`apps/api/auth.py`): `GET /v1/me` and every `/v1/tenants/{tenant_id}/...` route need a Keycloak access token   (`authz.verify_token` against the realm JWKS, 401 otherwise, 503 if the issuer is unset or the JWKS is unreachable) and     `authz.authorize` (role, tenant match, and OpenFGA `can_view` on `project:<id>` for project routes; 403 otherwise). Every   decision is audited when `WL_AUDIT_PATH` is set. Routes: `/v1/tenants/{t}/projects/{p}` (`design:read` + `can_view`; ids    only, no project store yet) and `/v1/tenants/{t}/audit` (`audit:read`, this tenant's records only). `/v1/pdks`,             `/v1/checklists`, `/healthz`, `/metrics` and `/v1/auth/config` stay public: none reads tenant data.                         `apps/api/test_auth.py` also fails if a new tenant route is added without the guard.
- [x] UI sign-in (`apps/web/index.html`): authorization code + PKCE against the new public Keycloak client `waferloop-web`    (`infra/auth/keycloak-realm.json`; its tokens carry `aud waferloop-api` and `tenant_id`). The access token is kept in       memory only; the CSP gains the realm origin in `connect-src` and nothing else. Env: `WL_OIDC_ISSUER`, `WL_OIDC_AUDIENCE`,   `WL_OIDC_JWKS_URL`, `WL_OIDC_BROWSER_URL`, `WL_OPENFGA_URL`, `WL_OPENFGA_STORE_ID`, `WL_OPENFGA_MODEL_ID`; set              `WL_AUDIT_REQUIRED=1` where the API is deployed.
- Verified with stubs only (throwaway RSA key, fake OpenFGA): the auth path has not been run against a live                   Keycloak/OpenFGA in k3d, and the browser flow has not been run in a browser.

## Open
- [ ] Run the auth path for real: `make cluster-up infra-apply`, start `make api` with the env above, sign in from the        browser as `dev-engineer`, and see `/v1/me` and the `can_view` check pass and a wrong tenant refused. Not done: no          Keycloak, OpenFGA or browser in the sandbox this was written in.
- [ ] Write OpenFGA tuples from the API when users and projects are created (only the dev fixtures exist), and add a dev      `auditor` user so `/v1/tenants/{t}/audit` can be tried by hand.
- [x] `data/rls_guard.py` runs at API startup (`apps/api/main.py` lifespan): with `WL_APP_PG_URL` set the API connects as     `wl_app` and refuses to start if the connection would bypass RLS; unset = no database, guard skipped. Tested with a stub    connection only (`apps/api/test_main.py`), not against a live Postgres.
- [ ] Design endpoints: submit a spec, start the `design_wf` Temporal workflow, poll status, fetch artifacts.
- [ ] Approval endpoint for the human gates (`approval` table).
- [ ] Fab endpoints: excursions, SPC charts, SOP copilot.
- [ ] Next.js UI, KLayout/Surfer viewers (the static page is a stopgap).
- [ ] API p95 under 500 ms measured against `infra/slo/slos.yaml`.
