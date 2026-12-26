#!/usr/bin/env bash
# Step 4: k3d for P5 and P7. Run from the repo root as a NON-root user.
# First add to /etc/hosts:  127.0.0.1 keycloak.wl-identity
set -euo pipefail
[ "$(id -u)" -ne 0 ] || { echo "do not run as root" >&2; exit 2; }
grep -q 'keycloak\.wl-identity' /etc/hosts || { echo "add keycloak.wl-identity to /etc/hosts" >&2; exit 2; }
mkdir -p build/step4
exec > >(tee "build/step4/step4-$(date +%F-%H%M).log") 2>&1
. .venv/bin/activate

# P5: deploy, then prove tenant isolation
make p5-deploy
make p5-prove
make pentest-retest

# P7: UI, API and worker against the cluster
make web-build
pids=()
trap 'kill "${pids[@]}" 2>/dev/null || true' EXIT
kubectl -n wl-identity port-forward svc/keycloak 8080:8080 & pids+=($!)
kubectl -n wl-identity port-forward svc/openfga 18081:8080 & pids+=($!)
kubectl -n wl-workflow port-forward svc/temporal 7233:7233 & pids+=($!)
sleep 5

export WL_OIDC_ISSUER=http://keycloak.wl-identity:8080/realms/waferloop
export WL_OPENFGA_URL=http://localhost:18081
WL_OPENFGA_STORE_ID=$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.store_id}')
WL_OPENFGA_MODEL_ID=$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.model_id}')
export WL_OPENFGA_STORE_ID WL_OPENFGA_MODEL_ID
export WL_AUDIT_PATH="$PWD/build/step4/audit.jsonl"
export WL_AUDIT_HMAC_KEY="$(openssl rand -hex 32)"

make worker & pids+=($!)
echo "Open http://localhost:8000 and sign in as dev-engineer. Ctrl-C to stop."
make api
