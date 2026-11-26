.PHONY: install lint test eval image baseline
install:
	pip install -e ".[dev]"
lint:
	ruff check . && ruff format --check .
test:
	pytest -q
eval:
	python -m eval.harness --suite eval/suites/rtl_to_gds_smoke.yaml
image:
	docker build -t waferloop/tools-sky130:dev -f images/tools-sky130.Dockerfile .
baseline:
	@echo "Run PicoRV32 to GDS by hand in the tool image, then record results in docs/baseline.md"
