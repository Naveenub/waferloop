# Threat model (draft, required before any customer data)

Untrusted inputs: RTL comments, tool logs, PDFs/datasheets, equipment data.
Controls: fence/strip untrusted text, OPA tool policy (default deny), approvals for side effects,
no-network non-root read-only sandboxes (see sandbox-policy.md), per-tenant namespace/RLS/keys, immutable audit log.
Sandbox escape review: desk review done, findings and open items in runtime-escape-review.md (sign-off needs a recorded gVisor/Kata smoke run).

Written, not yet run: production OpenBao (`infra/openbao`), SBOM/cosign/Trivy gate (`.github/workflows/supply-chain.yml`). 

Open items: running both, proving per-tenant isolation (`tools/tenancy/`) on a live cluster.
