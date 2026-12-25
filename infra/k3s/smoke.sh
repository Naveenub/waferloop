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
# The audit alerts read the audit CronJobs through kube-state-metrics: it must be up, scraped and listing them.
probe kube-state-metrics wl-obs http://kube-state-metrics.wl-obs:8080/healthz
probe_sh audit-rules-loaded wl-obs "$CURL http://prometheus.wl-obs:9090/api/v1/rules | grep -q AuditAnchorStale"
probe_sh audit-cronjobs-seen wl-obs "$CURL 'http://prometheus.wl-obs:9090/api/v1/query?query=kube_cronjob_created%7Bnamespace%3D%22wl-data%22%2Ccronjob%3D~%22audit-.%2B%22%7D' | grep -q audit-verify"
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
# --- audit (P5): one record goes through the whole chain on this cluster. A writer (UID 10001, log mounted rw) appends,
# then ship (Postgres + Object Lock bucket; its preflight is the first check that SeaweedFS honours Object Lock),
# anchor and verify run from the CronJobs' own templates. Needs `make audit-image` (waferloop/audit-ship:0.0.1 in k3d)
# and `make db-migrate` (audit_event table and the wl_audit login).
AUD=wl-data
cron_run() { # cronjob -> job log on stdout; exit 0 only if the job completed
  local j="smoke-$1-$RANDOM" rc=0
  kubectl -n $AUD create job "$j" --from=cronjob/"$1" >/dev/null 2>&1 || return 1
  kubectl -n $AUD wait --for=condition=complete "job/$j" --timeout=240s >/dev/null 2>&1 || rc=1
  kubectl -n $AUD logs "job/$j" --tail=40 2>&1
  kubectl -n $AUD delete job "$j" --ignore-not-found --wait=false >/dev/null 2>&1
  return $rc
}
audit_fail() { echo "FAIL  $1"; echo "$2" | tail -5 | sed 's/^/        /'; fail=1; }
kubectl -n $AUD delete job smoke-audit-write --ignore-not-found --now >/dev/null 2>&1
if kubectl -n $AUD apply -f - >/dev/null 2>&1 <<'EOF'
apiVersion: batch/v1
kind: Job
metadata: {name: smoke-audit-write, namespace: wl-data}
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 600
  template:
    spec:
      enableServiceLinks: false
      restartPolicy: Never
      securityContext: {runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: write
          image: waferloop/audit-ship:0.0.1
          imagePullPolicy: IfNotPresent
          command: [python, -c]
          args: ["import os; from audit_log import AuditLog; r = AuditLog(os.environ['WL_AUDIT_PATH'], os.environ['WL_AUDIT_HMAC_KEY'].encode()).append('system:infra-smoke', 'smoke.audit', 'infra-smoke', 'ok'); print('wrote seq', r['seq'])"]
          envFrom: [{secretRef: {name: audit-credentials}}]
          env: [{name: WL_AUDIT_PATH, value: /var/lib/waferloop/audit/audit.jsonl}]
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          volumeMounts: [{name: audit-log, mountPath: /var/lib/waferloop/audit}]
      volumes: [{name: audit-log, persistentVolumeClaim: {claimName: audit-log}}]
EOF
then
  if kubectl -n $AUD wait --for=condition=complete job/smoke-audit-write --timeout=180s >/dev/null 2>&1; then
    echo "ok    audit writer appended a record to the log claim"
    out=$(cron_run audit-ship) && echo "$out" | grep -q '"shipped"' \
      && echo "ok    audit-ship copied it to Postgres and the Object Lock bucket" \
      || audit_fail "audit-ship (Object Lock preflight, Postgres sink, shipping)" "$out"
    out=$(cron_run audit-anchor) && echo "$out" | grep -Eq '"seq": [1-9]' \
      && echo "ok    audit-anchor wrote an anchor for the shipped head" \
      || audit_fail "audit-anchor" "$out"
    out=$(cron_run audit-verify) && echo "$out" | grep -Eq '"records": [1-9]' && ! echo "$out" | grep -q '"ok": false' \
      && echo "ok    audit-verify: both copies and the writer's file agree with every anchor" \
      || audit_fail "audit-verify" "$out"
  else
    audit_fail "audit writer job (is waferloop/audit-ship:0.0.1 imported? make audit-image)" "$(kubectl -n $AUD logs job/smoke-audit-write --tail=10 2>&1)"
  fi
else
  echo "FAIL  audit writer job could not be created"; fail=1
fi
exit $fail
