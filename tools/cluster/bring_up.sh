#!/usr/bin/env bash
# Bring up the k3d dev cluster and collect P5 evidence, or run sign-in + design runs against it (P7).
#   tools/cluster/bring_up.sh p5    deploy, then prove tenant isolation; logs in build/p5/
#   tools/cluster/bring_up.sh p7    port-forwards, design worker and API on this machine (Ctrl-C stops all)
# Run as a normal user in the docker group (the tool sandbox refuses root). Dev cluster and dev credentials only.
set -euo pipefail
cd "$(dirname "$0")/../.."
mode=${1:-}
case "$mode" in p5 | p7) ;; *) echo "usage: $0 p5|p7" >&2; exit 2 ;; esac
die() { echo "bring_up: $*" >&2; exit 1; }

[ "$(id -u)" != 0 ] || die "run as a normal user, not root"
for c in docker k3d kubectl make curl python3; do command -v "$c" >/dev/null || die "$c is not installed"; done
docker info >/dev/null 2>&1 || die "cannot reach Docker (is it running, and are you in the docker group?)"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || die "Python 3.12 or newer is required"

[ -x .venv/bin/python ] || python3 -m venv .venv
# shellcheck disable=SC1091
. .venv/bin/activate
pip install -q -e ".[dev,data,flow,temporal,auth,api,mcp]"

# One row per tenant: without it a design run cannot store its results.
add_tenants() {
  local t
  for t in acme globex; do
    echo "insert into tenant(id, name) values (gen_random_uuid(), '$t') on conflict (name) do nothing;"
  done | kubectl -n wl-data exec -i statefulset/postgres -- \
    psql -U waferloop -d waferloop -v ON_ERROR_STOP=1 -q -f -
}

if [ "$mode" = p5 ]; then
  make p5-deploy
  add_tenants
  make p5-prove
  echo "Done. Paste build/p5/deploy-*.log and isolation-*.log into docs/phase-5-checklist.md."
  exit 0
fi

# ---- p7
make require-dev-context
grep -qE '^127\.0\.0\.1[[:space:]].*keycloak\.wl-identity' /etc/hosts ||
  die "add this line to /etc/hosts first:  127.0.0.1 keycloak.wl-identity"
command -v node >/dev/null || die "Node 22+ is needed for the web UI"
docker image inspect "$(sed -n 's/^IMAGE_TAG=//p' images/tools.lock.env)" >/dev/null 2>&1 ||
  echo "WARNING: tool image not built (make image); runs will fail at synthesis."
python3 - 8080 18081 7233 5432 8333 8000 <<'PY' || die "free that port and rerun"
import socket, sys
for port in map(int, sys.argv[1:]):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        sys.exit(f"port {port} is already in use")
    s.close()
PY

secret() { kubectl -n wl-data get secret "$1" -o jsonpath="{.data.$2}" | base64 -d; }
ids() { kubectl -n wl-identity get configmap openfga-ids -o jsonpath="{.data.$1}"; }

pids=()
trap 'kill "${pids[@]}" 2>/dev/null || true' EXIT
forward() { kubectl -n "$1" port-forward "svc/$2" "$3" >/dev/null & pids+=($!); }
forward wl-identity keycloak 8080:8080
forward wl-identity openfga 18081:8080
forward wl-workflow temporal 7233:7233
forward wl-data postgres 5432:5432
forward wl-data seaweedfs-s3 8333:8333
sleep 3
for p in "${pids[@]}"; do kill -0 "$p" 2>/dev/null || die "a port-forward exited; see the error above"; done

make web-build

export WL_OIDC_ISSUER=http://keycloak.wl-identity:8080/realms/waferloop
export WL_OPENFGA_URL=http://localhost:18081
WL_OPENFGA_STORE_ID=$(ids store_id)
WL_OPENFGA_MODEL_ID=$(ids model_id)
WL_AUDIT_HMAC_KEY=$(secret audit-credentials WL_AUDIT_HMAC_KEY)
WL_APP_PG_URL="postgresql://wl_app:$(secret pg-credentials APP_PASSWORD)@localhost:5432/waferloop"
AWS_ACCESS_KEY_ID=$(secret s3-credentials AWS_ACCESS_KEY_ID)
AWS_SECRET_ACCESS_KEY=$(secret s3-credentials AWS_SECRET_ACCESS_KEY)
export WL_OPENFGA_STORE_ID WL_OPENFGA_MODEL_ID WL_AUDIT_HMAC_KEY WL_APP_PG_URL AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
export AWS_DEFAULT_REGION=us-east-1
export WL_S3_ENDPOINT=http://localhost:8333
export WL_ARTIFACT_BUCKET='wl-{tenant}-artifacts'
export WL_TEMPORAL_ADDR=localhost:7233
mkdir -p build/p7/work
export WAFERLOOP_WORK_ROOT=$PWD/build/p7/work WL_AUDIT_PATH=$PWD/build/p7/audit.jsonl

add_tenants
make worker & pids+=($!)
make api & pids+=($!)
echo "Open http://localhost:8000 and sign in as dev-engineer / waferloop-dev (project: demo). Ctrl-C to stop."
wait -n
die "a process exited; see the output above"
