include images/tools.lock.env

FLOW_BLOCKS := ibex uart_tx fifo_sync alu32 picorv32 axis_switch axis_crosspoint
# Blocks the P2 signoff arm runs on (the signoff_cases in eval/suites/p2_verify_signoff.yaml); ibex needs slang, so it is not one.
P2_BLOCKS := uart_tx fifo_sync alu32 picorv32 axis_switch axis_crosspoint
FABPATH := PYTHONPATH=.:services/fab-ingest:services/fab-analytics

.PHONY: require-docker image-signoff-smoke image-verify airgap-check airgap-release-check airgap-pin airgap-save airgap-build airgap-verify airgap-install sram-signoff sop-calibrate bgem3-live hsms-live licence-check sandbox-record sandbox-signoff-check analog-gate analog-gate-sky130 analog-signoff sram-sky130 fab-demo fab-demo-hsms fab-eval fab-real fab-copilots-live flow-run flow-repro flow-all eval-p2 eval-p2-fixer ci ngspice-check install lint test eval image image-digest baseline eval-p1 eval-spec ibex-slang-check sandbox-smoke cluster-up cluster-down infra-validate tenant-render infra-apply infra-status infra-smoke db-migrate api worker web-install web-build web-test surfer-fetch api-p95 api-image api-wire
install:
	pip install -e ".[all]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
image: require-docker
	@test -n "$(BASE_IMAGE_DIGEST)" || { echo "BASE_IMAGE_DIGEST is empty in images/tools.lock.env (run make image-digest); the image would not be reproducible" >&2; exit 2; }
	@test -n "$(NETGEN_VERSION)" || { echo "NETGEN_VERSION is empty in images/tools.lock.env (the P4 LVS would run on an unpinned Netgen)" >&2; exit 2; }
	@test -n "$(NIXPKGS_FORMAL_REV)" || { echo "NIXPKGS_FORMAL_REV is empty in images/tools.lock.env (no sby, so formal would return tool_error)" >&2; exit 2; }
	docker build -t $(IMAGE_TAG) -f images/tools-sky130.Dockerfile \
		--build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg BASE_IMAGE_DIGEST=$(BASE_IMAGE_DIGEST) \
		--build-arg NIX_VERSION=$(NIX_VERSION) --build-arg LIBRELANE_TAG=$(LIBRELANE_TAG) \
		--build-arg LIBRELANE_SHA=$(LIBRELANE_SHA) --build-arg YOSYS_VERSION=$(YOSYS_VERSION) --build-arg MAGIC_VERSION=$(MAGIC_VERSION) \
		--build-arg NETGEN_VERSION=$(NETGEN_VERSION) \
		--build-arg SKY130_PDK_HASH=$(SKY130_PDK_HASH) \
		--build-arg GF180_PDK_HASH=$(GF180_PDK_HASH) --build-arg IHP_PDK_HASH=$(IHP_PDK_HASH) \
		--build-arg NGSPICE_APT_VERSION=$(NGSPICE_APT_VERSION) \
		--build-arg OPENRAM_SHA=$(OPENRAM_SHA) --build-arg SRAM_LIB_SHA=$(SRAM_LIB_SHA) \
		--build-arg SCHD_SHA=$(SCHD_SHA) \
		--build-arg NIXPKGS_FORMAL_REV=$(NIXPKGS_FORMAL_REV) .
require-docker:
	@command -v docker >/dev/null || { echo "docker not found. Debian/Kali: apt-get install docker.io docker-cli && systemctl enable --now docker" >&2; exit 2; }
	@docker info >/dev/null 2>&1 || { echo "cannot reach the Docker daemon: start it (systemctl start docker) and check this user may use it" >&2; exit 2; }
image-digest: require-docker
	@docker pull -q $(BASE_IMAGE) >/dev/null
	@echo BASE_IMAGE_DIGEST=$$(docker inspect --format '{{index .RepoDigests 0}}' $(BASE_IMAGE) | sed 's/.*@//')
sandbox-smoke:
	bash tools/sandbox/smoke.sh
# Runs the smoke on RUNTIME (runsc|kata|kata-runtime|runc; multi-tenant policy for the strong ones) and records the row.
sandbox-record:
	python tools/sandbox/record.py --runtime $(or $(RUNTIME),runsc) $(if $(WL_SMOKE_IMAGE),--image $(WL_SMOKE_IMAGE))
# Exit 1 until a gVisor/Kata PASS row and the human sign-off line are in docs/runtime-escape-review.md. Not part of `ci`.
sandbox-signoff-check:
	python tools/sandbox/record.py --check
analog-gate:
	PYTHONPATH=.:services/analog python -m analog_flow.cli --spec tools/analog/ldo_surrogate.yaml
# 45-corner gate on the pinned image, through the sandboxed DockerRunner. Writes analog_gate_sky130.json and exits 0 only if
# 45/45 passed AND the image is the pinned one (ngspice 42 at /usr/bin, Magic/Netgen pins, open_pdks 8afc834). A stand-in
# image can pass the corners but exits 1. 1 = ran, not met; 2 = preflight failed (image not built).
analog-gate-sky130: image
	PYTHONPATH=.:services/analog python -m analog_flow.gate_real --spec tools/analog/ldo_sky130.yaml --out analog_gate_sky130.json
# P4 exit chain on the pinned image: gate -> layout -> DRC -> LVS. Exit 1 = ran, criterion not met; 2 = preflight failed.
analog-signoff: image
	PYTHONPATH=.:services/analog python -m analog_flow.signoff --spec tools/analog/ldo_sky130.yaml --out analog_signoff.json
sram-sky130: image
	PYTHONPATH=.:services/analog python -m analog_flow.sram --name sram_16x16 --word-size 16 --num-words 16 $(ARGS)
# SRAM macro signoff on the pinned image: OpenRAM's own Magic DRC + Netgen LVS (not the stock sky130A deck, which gives ~190k
# known-exception violations), LVS negative control, version/revision pins. Writes sram_signoff.json. 1 = not met, 2 = no image.
sram-signoff: image
	PYTHONPATH=.:services/analog python -m analog_flow.sram --name sram_16x16 --word-size 16 --num-words 16 --signoff $(ARGS)
fab-demo:
	$(FABPATH) python -m tools.fab_demo.run_demo
fab-demo-hsms:
	$(FABPATH) python -m tools.fab_demo.run_demo --hsms
fab-eval:
	$(FABPATH) python -m eval.fab_eval $(ARGS)
# Partner pilot (P6), read-only on the partner export. ARGS e.g. analyze --data DIR --tenant-id UUID --agreement-ref DA-ID
# --baseline-vetted-by NAME [--tz Z --columns F --persist], then: confirm --file excursion.json --user NAME --rank N (--persist --tenant-id UUID)
fab-pilot:
	@test -n "$(ARGS)" || { echo "usage: make fab-pilot ARGS='analyze|confirm ...' (see tools/fab_pilot/run_pilot.py)" >&2; exit 2; }
	PYTHONPATH=.:data:services/fab-ingest:services/fab-analytics python -m tools.fab_pilot.run_pilot $(ARGS)
# Real SECOM + WM-811K runs (needs network + the Kaggle LSWMD.pkl). ARGS e.g. --download-secom --wm811k-pkl LSWMD.pkl --calibrate
# SOP refusal threshold on the tenant's own questions; writes the record QdrantResource(calibration_file=...) loads
sop-calibrate:
	@test -n "$(SOP_DIR)" -a -n "$(QUESTIONS)" -a -n "$(MODEL)" || { echo "usage: make sop-calibrate SOP_DIR=sops/ QUESTIONS=q.jsonl MODEL=<bge-m3 dir> [OUT=sop_calibration.json]" >&2; exit 2; }
	$(FABPATH) python -m eval.sop_calibrate --sop-dir $(SOP_DIR) --questions $(QUESTIONS) --model $(MODEL) --out $(or $(OUT),sop_calibration.json)
# bge-m3 for real: needs WL_BGEM3_MODEL (dir or BAAI/bge-m3) and the `vec` extra. Prints the BGEM3-LIVE line for the P3 checklist
bgem3-live:
	@test -n "$$WL_BGEM3_MODEL" || { echo "usage: WL_BGEM3_MODEL=<bge-m3 dir or BAAI/bge-m3> make bgem3-live" >&2; exit 2; }
	$(FABPATH) python -m pytest eval/test_bgem3.py -s -rs
# HSMS against a real tool or its vendor simulator; see the env vars in test_hsms_vendor_live.py
hsms-live:
	@test -n "$$WL_HSMS_LIVE_ENDPOINT" -a -n "$$WL_HSMS_LIVE_DICT" || { echo "usage: WL_HSMS_LIVE_ENDPOINT=host:port WL_HSMS_LIVE_DICT=tool.toml make hsms-live" >&2; exit 2; }
	$(FABPATH) python -m pytest services/fab-ingest/fab_ingest/test_hsms_vendor_live.py -s -rs
fab-real:
	$(FABPATH) python -m tools.fab_real.run_real $(ARGS)
# Copilots against a real model: needs WL_GATEWAY_URL (+ WL_GATEWAY_KEY). Prints the COPILOTS-LIVE line for the P3 checklist; ARGS=--require-llm fails if any text fell back.
fab-copilots-live:
	@test -n "$$WL_GATEWAY_URL" || { echo "usage: WL_GATEWAY_URL=http://host:4000 make fab-copilots-live" >&2; exit 2; }
	PYTHONPATH=.:services/fab-ingest:services/fab-analytics:services/design:mcp/eda:mcp/fab:agents python -m tools.fab_real.run_copilots $(ARGS)
flow-run:
	python -m adapters.open.flow --rtl $(RTL) --top $(TOP) --clock-port $(or $(CLOCK),clk) --clock-period $(or $(PERIOD),10)
# Bare `make flow-repro` uses the bundled tools/flows/repro/repro_counter.v. Runs the flow RUNS times (default 2) in the sandbox; exits non-zero unless manifest, netlist, GDS digest and metrics all match.
flow-repro: RTL ?= tools/flows/repro/repro_counter.v
flow-repro: TOP ?= repro_counter
# Needs the pinned tool image (the sandbox runs with --pull=never); `image` is a cached no-op once built.
flow-repro: image
flow-repro:
	python -m adapters.open.flow --rtl $(RTL) --top $(TOP) --clock-port $(or $(CLOCK),clk) --clock-period $(or $(PERIOD),10) --repeat $(or $(RUNS),2) --out flow_repro.json
flow-all: image
	@rc=0; for b in $(FLOW_BLOCKS); do bash tools/flows/run_block.sh $$b || rc=1; done; exit $$rc
flow-%: image
	bash tools/flows/run_block.sh $*
# Real Magic DRC + extraction, Netgen LVS and OpenROAD STA on tiny layouts with positive and negative controls
# (tools/signoff_smoke.py). The P2 gates below depend on it: a fixer closure rate means nothing if the tools' output
# was never read correctly. 1 = a check failed (see eval/reports/signoff_smoke.json), 2 = no docker or image.
image-signoff-smoke: image
	@mkdir -p eval/reports
	python -m tools.signoff_smoke eval/reports/signoff_smoke.json
# P2 gates against the real image. Fetches the signoff blocks first; pass ARGS=--llm for the gateway proposers.
eval-p2: image image-signoff-smoke
	@for b in $(P2_BLOCKS); do bash tools/flows/run_block.sh $$b || echo "flow $$b exited non-zero; eval.p2 preflight checks what it needs" >&2; done
	@rm -f eval/reports/p2_report.json
	@# exit 1 = ran to completion but missed a gate (still recorded); 2 = preflight failed, nothing recorded
	python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml $(ARGS) || [ $$? -eq 1 ]
	python -m eval.p2_record eval/reports/p2_report.json
# Fixer closure only (the >=50% DRC/LVS criterion): no sby, Verilator or LLM needed, so it can be measured
# as soon as the image builds. Rewrites the same results block; the other rows read "arm not run".
eval-p2-fixer: image image-signoff-smoke
	@for b in $(P2_BLOCKS); do bash tools/flows/run_block.sh $$b || echo "flow $$b exited non-zero; eval.p2 preflight checks what it needs" >&2; done
	@rm -f eval/reports/p2_report.json
	python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --only signoff || [ $$? -eq 1 ]
	python -m eval.p2_record eval/reports/p2_report.json
baseline: image
	bash tools/baseline/run_baseline.sh
eval-spec: image
	PYTHONPATH=.:services/design:mcp/eda python -m eval.spec_bench --suite eval/suites/p1_spec_to_rtl.yaml $(ARGS)
# 300 runs. Own report file (the harness default eval_report.json belongs to the smoke suite). Exit 1 = ran, gate missed
# (report still written); 2 = infrastructure failure, so make fails. The report's `llm` flag says whether
# WL_GATEWAY_URL was set for the run.
eval-100: image
	python -m eval.harness --suite eval/suites/rtl_to_gds_100.yaml --out eval_100.json $(ARGS) || [ $$? -eq 1 ]
# VerilogEval and RTLLM: needs WL_GATEWAY_URL, or ARGS=--golden to score the datasets' own reference RTL.
# Both suites always run: a gate miss (exit 1) on the first no longer skips the second. Exit is the worse of the two
# (2 = infrastructure failure beats 1 = gate missed).
eval-hdl: image
	@rc=0; for s in verilogeval rtllm; do \
		PYTHONPATH=.:services/design python -m eval.hdl_bench --suite eval/suites/$$s.yaml --out eval_report_$$s.json $(ARGS); \
		r=$$?; [ $$r -le $$rc ] || rc=$$r; \
	done; exit $$rc
eval-p1: image
	@rm -f eval_p1_nollm.json eval_p1_llm.json
	@# exit 1 = ran to completion but missed the gate (report written, still recorded); anything else is a real failure
	env -u WL_GATEWAY_URL python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --out eval_p1_nollm.json || [ $$? -eq 1 ]
	@# the LLM arm needs the gateway; without it only the no-LLM arm is recorded and the other reads "not run"
	@# keep the harness's own exit code: in `a || [ $$? -eq 1 ] || exit $$?` the `exit` sees the test's status (1), so a
	@# real failure (2) was reported as a gate miss
		@if [ -n "$$WL_GATEWAY_URL" ]; then \
		python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --out eval_p1_llm.json; rc=$$?; \
		[ $$rc -eq 0 ] || [ $$rc -eq 1 ] || exit $$rc; \
	else echo "WL_GATEWAY_URL not set: skipping the with-LLM arm; the P1 exit criterion stays unmeasured for it" >&2; fi
	python -m eval.p1_baseline --no-llm eval_p1_nollm.json $$(test -f eval_p1_llm.json && echo --llm eval_p1_llm.json)
# Re-checks the BUILT image (not just the build layer): /opt/pdk-liberty.txt equals the pdk.py liberty paths and each is a file.
image-verify:
	docker run --rm --user 10001:10001 --read-only --network=none --cap-drop=ALL --security-opt no-new-privileges --ipc=none --pull=never \
		--entrypoint /usr/bin/python3 -w /opt/wl-check $(IMAGE_TAG) check_pdk_liberty.py /opt/pdk-liberty.txt
# Elaborates ibex UNEDITED with the image's yosys-slang plugin; exit 0 = the p1 suite's `source_edits` entry can be dropped.
ibex-slang-check: image
	python -m tools.flows.ibex_slang_check
licence-check:
	python -m tools.licence_gate $(if $(REQUIRE_SIGNOFF),--require-signoff)
# First, so a missing ngspice stops `ci` before the long test run, not after it.
ngspice-check:
	@command -v ngspice >/dev/null || { echo "ngspice not found on PATH; install it (apt-get install ngspice)" >&2; exit 2; }
ci: ngspice-check lint test licence-check airgap-check
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml --dry-run
	$(FABPATH) python -m eval.fab_eval
	PYTHONPATH=.:services/analog python -m analog_flow.cli --spec tools/analog/ldo_surrogate.yaml

KUSTOMIZE ?= kubectl kustomize
# Applies throwaway dev secrets and deletes Jobs: refuse to run against any cluster but the k3d dev one.
DEV_CONTEXT := k3d-waferloop-dev
.PHONY: require-dev-context infra-verify-token audit-build audit-image pentest-retest pentest-check pentest-ga
require-dev-context:
	@test "$$(kubectl config current-context 2>/dev/null)" = "$(DEV_CONTEXT)" || { echo "kubectl context is not $(DEV_CONTEXT); run make cluster-up (refusing to touch another cluster)" >&2; exit 2; }
# Re-runnable: starts the cluster if it already exists instead of failing on create.
# `cluster create` switches kubectl to the new cluster; `cluster start` does not, so a restarted cluster would trip
# require-dev-context. Merge the kubeconfig and switch context in both cases.
# Named here so a missing tool is reported before anything runs, not as "/bin/sh: k3d: not found".
.PHONY: require-cluster-tools
require-cluster-tools: require-docker
	@for c in k3d kubectl; do command -v $$c >/dev/null || { echo "$$c not found on PATH; run tools/cluster/install_tools.sh" >&2; exit 2; }; done
cluster-up: require-cluster-tools
	@if k3d cluster list waferloop-dev >/dev/null 2>&1; then k3d cluster start waferloop-dev --wait; \
	else k3d cluster create --config infra/k3s/k3d-config.yaml --wait; fi
	k3d kubeconfig merge waferloop-dev --kubeconfig-merge-default --kubeconfig-switch-context >/dev/null
cluster-down:
	k3d cluster delete waferloop-dev
tenant-render:
	@test -n "$(TENANT)" || { echo "usage: make tenant-render TENANT=<slug>" >&2; exit 2; }
	python -m tools.tenancy.provision $(TENANT) --out build/tenants/$(TENANT)
# Dev cluster only. apply: namespace, policies, S3 identity, buckets + SSE, OpenBao transit key.
# prove: tenant A attacks tenant B on the network, SeaweedFS and Qdrant (both must be applied first).
.PHONY: tenant-apply tenant-prove
tenant-apply: require-dev-context
	@test -n "$(TENANT)" || { echo "usage: make tenant-apply TENANT=<slug>" >&2; exit 2; }
	python -m tools.tenancy.live apply $(TENANT)
tenant-prove: require-dev-context
	@test -n "$(A)" -a -n "$(B)" || { echo "usage: make tenant-prove A=<slug> B=<slug>" >&2; exit 2; }
	python -m tools.tenancy.live prove $(A) $(B)
# KUBE_SCHEMAS=<checkout of yannh/kubernetes-json-schema> validates offline; unset downloads each schema.
KUBE_SCHEMAS ?=
SCHEMA_FLAGS = $(if $(KUBE_SCHEMAS),-schema-location '$(KUBE_SCHEMAS)/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json')	
infra-validate:
	$(KUSTOMIZE) infra/k3s | kubeconform -strict -summary -kubernetes-version 1.30.0 $(SCHEMA_FLAGS)
	$(KUSTOMIZE) models/serving | kubeconform -strict -summary -kubernetes-version 1.30.0 $(SCHEMA_FLAGS)
# Production DR overlay (CloudNativePG + off-site S3 copy). kubeconform has no CNPG schemas, so those CRs are skipped.
dr-validate:
	$(KUSTOMIZE) infra/dr | kubeconform -strict -ignore-missing-schemas -summary -kubernetes-version 1.30.0 $(SCHEMA_FLAGS)
# Applies the DR overlay to the cluster named in DR_CONTEXT (no default) and waits for a first completed backup.
# Needs wl-data with SeaweedFS and `s3-credentials`, plus the `pg-ha-owner` and `s3-dr-credentials` secrets.
CNPG_VERSION := 1.24.1
CNPG_SHA256 := d50e9d79396212670f6e9bef49998f28ec14a58e3cb9d2729e49c1b83da15677
.PHONY: dr-apply
dr-apply: dr-validate
	@test -n "$(DR_CONTEXT)" -a "$$(kubectl config current-context)" = "$(DR_CONTEXT)" || { echo "usage: make dr-apply DR_CONTEXT=<current kubectl context>" >&2; exit 2; }
	@for s in s3-credentials pg-ha-owner s3-dr-credentials; do kubectl -n wl-data get secret $$s -o name || exit 2; done
	@mkdir -p build/dr
	curl -fsSL -o build/dr/cnpg.yaml https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.24/releases/cnpg-$(CNPG_VERSION).yaml
	echo "$(CNPG_SHA256)  build/dr/cnpg.yaml" | sha256sum -c -
	kubectl apply --server-side -f build/dr/cnpg.yaml
	kubectl -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=300s
	kubectl apply -k infra/dr
	kubectl -n wl-data wait --for=condition=Ready cluster.postgresql.cnpg.io/pg --timeout=900s
	@for i in $$(seq 60); do kubectl -n wl-data get backups.postgresql.cnpg.io -o jsonpath='{.items[*].status.phase}' | grep -qw completed && exit 0; sleep 10; done; echo "no completed backup after 10 min" >&2; exit 1
# Logical restore drill against the decided RTO (infra/dr/targets.json). Report is never overwritten.
dr-drill:
	@test -n "$(SRC_DSN)" -a -n "$(ADMIN_DSN)" || { echo "usage: make dr-drill SRC_DSN=... ADMIN_DSN=postgresql://user@host/postgres" >&2; exit 2; }
	@mkdir -p dr
	python -m tools.dr.restore_drill --source-dsn "$(SRC_DSN)" --admin-dsn "$(ADMIN_DSN)" \
	  --rto-min $$(python -c "import json; print(json.load(open('infra/dr/targets.json'))['rto_min'])") \
	  --report dr/$$(date -u +%FT%H%M%SZ).json
# Checked before anything touches the cluster, so a half-installed venv cannot stop the deploy part-way.
.PHONY: require-cluster-deps
require-cluster-deps:
	@python -c 'import alembic, cryptography, jwt, psycopg, sqlalchemy, yaml' || { echo 'missing Python packages; run: pip install -e ".[cluster]"' >&2; exit 2; }
infra-apply: require-dev-context require-cluster-deps
	@# the base manifest resets s3-credentials to the admin identity: keep the tenant identities across the apply
	python -m tools.tenancy.live s3-save build/s3-identities.json
	@# a Job's pod template cannot be changed in place; the bootstrap is idempotent, so recreate it
	kubectl -n wl-identity delete job/openfga-bootstrap --ignore-not-found
	kubectl apply -k infra/k3s
	python -m tools.tenancy.live s3-restore build/s3-identities.json
	kubectl -n wl-data rollout status statefulset/postgres statefulset/seaweedfs statefulset/qdrant --timeout=300s
	kubectl -n wl-workflow rollout status deploy/temporal deploy/temporal-ui deploy/litellm --timeout=300s
	kubectl -n wl-obs rollout status deploy/langfuse deploy/prometheus deploy/alertmanager deploy/grafana deploy/kube-state-metrics --timeout=300s
	kubectl -n wl-data wait --for=condition=complete job/s3-make-buckets --timeout=300s
	kubectl -n wl-identity rollout status deploy/keycloak deploy/openfga deploy/opa deploy/apicurio --timeout=600s
	kubectl -n wl-identity wait --for=condition=complete job/openfga-bootstrap --timeout=300s
infra-status: require-dev-context
	kubectl get pods -A -l 'app in (postgres,seaweedfs,qdrant,temporal,temporal-ui,litellm,langfuse,prometheus,alertmanager,kube-state-metrics,grafana,keycloak,openfga,opa,apicurio)'
infra-smoke: require-dev-context
	bash infra/k3s/smoke.sh
# Real token for the dev user, verified by data.authz.verify_token against the live JWKS (needs the `auth` extra).
infra-verify-token: require-dev-context
	@kubectl -n wl-identity port-forward svc/keycloak 18080:8080 >/dev/null 2>&1 & pf=$$!; trap 'kill $$pf' EXIT; sleep 3; \
	KC_URL=http://localhost:18080 python infra/auth/verify_live.py
# P5 exit evidence, in this order on the dev cluster: identity, audit and SLO components deployed, then tenant isolation.
#   make p5-deploy     cluster, audit image, infra-apply, db-migrate, infra-smoke (identity + SLO probes + one record through the audit
#                      chain), real Keycloak token through authz.verify_token. Log: build/p5/deploy-<date>.log
#   make p5-prove      tenant-apply A and B, then tenant-prove A B (defaults acme, globex). Log: build/p5/isolation-<date>.log
# Each log starts with the kubectl context, node and image list and ends with PASSED or FAILED; paste them into
# docs/phase-5-checklist.md. A failing step stops the target (pipefail), so a log without PASSED is not evidence.
.PHONY: p5-deploy p5-prove p5-evidence-header
.NOTPARALLEL: p5-deploy p5-prove
p5-evidence-header: require-dev-context
	@mkdir -p build/p5
	@{ echo "# $$(date -u +%FT%TZ) context=$$(kubectl config current-context)"; kubectl get nodes -o wide; \
	   kubectl get pods -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {range .spec.containers[*]}{.image} {end}{"\n"}{end}' | sort; } > build/p5/header.txt
p5-deploy: cluster-up audit-image api-image p5-evidence-header
	@bash -o pipefail -c '{ cat build/p5/header.txt; $(MAKE) infra-apply db-migrate infra-smoke infra-verify-token && echo PASSED || { echo FAILED; exit 1; }; } 2>&1 | tee build/p5/deploy-$$(date -u +%F).log; exit $${PIPESTATUS[0]}'
p5-prove: p5-evidence-header
	@bash -o pipefail -c '{ cat build/p5/header.txt; for t in $(or $(A),acme) $(or $(B),globex); do python -m tools.tenancy.live apply $$t || exit 1; done; python -m tools.tenancy.live prove $(or $(A),acme) $(or $(B),globex); } 2>&1 | tee build/p5/isolation-$$(date -u +%F).log; exit $${PIPESTATUS[0]}'
db-migrate: require-dev-context
	bash infra/k3s/migrate.sh
	$(MAKE) api-wire
# The audit-ship CronJobs (infra/k3s/audit.yaml) run this image; k3d does not pull it from anywhere.
audit-build:
	docker build -f images/audit-ship.Dockerfile -t waferloop/audit-ship:0.0.1 .
audit-image: audit-build
	tools/cluster/import_image.sh waferloop/audit-ship:0.0.1
api-image:
	docker build -t waferloop/api:0.0.1 -f images/api.Dockerfile .
	tools/cluster/import_image.sh waferloop/api:0.0.1
# openfga-ids is published in wl-identity; the API (wl-data) needs a copy. Restarting picks it up and the migrated schema.
api-wire: require-dev-context
	@store=$$(kubectl -n wl-identity get configmap openfga-ids -o jsonpath='{.data.store_id}') && \
	model=$$(kubectl -n wl-identity get configmap openfga-ids -o jsonpath='{.data.model_id}') && \
	test -n "$$store" && test -n "$$model" && \
	kubectl -n wl-data create configmap openfga-ids --from-literal=store_id="$$store" --from-literal=model_id="$$model" \
	  --dry-run=client -o yaml | kubectl apply -f -
	kubectl -n wl-data rollout restart deploy/wl-api
	kubectl -n wl-data rollout status deploy/wl-api --timeout=300s
# apps/api imports data/authz.py, data/audit_events.py and (fab routes) services/fab-analytics by bare module name (as
# pytest's pythonpath does). Set WL_OIDC_ISSUER (and the WL_OPENFGA_* ids, WL_AUDIT_PATH) first: without WL_OIDC_ISSUER every
# tenant endpoint answers 503. The fab routes also need WL_APP_PG_URL (excursions, charts) and WL_SOP_EMBEDDER (SOP copilot).
api:
	PYTHONPATH=.:data:services/fab-analytics:services/design uvicorn apps.api.main:app --port 8000
# Design worker behind the /designs endpoints. Same WL_TEMPORAL_ADDR and WAFERLOOP_WORK_ROOT as `make api`.
worker:
	PYTHONPATH=.:services/design:mcp/eda python -m design_wf.workflow worker

# Web UI (Next.js static export in apps/web/out, served by `make api`). Needs Node 22+.
web-install:
	cd apps/web && npm ci
web-build: web-install
	cd apps/web && npm run typecheck && npm run build
web-test:
	cd apps/web && npm test
# API p95 vs the api_latency SLO in infra/slo/slos.yaml (client wall-clock + the /metrics histogram delta). Exit 0 met, 1 not met, 2 API down.
# Usage: make api-p95 [API_URL=http://localhost:8000]; WL_API_TOKEN / WL_METRICS_TOKEN if the API needs them. Point it at k3d for the real number.
api-p95:
	python -m tools.obs.measure_api_p95 --base-url $(or $(API_URL),http://localhost:8000) $(ARGS)
# Surfer waveform viewer: unpack a pinned web build, then start the API with WL_SURFER_DIR=$(pwd)/build/surfer.
# Usage: make surfer-fetch SURFER_URL=<release zip> SURFER_SHA256=<its sha256>
surfer-fetch:
	@test -n "$(SURFER_URL)" -a -n "$(SURFER_SHA256)" || { echo "usage: make surfer-fetch SURFER_URL=<web build zip> SURFER_SHA256=<digest>" >&2; exit 2; }
	bash tools/viewers/fetch_surfer.sh "$(SURFER_URL)" "$(SURFER_SHA256)"

# Air-gap bundle (docs/airgap-install.md). Build side needs Docker and network; the install side needs neither.
AIRGAP_SRC ?= build/airgap-src
AIRGAP_OUT ?= build/airgap-bundle
airgap-check:
	python -m tools.airgap.bundle check
# Fails while any image or model is unpinned or any model licence review is not recorded: the release gate.
airgap-release-check:
	python -m tools.airgap.bundle check --release
# Pins every `digest: null` image in the manifest. Builds our own two first: they are pinned by image ID.
airgap-pin: image audit-build
	python -m tools.airgap.bundle pin
airgap-save: airgap-release-check
	python -m tools.airgap.bundle save --src $(AIRGAP_SRC)
airgap-build: airgap-release-check
	python -m tools.airgap.bundle build --src $(AIRGAP_SRC) --out $(AIRGAP_OUT)
airgap-verify:
	@test -n "$(ROOT)" || { echo "usage: make airgap-verify ROOT=<sha256 of bundle.json, from the release note>" >&2; exit 2; }
	python -m tools.airgap.bundle verify $(AIRGAP_OUT) --root $(ROOT)
airgap-install:
	@test -n "$(ROOT)" -a -n "$(SECRETS)" || { echo "usage: make airgap-install ROOT=<sha256> SECRETS=<prod secrets.yaml>" >&2; exit 2; }
	python -m tools.airgap.install --bundle $(AIRGAP_OUT) --root $(ROOT) --secrets $(SECRETS) $(if $(filter 0,$(SERVE)),--no-serve)

# Pen test: re-run every regression test of docs/pentest-register.json, then check the register itself.
# `pentest-ga` is the exit gate and fails until an external engagement is recorded there.
pentest-retest:
	pytest -q -k pentest adapters data mcp tools apps
	python -m tools.pentest.check_register

pentest-check:
	python -m tools.pentest.check_register

# Pre-engagement readiness of the rendered staging manifests: make pentest-ready RENDERED=staging.yaml (docs/pentest-engagement.md).
.PHONY: pentest-ready
pentest-ready:
	@test -n "$(RENDERED)" || { echo "usage: make pentest-ready RENDERED=<rendered staging yaml>" >&2; exit 2; }
	python -m tools.pentest.readiness $(RENDERED)

pentest-ga:
	python -m tools.pentest.check_register --ga

# Supply chain (.github/workflows/supply-chain.yml is the gate; these run the offline parts locally).
# supply-check: every image in the manifests has a version tag. sbom: Syft SPDX for IMAGE (needs syft). scan: Trivy, fails on HIGH/CRITICAL.
.PHONY: supply-check sbom image-scan openbao-policy
supply-check:
	python -m tools.supplychain.images infra/k3s infra/openbao infra/dr >/dev/null
	pytest -q tools/supplychain infra/openbao
sbom:
	@test -n "$(IMAGE)" || { echo "usage: make sbom IMAGE=<ref> [OUT=sbom.spdx.json]" >&2; exit 2; }
	syft "$(IMAGE)" -o spdx-json=$(or $(OUT),sbom.spdx.json)
image-scan:
	@test -n "$(IMAGE)" || { echo "usage: make image-scan IMAGE=<ref>" >&2; exit 2; }
	trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$(IMAGE)"
# Production OpenBao, after `operator init` (docs/ga/secrets.md). Needs BAO_ADDR (https), BAO_CACERT, BAO_TOKEN in the environment.
.PHONY: openbao-bootstrap openbao-tenant
openbao-bootstrap:
	python -m tools.openbao.bootstrap platform --revoke-token
openbao-tenant:
	@test -n "$(TENANT)" || { echo "usage: make openbao-tenant TENANT=<slug>" >&2; exit 2; }
	python -m tools.openbao.bootstrap tenant $(TENANT)
# Renders the per-tenant OpenBao policy to stdout: make openbao-policy TENANT=<slug>
openbao-policy:
	@test -n "$(TENANT)" || { echo "usage: make openbao-policy TENANT=<slug>" >&2; exit 2; }
	python -m tools.openbao.policy $(TENANT)
