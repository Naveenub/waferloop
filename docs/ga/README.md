# Waferloop GA documentation

Status: **written, not yet exercised on a cluster.** Every command here is taken from a Makefile target or manifest in this
repo, but the P5 exit criteria (pen test closed, DR drill passed, air-gapped install under one day) are still open, see
[`../phase-5-checklist.md`](../phase-5-checklist.md). Do not cite this folder as proof that GA is reached.

| Doc | For | Content |
|---|---|---|
| [install.md](install.md) | platform operator | online and air-gapped install, in order, with the check after each step |
| [secrets.md](secrets.md) | platform operator | production OpenBao: auto-unseal, init, auth roles, ExternalSecrets, snapshots and restore, per-tenant keys |
| [supply-chain.md](supply-chain.md) | release engineer | what the CI gate blocks, how to verify an image and its SBOM |
| [operations.md](operations.md) | on-call | SLOs and alerts, backup and DR, audit verification, tenant onboarding |

Related: [`../dr-runbook.md`](../dr-runbook.md), [`../pentest-scope.md`](../pentest-scope.md), [`../threat-model.md`](../threat-model.md).
