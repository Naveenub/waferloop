# Contributing to waferloop

waferloop is proprietary software (see [`LICENSE`](LICENSE)). This file is for the people the Owner has given access to:
the maintainer, collaborators, and partners working under a written agreement. It explains how to set up, what the
quality bar is, and the project-specific rules that keep the safety and honesty properties of the platform intact.

## Before you start

- **Contributions need a written agreement.** Code, documentation or data is merged only if a contributor agreement with
  the Owner is on file (see section 7 of the license). If you do not have one, open an issue to discuss the idea instead
  and ask for the agreement at <badigernaveen2@gmail.com>.
- **Security problems are not issues.** Report them privately as described in [`SECURITY.md`](SECURITY.md).
- **Behavior in the project** follows [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).
- **Questions and support** go through [`SUPPORT.md`](SUPPORT.md).
- **Big changes start as a proposal.** A new agent, a schema change or a change to a security control needs an RFC or an
  ADR first (see [Decisions and proposals](#decisions-and-proposals)). Small fixes do not.

## Set up

You need Python 3.12 or newer. Node 22 or newer is needed only for `apps/web`.

```
python -m venv .venv && . .venv/bin/activate
make install            # pip install -e ".[all]"
pre-commit install      # optional: ruff, ruff-format, end-of-file, trailing whitespace, YAML check
```

`make install` pulls every extra, including `torch`. CI installs the CPU wheel first so that it does not download the
CUDA build: `pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu`. The `ngspice` package (apt) is needed for the analog tests. Docker and the pinned tool image (`make image`) are needed only for the targets that run real EDA tools; Docker, `k3d` and `kubectl` only for the dev cluster. The README's [Quickstart](README.md#quickstart) lists every target.

Everyday commands:

| Command | What it does |
| --- | --- |
| `make lint` | `ruff check .` and `ruff format --check .` (line length 100, Python 3.12) |
| `make test` | `pytest -q` over every directory in `testpaths` of `pyproject.toml` |
| `make ci` | lint, test, licence check, air-gap manifest check, smoke-suite dry run, fab eval, analog surrogate gate |
| `make web-build` / `make web-test` | typecheck and static export of the UI / unit tests of the PKCE and viewport helpers |
| `make licence-check` | the secsgem boundary and notice gate (`REQUIRE_SIGNOFF=1` is the release variant) |
| `make pentest-retest` | re-runs every regression test recorded in `docs/pentest-register.json` |
| `make infra-validate` | `kubeconform` over the dev-cluster and model-serving manifests (needs `kubectl` and `kubeconform`) |

CI (`.github/workflows/ci.yml`) is the reference for what must pass: ruff, pytest, the `--dry-run` of the smoke, P1, P2 and
spec-to-RTL suites, `make fab-eval`, the web build and tests, the sandbox smoke on `runc` and on gVisor, manifest
validation, and a real k3d cluster run. `.github/workflows/supply-chain.yml` adds Trivy, Syft and cosign.

### Tests that need more than a checkout

Tests that need a tool, a server or a network skip themselves when it is missing, so a green local run does not mean
they ran. Check the skip report (`pytest -rs`) for the area you changed. Opt-in live tests:

| Variable | Enables |
| --- | --- |
| `WL_PG_URL` (superuser URL), or Postgres 16 server binaries on `PATH` | row-level-security, audit-shipping and pilot persistence tests against a real Postgres |
| `WL_CH_LIVE_URL` | the live ClickHouse row-policy test |
| `WL_DOCKER_SMOKE=1` | the analog gate through the sandboxed `DockerRunner` |
| `WL_SMOKE_IMAGE` | `make sandbox-smoke` on any pulled image that has `sh` and coreutils |
| `WL_BGEM3_MODEL` | the real bge-m3 embedding test (`make bgem3-live`) |
| `WL_HSMS_LIVE_ENDPOINT`, `WL_HSMS_LIVE_DICT` | HSMS against a real tool or vendor simulator (`make hsms-live`) |
| `WL_GATEWAY_URL` | the LLM arms of the evals and `make fab-copilots-live` |

## Workflow

- **Trunk-based development.** Short-lived branches off `main`, small pull requests, `main` always green. Delete the branch
  after the merge.
- **Commits.** An imperative one-line summary (under about 72 characters), then a body that says why. Reference the ADR,
  RFC or checklist item the change belongs to. One logical change per commit.
- **Pull requests.** Fill in the template. Say what you ran and what you did not run. A pull request that changes a
  security control, the schema, the sandbox policy or a gate threshold needs a named reviewer other than its author, and
  the pull request says who signed off.
- **Changelog.** Add a line under `[Unreleased]` in [`CHANGELOG.md`](CHANGELOG.md) for every user-visible change, and under
  Security for every security fix. Releases follow semantic versioning on a two-week train.
- **Formatting.** `ruff format` is the formatter. Files end with a newline and have no trailing whitespace.

## The rules of this repository

These come from the charter in the README and from defects found along the way. A review will check them.

1. **Tools verify, the model proposes.** A verdict (clean, proved, passed, closed) comes from a tool's exit code and parsed
   output, never from model text. A model may suggest a patch, a lemma or a config; it may not override a tool result,
   approve a gate or widen a permission. An unrecognized log is `error`, not a pass.
2. **Fail closed.** Missing metric, unreadable report, unset configuration, unreachable policy engine, malformed token: deny
   or error. A skipped signoff step is `signoff_missing`, never clean. A security setting must not have a default that
   switches the control off.
3. **Never lower a gate to make a run pass.** If a PDK misses its threshold, fix the cause (config, tuner ladder, RTL
   fixes), not the number. If a result is not measured, the docs say "unmeasured", not a guess.
4. **A checklist box is ticked only by a recorded run.** The phase checklists (`docs/phase-N-checklist.md`) are the
   project's source of truth, and the README status table is derived from them. Write what ran, on what (host tools,
   stand-in image, the pinned image), and what did not. Use "not run" plainly. Never present a fake, stub or simulated
   result as a measurement. Items are `- [ ]` or `- [x]` at the start of a line: `apps/api` parses exactly that to report
   progress.
6. **Untrusted text stays fenced.** RTL, logs, specs, PDFs, SOPs and partner CSVs are data. Put them in a prompt only
   through `adapters/untrusted.py` (`defang`, `safe_name`), and never let them change a system prompt or a tool permission.
7. **Everything that runs hostile input runs in the sandbox.** Tool containers follow
   [`docs/sandbox-policy.md`](docs/sandbox-policy.md). Changing that policy needs an ADR and a security reviewer, and
   `adapters/open/test_sandbox_policy.py` must change in the same pull request. No exceptions for network or privileges.
9. **Policy tables have one source.** `agents/policy.py` (`ALLOWED_TOOLS`, `DEFAULT_CAPS`) is the source of the EDA OPA
   data; `mcp/fab/mcp_fab/policy.py` is the source of the fab data. After changing either, regenerate the data and commit
   it, and a drift test will tell you if you forgot:

   ```
   PYTHONPATH=.:mcp/eda python -m mcp_eda.opa export > mcp/eda/policy/data.json
   PYTHONPATH=.:mcp/fab python -m mcp_fab.opa export > mcp/fab/policy/data.json
   ```

   Re-apply the ConfigMaps and restart `deploy/opa` in a cluster. A new agent also needs an RFC, an entry in the allow-list
   with only the tools its loop calls, and tests for the tools it must not call.
11. **Tenant data is isolated by the database.** A new tenant-scoped table needs an Alembic migration with a policy that has
   `USING` and `WITH CHECK`, `FORCE ROW LEVEL SECURITY`, a grant to `wl_app` only after the policy exists, and a test in the
   style of `data/test_fab_rls.py`. Application code connects as `wl_app`, never as the owner. A schema change needs an RFC.
12. **Licence hygiene.** Copyleft tools (OpenSTA, KLayout, Netgen, Xschem, Xyce: GPL; Grafana, Loki, Tempo: AGPL) run as
   separate processes or containers and are never imported or linked into waferloop code. `secsgem` (LGPL) is imported only
   in `fab_ingest/hsms.py`, as an optional extra, and is never vendored or installed in an image. Before you add a
   dependency, image, model or PDK, check its licence, add it to [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), and run
   `make licence-check`. A new container image needs a version tag (`make supply-check`) and an entry in
   `infra/airgap/manifest.yaml`. A model needs a reviewed licence and acceptable-use terms before it goes in a bundle.
13. **No secrets, no customer data.** No credential, token, key, real customer or partner data, or generated layout
    (`*.gds`, `*.oas`) in the repository, a log, a prompt or a test fixture. Development secrets live only in
    `infra/k3s/secrets-dev.yaml` and must stay obviously fake. Tests use synthetic data.
14. **Reproducible by construction.** Pin by revision or digest (see `images/tools.lock.env`), record tool versions in the
    run manifest, and keep a run reproducible from its inputs, tool versions and config hash.
16. **Every fix gets a regression test,** named for what it prevents. A security fix is also recorded in
    `docs/pentest-register.json` and `docs/pentest-findings.md` and tagged `test_pentest_*` when it came from a finding.

## Definition of done

A change is ready for review when:

- `make lint test` passes, and `make ci` passes for anything that touches evals, licences, analog or the fab plane
- new behavior has tests, including the failure path (what does it do when the tool, the model or the network is wrong)
- you ran the relevant live test or real-tool path if you changed one, or the pull request says plainly that you did not
- docs are updated in the same pull request: the phase checklist item, the README if a count, status or command changed,
  and `THIRD_PARTY_NOTICES.md` if a dependency changed
- `CHANGELOG.md` has an entry
- no new warning from `make licence-check`, and no new unpinned image

## Decisions and proposals

- **ADR** (`docs/adr/`): every cross-cutting decision (a stack choice, a change to a control table). Copy the shape of
  `001-stack-decisions.md`: status, date, decision, consequences.
- **RFC**: a new agent, a schema change, or a change to a public contract (`FlowBackend`, `StageResult`, the API). There is
  no template yet; send a short written proposal (problem, options, the choice, what it costs, what it changes in the
  security model) to the Owner before you write the code.
- **Evals** gate model, prompt and tool-version changes. A change that could move a metric runs the affected suite and puts
  the numbers, or "not run", in the pull request. A weekly eval report is the target.

## Where things live

The README's [Layout](README.md#layout) section maps the repository. The short version: `adapters/` wraps tools behind
`FlowBackend`, `agents/` holds the LangGraph agents and the tool policy, `mcp/` exposes tools to agents, `services/` holds 
the domain code, `data/` the schema and isolation code, `eval/` the benchmarks and gates, `apps/` the API and UI, `infra/` 
the cluster manifests, `tools/` the runners and release tooling, and `docs/` the checklists, threat model and runbooks.

## Releases

Semantic versioning, a release train every two weeks, and a public changelog. `pyproject.toml` carries `0.0.1`; nothing has
been released. Before a release: `make licence-check REQUIRE_SIGNOFF=1`, `make airgap-release-check`, `make pentest-ga`
(these three fail today by design, see the P3 and P5 checklists), and a green supply-chain workflow.
