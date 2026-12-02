# P7 checklist: API and web UI (blueprint L6)

Exit: an authenticated user can start a design run and watch it from the browser.
**Not met: the API is read-only and unauthenticated, and the UI only shows repo status.**

## Done and verified
- [x] FastAPI gateway (`apps/api/main.py`): `/healthz`, `/v1/pdks`, `/v1/checklists[/{phase}]`
  (parsed from `docs/phase-*-checklist.md`), OpenAPI at `/docs`. Serves repo metadata only; no
  database, no tenant data.
- [x] Static web UI (`apps/web/index.html`): PDK list and per-phase checklist progress, no build step.
- [x] Tests (`apps/api/test_main.py`) run in `pytest -q` and CI; `make api` serves on :8000.

## Open
- [ ] AuthN/Z: Keycloak OIDC and OpenFGA checks in front of every endpoint that reads tenant data
  (`data/authz.py` exists, nothing calls it yet).
- [ ] Call `data/rls_guard.py` at API startup once a Postgres connection is added.
- [ ] Design endpoints: submit a spec, start the `design_wf` Temporal workflow, poll status, fetch
  artifacts.
- [ ] Approval endpoint for the human gates (`approval` table).
- [ ] Fab endpoints: excursions, SPC charts, SOP copilot.
- [ ] Next.js UI, KLayout/Surfer viewers (the static page is a stopgap).
- [ ] API p95 under 500 ms measured against `infra/slo/slos.yaml`.
