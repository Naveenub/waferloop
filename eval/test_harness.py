from pathlib import Path

from eval.harness import BlockResult, Report, load_suite, run

SUITE = Path(__file__).parent / "suites" / "rtl_to_gds_smoke.yaml"


def test_load_suite():
    cfg = load_suite(SUITE)
    assert cfg["suite"] == "rtl_to_gds_smoke" and len(cfg["blocks"]) == 5


def test_clean_rate():
    r = Report("x", [BlockResult("a", True, True, True), BlockResult("b", True, False, True)])
    assert r.gds_clean_rate == 0.5


def test_gate_passes_at_zero_threshold_and_dry_run():
    assert run(SUITE, dry_run=True) == 0
    assert run(SUITE, dry_run=False) == 0
