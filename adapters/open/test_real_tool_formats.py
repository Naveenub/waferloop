# ruff: noqa: E501  (verbatim tool output)
"""Parser regressions captured from REAL tool output (sby 0.33 + yosys 0.33, Verilator 5.020, netgen 1.5.133).

Each of these was a miss against the synthetic logs the parsers were first written from.
"""

from adapters.open.parsers import parse_lcov, parse_netgen_lvs_report, parse_sby_log

# sby tags every line with the work dir in brackets, and the work dir contains `/`.
SBY_PASS = """SBY  7:48:07 [/work/prop] engine_0: ##   0:00:00  Status: passed
SBY  7:48:07 [/work/prop] DONE (PASS, rc=0)
"""

# prove mode with smtbmc runs a base case and an induction step as `engine_0.basecase` / `engine_0.induction`.
SBY_CEX = """SBY  7:50:18 [/work/prop] engine_0.basecase: ##   0:00:00  Checking assertions in step 2..
SBY  7:50:18 [/work/prop] engine_0.basecase: ##   0:00:00  BMC failed!
SBY  7:50:18 [/work/prop] engine_0.basecase: ##   0:00:00  Assert failed in arb4_formal: 001_props_arb4.v:7.47-8.38 ($assert$001_props_arb4.v:7$16)
SBY  7:50:18 [/work/prop] DONE (FAIL, rc=2)
"""

# A true property that is not k-inductive: the induction step fails, which is NOT a counterexample.
SBY_UNKNOWN = """SBY  7:55:53 [/work/prop] engine_0.basecase: ##   0:00:00  Checking assertions in step 19..
SBY  7:55:53 [/work/prop] engine_0.induction: ##   0:00:00  Checking assertions in step 3..
SBY  7:55:53 [/work/prop] engine_0.induction: ##   0:00:00  Assert failed in counter_formal: 001_props_ne12.v:4.3-4.28 ($assert$001_props_ne12.v:4$6)
SBY  7:55:53 [/work/prop] DONE (UNKNOWN, rc=4)
"""


def test_sby_done_with_slash_in_workdir_tag():
    assert parse_sby_log(SBY_PASS)["verdict"] == "PASS"


def test_sby_basecase_counterexample_is_parsed():
    p = parse_sby_log(SBY_CEX)
    assert p["verdict"] == "FAIL" and p["cex_step"] == 2
    assert p["violations"] and p["violations"][0]["kind"] == "formal_cex"


def test_sby_induction_step_failure_is_not_a_counterexample():
    p = parse_sby_log(SBY_UNKNOWN)
    assert p["verdict"] == "UNKNOWN"
    assert not p["violations"] and p["cex_step"] is None


def test_lcov_from_verilator_5020_has_src_paths_and_no_branch_records():
    info = "TN:verilator_coverage\nSF:src/000_crc8.v\nDA:4,6\nDA:13,0\nend_of_record\n"
    cov = parse_lcov(info, include="src/")
    assert cov["lines"] == (1, 2) and cov["branches"] == (0, 0)
    assert cov["holes"] == [{"file": "src/000_crc8.v", "line": 13, "type": "line"}]


NETGEN_BAD = """NET mismatches: Class fragments follow (with fanout counts):
Circuit 1: top                             |Circuit 2: top
Net: vss                                   |Net: vss
---------------------------------------------------------------------------------------
DEVICE mismatches: Class fragments follow (with node fanout counts):
Instance: inv1                             |Instance: X1
Netlists do not match.
"""


def test_netgen_real_mismatch_headers_are_classified():
    rules = [v["rule"] for v in parse_netgen_lvs_report(NETGEN_BAD)]
    assert "net_difference" in rules and "device_difference" in rules
