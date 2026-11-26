import re
from pathlib import Path

SQL = (Path(__file__).parent / "schema_v0.sql").read_text()
EXPECTED = {
    "tenant",
    "project",
    "design",
    "design_version",
    "flow_run",
    "stage_run",
    "artifact",
    "ppa_metric",
    "violation",
    "agent_run",
    "agent_step",
    "tool_call",
    "approval",
    "eval_run",
    "fab",
    "equipment",
    "process_step",
    "lot",
    "wafer",
    "track_event",
    "measurement",
    "spc_chart",
    "excursion",
    "wafer_map",
}


def test_all_blueprint_tables_present():
    found = set(re.findall(r"create table (\w+)\(", SQL))
    assert found == EXPECTED
