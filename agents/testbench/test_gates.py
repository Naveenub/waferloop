from pathlib import Path

from adapters.contract import StageResult
from agents.policy import Policy
from agents.spec.agent import DesignSpec, approve
from agents.testbench.agent import TestbenchAgent
from agents.testbench.mutation import apply, find_mutants, mutation_score, select

TB = '// file: tb.sv\ninitial begin $display("FAIL: x"); end\n// TEST PASSED\n$finish;'
REPLY = f"```systemverilog\n{TB}\n```"
RTL = {
    "m.v": (
        "module m(input clk, input [3:0] a, b, output reg [3:0] q, output y);\n"
        "  // a == b is a comment, a + b too\n"
        "  assign y = a & b;\n"
        '  always @(posedge clk) q <= a + b; // "x == y" in a string stays\n'
        "endmodule\n"
    )
}


def spec():
    s = DesignSpec(name="m", top="m", summary="s", ports=[{"name": "clk", "dir": "input"}])
    return approve(s, "alice")


def test_find_mutants_skips_comments_strings_and_nonblocking_assign():
    ms = find_mutants(RTL)
    assert [(m.old, m.new) for m in ms] == [("&", "|"), ("+", "-")]
    assert [m.line for m in ms] == [3, 4]
    assert "q <= a - b" in apply(RTL, ms[1])["m.v"]  # `<=` untouched, only `+` flipped


def test_operator_lookarounds():
    src = {"x.v": "a = b >> 1; c = d[i +: 4]; e = f -> g; h = i && j; k = (a < b) ? 1'b0 : 1'b1;"}
    olds = [(m.old, m.new) for m in find_mutants(src)]
    assert ("&&", "||") in olds and ("<", ">=") in olds
    assert ("1'b0", "1'b1") in olds and ("1'b1", "1'b0") in olds
    assert not any(o in ("+", "-", ">") for o, _ in olds)
    ops = [(m.old, m.new) for m in find_mutants({"y.v": "a = ~b ^ (c >> 1); d = !e; f = ~&g;"})]
    assert ("^", "&") in ops and (">>", "<<") in ops and ("!", "") in ops
    assert ops.count(("~", "")) == 1  # `~b` only; the `~` of the `~&` reduction is left alone


def test_select_is_even_and_deterministic():
    ms = find_mutants({"x.v": "a=b&c|d&e|f&g|h;"})
    assert len(ms) == 6 and select(ms, 3) == select(ms, 3) and len(select(ms, 3)) == 3
    assert select(ms, 99) == ms and select(ms, 0) == []


class Sim:
    """Passes the original; a mutant fails iff `catches` is in its RTL."""

    def __init__(self, catches="|", cov=90.0):
        self.catches, self.cov, self.calls = catches, cov, 0

    def simulate(self, rtl, tb, cfg):
        self.calls += 1
        text = "".join(Path(p).read_text() for p in rtl)
        if "BUILD" in text:
            v = [{"kind": "sim_build_error", "severity": "error", "message": "x"}]
            return StageResult(status="fail", exit_code=1, violations=v)
        if self.catches in text:
            v = [{"kind": "test_failed", "severity": "error", "message": "FAIL: x"}]
            return StageResult(status="fail", exit_code=1, violations=v)
        return StageResult(status="ok", exit_code=0, metrics={"coverage_pct": self.cov})


def allow(agent, tool, args):
    return True


def test_mutation_score_counts_killed_survived_invalid(tmp_path):
    r = mutation_score(Sim("|"), RTL, "tb.sv", tmp_path, {}, allow)
    assert (r.killed, r.survived, r.invalid, r.score) == (1, 1, 0, 0.5)
    assert r.survivors[0].old == "+"
    broken = {"m.v": RTL["m.v"] + "// BUILD\n"}
    r = mutation_score(Sim("|"), broken, "tb.sv", tmp_path / "b", {}, allow)
    assert r.invalid == 2 and r.score is None


def run(tmp_path, backend, **gates):
    class F:
        def fix(self, *a):
            return {}

    agent = TestbenchAgent(lambda p: REPLY, F(), **gates)
    return agent.run(backend, spec(), RTL, tmp_path, Policy(caps={"simulate": 20}).authorize)


def test_gates_off_by_default_keeps_old_behaviour(tmp_path):
    b = Sim()
    st, tb = run(tmp_path, b)
    assert st["outcome"] == "clean" and "gates" not in st and b.calls == 1


def test_coverage_gate(tmp_path):
    st, _ = run(tmp_path / "a", Sim(cov=90.0), min_coverage=80)
    assert st["outcome"] == "clean" and st["gates"] == {"coverage_pct": 90.0}
    st, _ = run(tmp_path / "b", Sim(cov=50.0), min_coverage=80)
    assert st["outcome"] == "low_coverage" and st["gates"]["coverage_pct"] == 50.0


def test_coverage_gate_fails_closed_without_coverage_data(tmp_path):
    class NoCov(Sim):
        def simulate(self, rtl, tb, cfg):
            r = super().simulate(rtl, tb, cfg)
            return r.model_copy(update={"metrics": {}})

    st, _ = run(tmp_path, NoCov(), min_coverage=1)
    assert st["outcome"] == "low_coverage"


def test_mutation_gate(tmp_path):
    st, _ = run(tmp_path / "a", Sim("|"), min_mutation=0.5)
    assert st["outcome"] == "clean" and st["gates"]["mutation_score"] == 0.5
    st, _ = run(tmp_path / "b", Sim("|"), min_mutation=0.9)
    assert st["outcome"] == "weak_mutation"
    # a testbench that kills nothing must not pass any positive threshold
    st, _ = run(tmp_path / "c", Sim("NEVER"), min_mutation=0.1)
    assert st["outcome"] == "weak_mutation" and st["gates"]["mutation_score"] == 0.0


def test_mutation_gate_denied_tool_is_tool_error(tmp_path):
    class F:
        def fix(self, *a):
            return {}

    pol = Policy(allowed={"testbench": frozenset({"simulate"})})  # no "mutation" agent
    st, _ = TestbenchAgent(lambda p: REPLY, F(), min_mutation=0.5).run(
        Sim(), spec(), RTL, tmp_path, pol.authorize
    )
    assert st["outcome"] == "tool_error"
