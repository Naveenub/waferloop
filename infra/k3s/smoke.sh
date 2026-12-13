#!/usr/bin/env bash
# Checks each dev service from inside the cluster. Needs kubectl pointed at the dev cluster.
set -uo pipefail
fail=0
run_pod() { # name namespace command...   (pass/fail = pod phase)
  local name="$1" ns="$2" pod="smoke-$1-$RANDOM" phase=""
  shift 2
  kubectl -n "$ns" run "$pod" --restart=Never --image=curlimages/curl:8.10.1 -- "$@" >/dev/null 2>&1
  for _ in $(seq 1 60); do
    phase=$(kubectl -n "$ns" get pod "$pod" -o jsonpath='{.status.phase}' 2>/dev/null)
    case "$phase" in Succeeded|Failed) break ;; esac
    sleep 2
  done
  kubectl -n "$ns" delete pod "$pod" --now --wait=false >/dev/null 2>&1
  if [ "$phase" = Succeeded ]; then echo "ok    $name"; else echo "FAIL  $name phase=${phase:-unknown}"; fail=1; fi
}
CURL="curl -fsS -m 10 --retry 5 --retry-delay 2 --retry-connrefused"
probe() { run_pod "$1" "$2" $CURL -o /dev/null "$3"; } # name namespace url
probe_sh() { run_pod "$1" "$2" sh -c "$3"; }          # name namespace shell-command
probe qdrant     wl-data     http://qdrant.wl-data:6333/readyz
probe temporal-ui wl-workflow http://temporal-ui.wl-workflow:8080/
probe langfuse   wl-obs      http://langfuse.wl-obs:3000/api/public/health
probe prometheus wl-obs      http://prometheus.wl-obs:9090/-/ready
probe alertmanager wl-obs    http://alertmanager.wl-obs:9093/-/ready
# The SLO rules are loaded (not just mounted) and Prometheus found Alertmanager.
probe_sh slo-rules-loaded wl-obs "$CURL http://prometheus.wl-obs:9090/api/v1/rules | grep -q ApiLatencySloBreach"
probe_sh alertmanager-wired wl-obs "$CURL http://prometheus.wl-obs:9090/api/v1/alertmanagers | grep -q alertmanager:9093"
probe grafana    wl-obs      http://grafana.wl-obs:3000/api/health
probe litellm    wl-workflow http://litellm.wl-workflow:4000/health/liveliness
probe keycloak-realm wl-identity http://keycloak.wl-identity:8080/realms/waferloop/.well-known/openid-configuration
probe keycloak-jwks  wl-identity http://keycloak.wl-identity:8080/realms/waferloop/protocol/openid-connect/certs
probe openfga        wl-identity http://openfga.wl-identity:8080/healthz
probe apicurio       wl-identity http://apicurio.wl-identity:8080/apis/ccompat/v7/subjects
# The token issuer must be the one the API will be configured with.
probe_sh keycloak-issuer wl-identity "$CURL http://keycloak.wl-identity:8080/realms/waferloop/.well-known/openid-configuration | grep -q '\"issuer\":\"http://keycloak.wl-identity:8080/realms/waferloop\"'"
# OPA must answer the same question mcp_fab.opa asks: allowed tool -> true, tool in no list -> false.
opa_q() { echo "$CURL -X POST -H 'Content-Type: application/json' -d '{\"input\":{\"agent\":\"fab_analyst\",\"pinned\":\"fab_analyst\",\"tool\":\"$1\",\"arg_names\":[]}}' http://opa.wl-identity:8181/v1/data/waferloop/fab/allow | grep -q '\"result\":$2'"; }
probe_sh opa-allow wl-identity "$(opa_q rank_root_causes true)"
probe_sh opa-deny  wl-identity "$(opa_q classify_wafer_map false)"
eda_q() { echo "$CURL -X POST -H 'Content-Type: application/json' -d '{\"input\":{\"agent\":\"rtl\",\"pinned\":\"rtl\",\"tool\":\"$1\",\"arg_names\":[]}}' http://opa.wl-identity:8181/v1/data/waferloop/eda/allow | grep -q '\"result\":$2'"; }
probe_sh opa-eda-allow wl-identity "$(eda_q lint true)"
probe_sh opa-eda-deny  wl-identity "$(eda_q place_route false)"
# The dev user (infra/auth/dev_realm.py) must get a token that authz.verify_token would accept:
# issuer, audience, tenant_id and realm role present. This fails if tenant_id is not in the user profile.
read -r -d '' TOKEN_CHECK <<'EOS'
set -e
B=http://keycloak.wl-identity:8080/realms/waferloop
tok=$(curl -fsS -m 10 --retry 5 --retry-delay 2 --retry-connrefused \
  -d grant_type=password -d client_id=waferloop-api -d client_secret=waferloop-dev-secret \
  -d username=dev-engineer -d password=waferloop-dev $B/protocol/openid-connect/token \
  | sed 's/.*"access_token":"\([^"]*\)".*/\1/')
p=$(echo "$tok" | cut -d. -f2 | tr '_-' '/+')
while [ $(( ${#p} % 4 )) -ne 0 ]; do p="$p="; done
c=$(echo "$p" | base64 -d)
echo "$c" | grep -q '"tenant_id":"acme"'
echo "$c" | grep -Eq '"aud":(\[[^]]*)?"waferloop-api"'
echo "$c" | grep -q '"iss":"http://keycloak.wl-identity:8080/realms/waferloop"'
echo "$c" | grep -q '"sub":"dev-engineer"'
echo "$c" | grep -Eq '"realm_access":\{"roles":\[[^]]*"engineer"'
EOS
probe_sh keycloak-token wl-identity "$TOKEN_CHECK"
# Register, read back and delete a schema the way fab_ingest.avro_registry does (PUT config, POST version).
read -r -d '' REGISTRY_CHECK <<'EOS'
set -e
B=http://apicurio.wl-identity:8080/apis/ccompat/v7
H='Content-Type: application/vnd.schemaregistry.v1+json'
curl -fsS -m 10 -X PUT -H "$H" -d '{"compatibility":"BACKWARD"}' $B/config/smoke-value >/dev/null
curl -fsS -m 10 -X POST -H "$H" -d '{"schema":"{\"type\":\"string\"}"}' $B/subjects/smoke-value/versions | grep -q '"id"'
curl -fsS -m 10 $B/subjects/smoke-value/versions/latest | grep -q '"schema"'
curl -fsS -m 10 -X DELETE $B/subjects/smoke-value >/dev/null
EOS
probe_sh apicurio-schema wl-identity "$REGISTRY_CHECK"
if [ "$(kubectl -n wl-identity get job openfga-bootstrap -o jsonpath='{.status.succeeded}')" = "1" ] \
    && [ -n "$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.store_id}')" ] \
    && [ -n "$(kubectl -n wl-identity get cm openfga-ids -o jsonpath='{.data.model_id}')" ]; then
  echo "ok    openfga model loaded, tuples written, fixture checks passed (ids in cm/openfga-ids)"
else echo "FAIL  openfga-bootstrap job / openfga-ids"; fail=1; fi
if kubectl -n wl-data exec postgres-0 -- psql -U waferloop -d waferloop -tc \
    "select count(*) from pg_database where datname in ('temporal','temporal_visibility','langfuse')" | grep -q 3; then
  echo "ok    postgres (+ temporal/langfuse databases)"; else echo "FAIL  postgres databases"; fail=1; fi
if [ "$(kubectl -n wl-data get job s3-make-buckets -o jsonpath='{.status.succeeded}')" = "1" ]; then
  echo "ok    s3 buckets created"; else echo "FAIL  s3 bucket job not complete"; fail=1; fi
exit $fail
