# Supply chain gate

Workflow: `.github/workflows/supply-chain.yml`. Local parts: `make supply-check`, `make sbom IMAGE=<ref>`, `make image-scan IMAGE=<ref>`.

| Step | Blocks the merge when |
|---|---|
| Trivy `fs` (misconfig, secrets) | any HIGH/CRITICAL; `infra/k3s/secrets-dev.yaml` is excluded (throwaway dev values) |
| Trivy on every manifest image | HIGH/CRITICAL with a fix available; an image without a version tag fails earlier in `tools.supplychain.images`; images with an unexpired entry in `tools/supplychain/image-waivers.txt` only warn |
| Trivy on the built `audit-ship` image | same |
| Syft SBOM (SPDX JSON) | always produced, uploaded as an artifact |
| cosign sign + attest SBOM (main only, keyless OIDC) | signing, attestation or either verify fails |

Verify a released image:
```
cosign verify --certificate-identity "https://github.com/<org>/waferloop/.github/workflows/supply-chain.yml@refs/heads/main" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com ghcr.io/<org>/audit-ship@sha256:<digest>
cosign verify-attestation --type spdxjson <same flags> ghcr.io/<org>/audit-ship@sha256:<digest>
```

Known gaps: only `audit-ship` is built and signed (the tool image `make image` and the API/worker images are not in CI); third-party images
are scanned but not signature-verified at admission (no Kyverno/policy-controller yet); GitHub Actions are pinned by tag, not SHA;
`--ignore-unfixed` lets unfixed HIGH findings through, record them in the release notes; the workflow has never run.
