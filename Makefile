include images/tools.lock.env

FLOW_BLOCKS := ibex uart_tx fifo_sync alu32

.PHONY: eval-p1 eval-p1-dry flow-run flow-all ci install lint test eval image image-digest baseline cluster-up cluster-down infra-validate infra-apply infra-status infra-smoke db-migrate
install:
	pip install -e ".[all]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
# P1 exit criterion: 20 blocks x 3 PDKs through the design graph on the tool image (hours).
# Subset: make eval-p1 EVAL_ARGS="--block uart_rx --pdk sky130". Set WL_GATEWAY_URL for the LLM.
eval-p1: image
	python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --out eval_report_p1.json $(EVAL_ARGS)
eval-p1-dry:
	python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run
image:
	docker build -t $(IMAGE_TAG) -f images/tools-sky130.Dockerfile \
		--build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg BASE_IMAGE_DIGEST=$(BASE_IMAGE_DIGEST) \
		--build-arg NIX_VERSION=$(NIX_VERSION) --build-arg LIBRELANE_TAG=$(LIBRELANE_TAG) \
		--build-arg LIBRELANE_SHA=$(LIBRELANE_SHA) --build-arg SKY130_PDK_HASH=$(SKY130_PDK_HASH) \
		--build-arg GF180_PDK_HASH=$(GF180_PDK_HASH) --build-arg IHP_PDK_HASH=$(IHP_PDK_HASH) .
image-digest:
	@docker pull -q $(BASE_IMAGE) >/dev/null
	@echo BASE_IMAGE_DIGEST=$$(docker inspect --format '{{index .RepoDigests 0}}' $(BASE_IMAGE) | sed 's/.*@//')
flow-run:
	python -m adapters.open.flow --rtl $(RTL) --top $(TOP) --clock-port $(or $(CLOCK),clk) --clock-period $(or $(PERIOD),10) --pdk $(or $(PDK),sky130)
flow-all: image
	@rc=0; for b in $(FLOW_BLOCKS); do bash tools/flows/run_block.sh $$b || rc=1; done; exit $$rc
flow-%: image
	bash tools/flows/run_block.sh $*
baseline: image
	bash tools/baseline/run_baseline.sh
ci: lint test eval-p1-dry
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
