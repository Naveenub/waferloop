include images/tools.lock.env

FLOW_BLOCKS := ibex uart_tx fifo_sync alu32

.PHONY: fab-eval fab-demo fab-demo-hsms eval-p2 flow-run flow-all ci install lint test eval image image-digest baseline cluster-up cluster-down infra-validate infra-apply infra-status infra-smoke db-migrate
install:
	pip install -e ".[all]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
image:
	docker build -t $(IMAGE_TAG) -f images/tools-sky130.Dockerfile \
		--build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg BASE_IMAGE_DIGEST=$(BASE_IMAGE_DIGEST) \
		--build-arg NIX_VERSION=$(NIX_VERSION) --build-arg LIBRELANE_TAG=$(LIBRELANE_TAG) \
		--build-arg LIBRELANE_SHA=$(LIBRELANE_SHA) --build-arg SKY130_PDK_HASH=$(SKY130_PDK_HASH) \
		--build-arg GF180_PDK_HASH=$(GF180_PDK_HASH) --build-arg IHP_PDK_HASH=$(IHP_PDK_HASH) \
		--build-arg NIXPKGS_FORMAL_REV=$(NIXPKGS_FORMAL_REV) .
image-digest:
	@docker pull -q $(BASE_IMAGE) >/dev/null
	@echo BASE_IMAGE_DIGEST=$$(docker inspect --format '{{index .RepoDigests 0}}' $(BASE_IMAGE) | sed 's/.*@//')
FAB_PATH := services/fab-analytics:services/fab-ingest
fab-eval:
	PYTHONPATH=$(FAB_PATH) python -m eval.fab_eval $(ARGS)
fab-demo:
	PYTHONPATH=.:$(FAB_PATH) python -m tools.fab_demo.run_demo
fab-demo-hsms:
	PYTHONPATH=.:$(FAB_PATH) python -m tools.fab_demo.run_demo --hsms
eval-p2:
	python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --llm
flow-run:
	python -m adapters.open.flow --rtl $(RTL) --top $(TOP) --clock-port $(or $(CLOCK),clk) --clock-period $(or $(PERIOD),10)
flow-all: image
	@rc=0; for b in $(FLOW_BLOCKS); do bash tools/flows/run_block.sh $$b || rc=1; done; exit $$rc
flow-%: image
	bash tools/flows/run_block.sh $*
baseline: image
	bash tools/baseline/run_baseline.sh
ci: lint test
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml --dry-run
	python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run
	python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --dry-run
	$(MAKE) fab-demo > /dev/null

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
