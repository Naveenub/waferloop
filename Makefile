.PHONY: install lint test eval image image-digest baseline
include images/tools.lock.env
install:
	pip install -e ".[dev]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
image:
	docker build -f images/tools-sky130.Dockerfile -t $(IMAGE_TAG) \
	  --build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg BASE_IMAGE_DIGEST=$(BASE_IMAGE_DIGEST) \
	  --build-arg NIX_VERSION=$(NIX_VERSION) --build-arg LIBRELANE_TAG=$(LIBRELANE_TAG) \
	  --build-arg LIBRELANE_SHA=$(LIBRELANE_SHA) --build-arg SKY130_PDK_HASH=$(SKY130_PDK_HASH) .
image-digest:
	docker pull $(BASE_IMAGE) >/dev/null && docker inspect --format '{{index .RepoDigests 0}}' $(BASE_IMAGE)
baseline:
	tools/baseline/run_baseline.sh
