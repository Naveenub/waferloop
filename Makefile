.PHONY: flow-run flow-ibex ci install lint test eval image baseline cluster-up cluster-down infra-validate infra-apply infra-status infra-smoke db-migrate
install:
	pip install -e ".[all]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
image:
	docker build -t waferloop/tools-sky130:dev -f images/tools-sky130.Dockerfile .
flow-run:
	python -m adapters.open.flow --rtl $(RTL) --top $(TOP) --clock-port $(or $(CLOCK),clk) --clock-period $(or $(PERIOD),10)
flow-ibex: image
	bash tools/flows/run_block.sh ibex
baseline: image
	bash tools/baseline/run_baseline.sh
ci: lint test
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml --dry-run

KUSTOMIZE ?= kubectl kustomize
cluster-up:
	k3d cluster create --config infra/k3s/k3d-config.yaml
cluster-down:
	k3d cluster delete waferloop-dev
infra-validate:
	$(KUSTOMIZE) infra/k3s | kubeconform -strict -summary -kubernetes-version 1.30.0
infra-apply:
	kubectl apply -k infra/k3s
	kubectl -n wl-data rollout status statefulset/postgres statefulset/seaweedfs statefulset/qdrant --timeout=300s
	kubectl -n wl-workflow rollout status deploy/temporal deploy/temporal-ui deploy/litellm --timeout=300s
	kubectl -n wl-obs rollout status deploy/langfuse deploy/prometheus deploy/grafana --timeout=300s
infra-status:
	kubectl get pods -A -l 'app in (postgres,seaweedfs,qdrant,temporal,temporal-ui,litellm,langfuse,prometheus,grafana)'
infra-smoke:
	bash infra/k3s/smoke.sh
db-migrate:
	bash infra/k3s/migrate.sh
