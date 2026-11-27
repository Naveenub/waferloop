from pathlib import Path

from adapters.contract import StageResult
from rtl_fix.graph import run_fix_loop
from rtl_fix.llm import LLMFixer, build_prompt, parse_reply

ALLOW = lambda *_: True  # noqa: E731
BAD = StageResult(
    status="fail", exit_code=1,
    violations=[
        {"kind": "synth_error", "severity": "error", "file": "a.v", "line": 3, "message": "syntax error"}  # noqa: E501
    ],
)  # fmt: skip


class Backend:
    """Synthesis 'passes' iff no source contains the token BUG."""

    def __init__(self, infra=False):
        self.calls = 0
        self.infra = infra

    def synthesize(self, rtl, top, cfg):
        self.calls += 1
        if self.infra:
            return StageResult(status="error", exit_code=125)
        if any("BUG" in Path(p).read_text() for p in rtl):
            return BAD
        return StageResult(status="ok", exit_code=0, artifacts={"netlist": "file:///n.v"})


class Fix:
    def __init__(self, patches):
        self.patches = list(patches)
        self.seen = []

    def fix(self, sources, top, violations):
        self.seen.append(violations)
        return self.patches.pop(0) if self.patches else {}


def run(backend, fixer, src, tmp_path, **kw):
    return run_fix_loop(backend, fixer, src, "t", tmp_path, authorize=ALLOW, **kw)


def test_clean_first_try(tmp_path):
    b = Backend()
    r = run(b, Fix([]), {"a.v": "ok"}, tmp_path)
    assert r["outcome"] == "clean" and b.calls == 1


def test_fixed_after_patch(tmp_path):
    f = Fix([{"a.v": "module t; endmodule"}])
    r = run(Backend(), f, {"a.v": "BUG"}, tmp_path)
    assert r["outcome"] == "fixed" and r["attempt"] == 2 and r["netlist"]
    assert f.seen[0][0]["message"] == "syntax error"


def test_exhausted(tmp_path):
    f = Fix([{"a.v": "BUG1"}, {"a.v": "BUG2"}])
    r = run(Backend(), f, {"a.v": "BUG"}, tmp_path, max_attempts=3)
    assert r["outcome"] == "exhausted" and r["attempt"] == 3


def test_no_progress_on_repeat_or_empty(tmp_path):
    assert (
        run(Backend(), Fix([{"a.v": "BUG"}]), {"a.v": "BUG"}, tmp_path)["outcome"] == "no_progress"
    )
    assert run(Backend(), Fix([]), {"a.v": "BUG"}, tmp_path)["outcome"] == "bad_patch"


def test_bad_patch_unknown_file_and_traversal(tmp_path):
    r = run(Backend(), Fix([{"../../etc/x": "y"}]), {"a.v": "BUG"}, tmp_path)
    assert r["outcome"] == "bad_patch"


def test_tool_error_stops_without_asking_fixer(tmp_path):
    f = Fix([{"a.v": "x"}])
    r = run(Backend(infra=True), f, {"a.v": "BUG"}, tmp_path)
    assert r["outcome"] == "tool_error" and f.seen == []


def test_policy_denied(tmp_path):
    import pytest

    with pytest.raises(PermissionError):
        run_fix_loop(Backend(), Fix([]), {"a.v": "ok"}, "t", tmp_path)  # default deny


def test_llm_reply_parsing_and_prompt():
    reply = "```verilog\n// file: a.v\nmodule t; endmodule\n```\nnoise ```\n// file: ../x\nbad\n```"
    assert parse_reply(reply) == {"a.v": "module t; endmodule\n"}
    p = build_prompt({"a.v": "x"}, "t", BAD.violations)
    assert "a.v:3: syntax error" in p
    fx = LLMFixer(lambda _p: reply)
    assert "a.v" in fx.fix({"a.v": "x"}, "t", [])
