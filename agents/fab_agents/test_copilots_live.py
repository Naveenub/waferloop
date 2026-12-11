"""Copilots against a REAL model through the LiteLLM gateway.

Skipped unless WL_GATEWAY_URL is set (and WL_GATEWAY_KEY if the proxy needs one):

    WL_GATEWAY_URL=http://localhost:4000 make fab-copilots-live     # prints COPILOTS-LIVE {...}
    WL_GATEWAY_URL=... pytest agents/fab_agents/test_copilots_live.py -s

Asserts that a live model cannot change a fact: the ranking, outcome and citations match the
no-LLM run. Whether the model's prose passes verification is model-dependent, so it is reported
(and gated with `--require-llm` in the runner), not asserted here.
"""

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("WL_GATEWAY_URL"), reason="WL_GATEWAY_URL not set"
)


def test_real_model_leaves_the_facts_intact():
    from tools.fab_real.run_copilots import run

    report, rc = run()
    assert rc != 2, report
    for name, c in report["copilots"].items():
        assert c["facts_unchanged"], (name, c)
        assert c["text_source"] in {"llm", "template", "extractive"}
    print("COPILOTS-LIVE", report)
