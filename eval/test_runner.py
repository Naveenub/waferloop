import pytest

import eval.runner as runner_mod
from adapters.contract import StageResult
from agents.test_agents import DRC, Fake
from eval.runner import NullFixer, PipelineRunner
from eval.sources import SourceError, _inside, fetch, resolve

BLOCK = {
    "name": "t", "top": "t", "source": "git:o/r", "rev": "a" * 40,
    "files": ["rtl/a.v", "rtl/b.v"], "include_dirs": ["rtl"], "defines": ["SYNTHESIS"],
    "frontend": "yosys", "clock_port": "clk", "clock_period_ns": 10,
}  # fmt: skip


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl" / "a.v").write_text("module t; endmodule")
    (root / "rtl" / "b.v").write_text("module u; endmodule")
    monkeypatch.setattr(runner_mod, "fetch", lambda block, cache: root)
    return root


class Spy(Fake):
    def synthesize(self, rtl, top, cfg):
        self.synth_cfg = cfg
        return super().synthesize(rtl, top, cfg)


def test_runner_scores_clean_block_from_tool_metrics(tree, tmp_path):
    b = Spy()
    r = PipelineRunner(b, work_root=tmp_path / "w", cache=tmp_path / "c").run(BLOCK, "gf180")
    assert (r.clean, r.pdk, r.stop_reason, r.tune_runs) == (True, "gf180", "", 1)
    assert r.area_um2 == 10.0 and r.config_hash
    assert b.synth_cfg["pdk"] == "gf180" and b.synth_cfg["defines"] == ["SYNTHESIS"]
    assert b.synth_cfg["include_dirs"] == [str(tree / "rtl")]
    assert b.pnr_cfgs[0]["pdk"] == "gf180" and b.pnr_cfgs[0]["clock_port"] == "clk"


def test_runner_never_counts_a_dirty_or_gdsless_result_as_clean(tree, tmp_path):
    dirty = PipelineRunner(Fake(pnr=(DRC,)), work_root=tmp_path / "a", cache=tmp_path).run(
        BLOCK, "sky130"
    )
    assert dirty.flow_ok and not dirty.drc_clean and not dirty.clean
    assert dirty.stop_reason.startswith("tune_") and dirty.tune_runs >= 1
    nogds = StageResult(status="fail", exit_code=1, metrics={"drc_clean": 1.0, "lvs_clean": 1.0})
    r = PipelineRunner(Fake(pnr=(nogds,)), work_root=tmp_path / "b", cache=tmp_path).run(
        BLOCK, "sky130"
    )
    assert not r.flow_ok and not r.clean  # signoff flags without a GDS do not count


def test_runner_reports_source_errors_and_synth_stop(tree, tmp_path, monkeypatch):
    run = PipelineRunner(Fake(), work_root=tmp_path / "w", cache=tmp_path).run
    assert run({**BLOCK, "files": ["rtl/missing.v"]}, "sky130").stop_reason.startswith(
        "source_error"
    )
    (tree / "rtl" / "a.v").write_text("module t; // SYNTHBUG\nendmodule")
    r = PipelineRunner(Fake(), fixer=NullFixer(), work_root=tmp_path / "w2", cache=tmp_path).run(
        BLOCK, "sky130"
    )
    assert r.stop_reason.startswith("synth_") and not r.flow_ok and r.tune_runs == 0


def test_runner_converts_policy_denial_into_a_failed_result(tree, tmp_path, monkeypatch):
    def denied(graph, init):
        raise PermissionError("agent 'flow_tuner' may not call 'lint'")

    monkeypatch.setattr(runner_mod, "run_design", denied)
    r = PipelineRunner(Fake(), work_root=tmp_path / "w", cache=tmp_path).run(BLOCK, "sky130")
    assert not r.clean and r.stop_reason.startswith("policy_denied")


# ---- sources -------------------------------------------------------------------------------
def test_paths_cannot_escape_their_root(tmp_path):
    with pytest.raises(SourceError):
        _inside(tmp_path, "../etc/passwd")
    with pytest.raises(SourceError):
        resolve({"files": ["../x.v"]}, tmp_path)


def test_fetch_rejects_unpinned_or_malformed_sources(tmp_path):
    for bad in ({"source": "git:o/r", "rev": "main"}, {"source": "https://x/y", "rev": "a" * 40}):
        with pytest.raises(SourceError):
            fetch({"name": "x", **bad}, tmp_path)


def test_resolve_orders_files_and_appends_extra(tmp_path):
    (tmp_path / "a.v").write_text("")
    from eval.sources import REPO_ROOT

    files, _ = resolve(
        {"files": ["a.v"], "extra_files": ["tools/flows/ibex/prim_buf.sv"]}, tmp_path
    )
    assert files == [
        (tmp_path / "a.v").resolve(),
        (REPO_ROOT / "tools/flows/ibex/prim_buf.sv").resolve(),
    ]


def test_source_edits_apply_exactly_once_and_are_counted(tree, tmp_path):
    edit = {"file": "rtl/a.v", "old": "module t;", "new": "module t; wire w;"}
    r = PipelineRunner(Spy(), work_root=tmp_path / "w", cache=tmp_path).run(
        {**BLOCK, "source_edits": [edit]}, "sky130"
    )
    assert r.source_edits == 1 and r.clean
    staged = next((tmp_path / "w").glob("**/attempt*/*a.v"), None) or next(
        (tmp_path / "w").glob("**/*a.v")
    )
    assert "wire w;" in staged.read_text()
    for bad in ({**edit, "old": "nope"}, {**edit, "old": "module"}):  # no match / matches twice
        (tree / "rtl" / "a.v").write_text("module t; endmodule module u; endmodule")
        out = PipelineRunner(Spy(), work_root=tmp_path / "w2", cache=tmp_path).run(
            {**BLOCK, "source_edits": [bad]}, "sky130"
        )
        assert out.stop_reason.startswith("source_error") and not out.clean


def test_validate_rejects_malformed_or_misdirected_edits():
    from eval.harness import validate_suite

    good = {"name": "a", "top": "a", "source": "git:o/r", "rev": "a" * 40, "files": ["a.v"],
            "clock_period_ns": 10}  # fmt: skip
    base = {"pdks": ["sky130"]}
    ok = {"file": "a.v", "old": "x", "new": "y"}
    assert validate_suite({**base, "blocks": [{**good, "source_edits": [ok]}]}) == []
    for bad in (
        {"file": "a.v", "old": "", "new": "y"},
        {"file": "z.v", "old": "x", "new": "y"},
        {"file": "a.v"},
    ):
        assert validate_suite({**base, "blocks": [{**good, "source_edits": [bad]}]})


def test_runner_reports_per_block_cost_from_meter(tree, tmp_path):
    class M:
        usd, unpriced_calls = 1.0, 0

    class Spending(Fake):
        def synthesize(self, rtl, top, cfg):
            M.usd += 0.25  # one gateway call's spend during this block
            return super().synthesize(rtl, top, cfg)

    r = PipelineRunner(Spending(), meter=M, work_root=tmp_path / "w", cache=tmp_path / "c").run(
        BLOCK, "sky130"
    )
    assert r.cost_usd == pytest.approx(0.25)
    # no meter: still 0.0
    r0 = PipelineRunner(Fake(), work_root=tmp_path / "w0", cache=tmp_path).run(BLOCK, "sky130")
    assert r0.cost_usd == 0.0


# ---- stepwise (one Temporal activity per graph node) ---------------------------------------
def _stepper(tmp_path, saver, tree_unused=None):
    return PipelineRunner(
        Fake(), fixer=NullFixer(), work_root=tmp_path / "w", cache=tmp_path,
        persist=lambda key: (None, saver),
    )  # fmt: skip


def test_step_runs_one_node_per_call_and_matches_run(tree, tmp_path):
    pytest.importorskip("langgraph")
    from langgraph.checkpoint.memory import InMemorySaver

    r = _stepper(tmp_path, InMemorySaver())
    s1 = r.step(BLOCK, "sky130", first=True)
    assert not s1["done"] and s1["result"] is None  # synth ran, tune has not
    s2 = r.step(BLOCK, "sky130", first=False)
    assert s2["done"] and s2["result"].clean
    again = r.step(BLOCK, "sky130", first=True)  # retry after the last node: no rerun
    assert again["done"] and again["result"].clean
    plain = PipelineRunner(Fake(), fixer=NullFixer(), work_root=tmp_path / "w2", cache=tmp_path)
    assert plain.run(BLOCK, "sky130").clean


def test_step_reports_a_lost_checkpoint_for_later_stages(tree, tmp_path):
    pytest.importorskip("langgraph")
    from langgraph.checkpoint.memory import InMemorySaver

    r = _stepper(tmp_path, InMemorySaver())
    assert r.step(BLOCK, "sky130", first=False)["lost"]
