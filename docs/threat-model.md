# Threat model (draft, required before any customer data)

Untrusted inputs: RTL comments, tool logs, PDFs/datasheets, equipment data.
Controls: fence/strip untrusted text, OPA tool policy (default deny), approvals for side effects,
no-network non-root read-only sandboxes (see sandbox-policy.md), per-tenant namespace/RLS/keys, immutable audit log.
Open items: sandbox escape review (gVisor/Firecracker), secrets flow via OpenBao, SBOM/cosign gating.
