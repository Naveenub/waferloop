import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).parent


def test_every_readme_slo_has_a_definition_and_a_rule():
    slos = {s["name"] for s in yaml.safe_load((HERE / "slos.yaml").read_text())["slos"]}
    assert slos == {"api_latency", "workflow_start", "control_plane_availability", "flow_success_rate"}
    rules = (HERE / "prometheus-rules.yaml").read_text()
    for needle in ("> 0.5", "> 30", "< 0.995", "by (pdk)"):
        assert needle in rules


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_rules_pass_promtool():
    r = subprocess.run(["promtool", "check", "rules", str(HERE / "prometheus-rules.yaml")],
                       capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
