## What and why

<!-- One or two sentences: what changes, and why. Link the ADR, RFC or phase checklist item. -->

## What I ran

<!-- Paste the commands and the result. Say "not run" for anything you did not run. A skipped test is not a pass. -->

- [ ] `make lint test`
- [ ] `make ci` (if this touches evals, licences, analog or the fab plane)
- [ ] `make web-build web-test` (if this touches `apps/web`)
- [ ] `make pentest-retest` (if this touches a security control)
- [ ] a live or real-tool path (database, ClickHouse, Docker, the tool image, a cluster): <!-- which one, or "not run" -->

## Checklist

- [ ] New behavior has tests, including the failure path (tool, model or network wrong)
- [ ] It fails closed: missing metric, unset config or unreachable policy engine denies or errors
- [ ] No gate, threshold or check was lowered to make something pass
- [ ] Phase checklist and README status updated, and a box is ticked only if a run is recorded
- [ ] `CHANGELOG.md` has an entry under `[Unreleased]` (and under Security for a security fix)
- [ ] No secret, credential, customer or partner data, or generated `*.gds` in the diff
- [ ] New dependency, image, model or PDK: `THIRD_PARTY_NOTICES.md` updated, `make licence-check` and `make supply-check` run
- [ ] OPA data regenerated if `agents/policy.py` or `mcp/fab/mcp_fab/policy.py` changed
- [ ] Alembic migration with a forced RLS policy and a `wl_app` grant if a tenant table changed

## Security impact

<!-- Does this change sandbox policy, authentication or authorization, an MCP or OPA policy, the audit log, secrets handling,
     or how untrusted text reaches a prompt? If yes, name the reviewer who signed off. If no, write "none". -->

## Not covered

<!-- What this change does not do or does not prove (for example "tested with stubs only, not against a live Keycloak"). -->
