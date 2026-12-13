# Install

Prerequisites: a Kubernetes 1.30+ cluster with a NetworkPolicy-enforcing CNI and a default StorageClass, `kubectl`, Python 3.12,
and (production) cert-manager and the CloudNativePG operator. The dev path uses k3d.

## Online
1. `make supply-check` (every image has a version tag; OpenBao overlay checks pass).
2. Dev only: `make cluster-up && make audit-image && make infra-apply`, then `make infra-smoke` and `make db-migrate`.
3. Production: replace `infra/k3s/secrets-dev.yaml` with real secrets (see [secrets.md](secrets.md)); the dev overlay must not
   reach a production cluster (`make` targets refuse any context except `k3d-waferloop-dev`).
4. Apply `infra/openbao` and initialise it ([secrets.md](secrets.md)), then `kubectl apply -k infra/dr` for the HA database.
5. Per tenant: `make tenant-render TENANT=<slug>` renders the manifests into `build/tenants/<slug>`; load the policy from `make openbao-policy TENANT=<slug>`.

## Air-gapped
1. On a connected host pin every digest in `infra/airgap/manifest.yaml` (`docker pull <ref> && docker inspect --format '{{index .RepoDigests 0}}' <ref>`); `build` refuses `digest: null`.
2. `python -m tools.airgap.bundle build --src <dir with the .tar files> --out <bundle>`, then record the printed root hash out of band.
3. Move the bundle across; on the target run `python -m tools.airgap.bundle verify <bundle> --root <root-hash>`. An unanchored verify is refused.
4. Load the images into the cluster registry and continue from step 3 above.

Not yet done: models and the tool image are not in the manifest (licence check pending), there is no install script, and the
under-one-day target has not been timed.

## Check after install
`make infra-smoke` passes; `kubectl -n wl-identity get pods` shows `openbao-0..2` Ready and unsealed; the `audit-verify` CronJob succeeds once.
