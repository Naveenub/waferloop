import pytest

from adapters.contract import StageResult
from wl_verify.formal import run_formal_loop, validate_props

ALLOW = lambda *_: True  # noqa: E731
SEED = "module p(input clk); always @(posedge clk) assert(1); endmodule"
SEED_COVER = SEED + "\n// cover(x)\nalways @* cover(1);"


def res(status, *kinds, **metrics):
    return StageResult(
        status=status,
        exit_code=0,
        metrics=metrics,
        violations=[{"kind": k, "severity": "error", "message": k} for k in kinds],
    )


class FakeSby:
    """Scripted verdicts per call; records the cfg of every call."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def formal(self, rtl, props, cfg):
        self.calls.append((cfg, open(props).read()))
        return self.script.pop(0) if self.script else res("fail", "formal_inconclusive")


class Lemmas:
    def __init__(self, *outs):
        self.outs, self.calls = list(outs), 0

    def propose(self, props, sources, top, violations):
        self.calls += 1
        return self.outs.pop(0) if self.outs else None


def go(sby, lemmas=None, tmp_path=None, props=SEED, **kw):
    return run_formal_loop(
        sby, lemmas, {"d.v": "module d; endmodule"}, props, "d", tmp_path, authorize=ALLOW, **kw
    )


def test_proved_first_try(tmp_path):
    r = go(FakeSby(res("ok")), tmp_path=tmp_path)
    assert r["outcome"] == "proved" and r["decided"] and r["attempts"] == 1


def test_counterexample_on_seed_is_final_and_never_retried(tmp_path):
    s = FakeSby(res("fail", "formal_cex"), res("ok"))
    r = go(s, Lemmas(SEED + "\nassert(2);"), tmp_path)
    assert r["outcome"] == "counterexample" and r["decided"] and len(s.calls) == 1
    assert r["violations"][0]["kind"] == "formal_cex"


def test_unknown_escalates_engine_then_proves(tmp_path):
    s = FakeSby(res("fail", "formal_inconclusive"), res("ok"))
    r = go(s, tmp_path=tmp_path)
    assert r["outcome"] == "proved" and r["attempts"] == 2
    assert s.calls[0][0]["engine"] == "smtbmc_boolector" and s.calls[1][0]["engine"] == "abc_pdr"
    assert all(c[0]["mode"] == "prove" for c in s.calls)


def test_baseline_single_attempt_is_inconclusive_not_proved(tmp_path):
    r = go(FakeSby(res("fail", "formal_inconclusive")), tmp_path=tmp_path, max_attempts=1)
    assert r["outcome"] == "inconclusive" and not r["decided"]


def test_lemma_helps_prove(tmp_path):
    lemma = SEED + "\nalways @* assert(1 == 1);"
    s = FakeSby(res("fail", "formal_inconclusive"), res("ok"))
    r = go(s, Lemmas(lemma), tmp_path)
    assert r["outcome"] == "proved" and s.calls[1][1] == lemma and r["final_props"] == lemma


def test_cex_after_lemma_discards_lemma_and_continues_from_seed(tmp_path):
    lemma = SEED + "\nassert(0);"
    s = FakeSby(res("fail", "formal_inconclusive"), res("fail", "formal_cex"), res("ok"))
    r = go(s, Lemmas(lemma), tmp_path)
    assert r["outcome"] == "proved" and s.calls[2][1] == SEED
    assert r["history"][1]["lemmas_discarded"] is True


@pytest.mark.parametrize(
    "bad",
    [
        SEED + "\nassume(a);",
        SEED + "\nassume property (x);",
        SEED + "\n$assume(x);",
        SEED + "\nrestrict(x);",
        "module other; endmodule",  # original text changed
        "   ",
    ],
)
def test_lemma_writer_cannot_assume_or_rewrite(tmp_path, bad):
    r = go(FakeSby(res("fail", "formal_inconclusive")), Lemmas(bad), tmp_path)
    assert r["outcome"] == "bad_patch"
    assert validate_props(SEED, bad) is not None


def test_vacuity_check_on_declared_covers(tmp_path):
    s = FakeSby(res("ok"), res("fail", "cover_unreached"))
    r = go(s, tmp_path=tmp_path, props=SEED_COVER)
    assert r["outcome"] == "vacuous" and not r["decided"]
    assert [c[0]["mode"] for c in s.calls] == ["prove", "cover"]


def test_proved_with_reachable_covers(tmp_path):
    r = go(FakeSby(res("ok"), res("ok")), tmp_path=tmp_path, props=SEED_COVER)
    assert r["outcome"] == "proved"


def test_props_that_do_not_elaborate_are_bad_input(tmp_path):
    assert go(FakeSby(res("fail", "synth_error")), tmp_path=tmp_path)["outcome"] == "bad_input"


def test_infra_error(tmp_path):
    assert go(FakeSby(res("error", "tool_error")), tmp_path=tmp_path)["outcome"] == "tool_error"


def test_exhausted_is_inconclusive(tmp_path):
    r = go(FakeSby(), tmp_path=tmp_path, max_attempts=3)
    assert r["outcome"] == "inconclusive" and r["attempts"] == 3


def test_policy_denial(tmp_path):
    s = FakeSby(res("ok"))
    with pytest.raises(PermissionError):
        run_formal_loop(s, None, {"d.v": "x"}, SEED, "d", tmp_path)
    assert s.calls == []


def test_lemma_cannot_smuggle_assume_through_macros():
    assert validate_props(SEED, SEED + "\n`define A ass``ume\n") is not None
    assert validate_props(SEED, SEED + "\nassume property (x);") is not None


def test_vacuity_check_also_sees_cover_property(tmp_path):
    seed = SEED + "\nalways @* cover property (1);"
    s = FakeSby(res("ok"), res("fail", "cover_unreached"))
    assert go(s, tmp_path=tmp_path, props=seed)["outcome"] == "vacuous"


def test_bmc_fallback_counterexample_is_final_and_runs_on_seed_props(tmp_path):
    lemma = SEED + "\nalways @* assert(1 == 1);"
    s = FakeSby(*[res("fail", "formal_inconclusive")] * 3, res("fail", "formal_cex"))
    r = go(s, Lemmas(lemma), tmp_path, max_attempts=3, depth=10)
    cfg, props = s.calls[-1]
    assert cfg["mode"] == "bmc" and cfg["engine"] == "smtbmc_boolector"
    assert cfg["depth"] == 2 * s.calls[-2][0]["depth"] and props == SEED  # lemmas never reach BMC
    assert r["outcome"] == "counterexample" and r["decided"] and r["attempts"] == 3
    assert r["violations"][0]["kind"] == "formal_cex"
    assert r["history"][-1]["bmc"] == "fail"


def test_bmc_clean_run_is_bounded_never_proved(tmp_path):
    s = FakeSby(res("fail", "formal_inconclusive"), res("ok"))
    r = go(s, tmp_path=tmp_path, max_attempts=1, depth=20)
    assert r["outcome"] == "bounded" and not r["decided"] and r["bounded_depth"] == 40
    assert s.calls[-1][0]["mode"] == "bmc" and len(s.calls) == 2


def test_bmc_depth_is_capped(tmp_path):
    s = FakeSby(res("fail", "formal_inconclusive"), res("ok"))
    r = go(s, tmp_path=tmp_path, max_attempts=1, depth=400)
    assert r["bounded_depth"] == 500


def test_bmc_fallback_off_is_the_one_run_baseline(tmp_path):
    s = FakeSby(res("fail", "formal_inconclusive"), res("fail", "formal_cex"))
    r = go(s, tmp_path=tmp_path, max_attempts=1, bmc_fallback=False)
    assert r["outcome"] == "inconclusive" and len(s.calls) == 1 and r["bounded_depth"] is None


def test_bmc_without_verdict_stays_inconclusive(tmp_path):
    r = go(FakeSby(), tmp_path=tmp_path, max_attempts=2)
    assert r["outcome"] == "inconclusive" and r["history"][-1]["kinds"] == ["formal_inconclusive"]


def test_bmc_tool_error_is_tool_error(tmp_path):
    s = FakeSby(res("fail", "formal_inconclusive"), res("error", "tool_error"))
    assert go(s, tmp_path=tmp_path, max_attempts=1)["outcome"] == "tool_error"


def test_no_progress_on_the_ladder_also_falls_back_to_bmc(tmp_path):
    # At the depth cap, rung 2 repeats the first configuration: strengthen stops without a 3rd run.
    s = FakeSby(*[res("fail", "formal_inconclusive")] * 2, res("ok"))
    r = go(s, tmp_path=tmp_path, depth=500, max_attempts=4)
    assert r["attempts"] == 2 and r["outcome"] == "bounded" and r["bounded_depth"] == 500
    assert [c[0]["mode"] for c in s.calls] == ["prove", "prove", "bmc"]
