# Support

waferloop is pre-release, proprietary software maintained by one person. Support is best effort and limited to people who
have been given access under a written agreement (see [`LICENSE`](LICENSE)).

## Where to go

| You need | Go to |
| --- | --- |
| to report a security problem | [`SECURITY.md`](SECURITY.md): email, privately. Never a public issue |
| to report a bug | an issue using the bug template. Say what you ran, what you expected, what happened, the commit, the tool image (or "stand-in", or "none"), and what you did not run |
| to propose a feature | an issue using the feature template, or an RFC for a new agent, a schema change or a contract change (see [`CONTRIBUTING.md`](CONTRIBUTING.md)) |
| a license, pilot or partnership conversation | <badigernaveen2@gmail.com> |
| to report a conduct problem | [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) |
| to know what works today | the status table in [`README.md`](README.md) and the phase checklists in [`docs/`](docs/) |

## Before you ask

1. Read the status in the README. Most things that "do not work" are listed there as not built, not run, or not met.
2. Read the phase checklist for the area (`docs/phase-N-checklist.md`) and its "Open" items.
3. Check the [operations notes](docs/ga/operations.md), [install notes](docs/ga/install.md) and the
   [air-gap guide](docs/airgap-install.md). These are written but not yet exercised on a real cluster, and say so.
4. Run `make lint test` on a clean checkout and `pytest -rs` for the area you use, to see what was skipped and why.

## What to include in a request

- the commit you are on, your Python and OS versions, and whether Docker and the pinned tool image (`make image`) were
  available
- the exact command and the full output, with secrets removed
- whether you used real data (do not send it; reproduce with synthetic data)
- for evals: the suite, the PDK, whether the LLM arm ran (`WL_GATEWAY_URL`), and the report file

## What is not supported

- production use: nothing is deployed or signed off for production yet
- running waferloop without a written agreement, and redistributing it
- advanced-node or NDA-PDK signoff, autonomous equipment control, and any tape-out guarantee (non-goals in the README)
