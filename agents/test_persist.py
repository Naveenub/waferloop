import pytest

pytest.importorskip("langgraph")

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from agents.graphs.design_flow import build_design_graph, run_design  # noqa: E402
from agents.graphs.persist import _summary, agent_run_id  # noqa: E402
from agents.test_agents import INIT, Fake, Fixer, Policy  # noqa: E402


class Sink:
    def __init__(self):
        self.rows = []

    def step(self, node, update):
        self.rows.append((node, update))


def test_every_node_writes_a_step_and_state_is_checkpointed(tmp_path):
    sink, saver = Sink(), InMemorySaver()
    g = build_design_graph(
        Fake(), tmp_path, synth_fixer=Fixer("x"), policy=Policy(), recorder=sink, checkpointer=saver
    )
    final = run_design(g, INIT, thread_id="t1")
    assert [n for n, _ in sink.rows] == ["synth_fix", "tune"]
    assert final["stages"] == ["synth", "tune"]
    assert saver.get_tuple({"configurable": {"thread_id": "t1"}}) is not None


def test_summary_keeps_scalars_only_and_run_id_is_stable():
    assert _summary({"top": "alu", "sources": {"a": "x"}}) == {
        "top": "alu",
        "keys": ["sources", "top"],
    }
    assert agent_run_id("k") == agent_run_id("k")
