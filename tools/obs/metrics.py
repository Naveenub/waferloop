"""The metrics named in infra/slo/slos.yaml; the rules are in infra/slo/prometheus-rules.yaml.

Shared by apps/api (scraped at /metrics) and the design worker (`WL_METRICS_PORT`). Renaming a
metric here without renaming it in the rules blinds the SLOs; infra/slo/test_slo.py checks both.
"""

from __future__ import annotations

import os
from datetime import datetime

from prometheus_client import Counter, Histogram, start_http_server

# 0.5 s is the API SLO threshold: keep it as a bucket edge, the quantile is only exact on an edge.
API_LATENCY = Histogram(
    "wl_api_request_duration_seconds",
    "API request duration by route template (not raw path)",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
# The 30 s bucket edge is the workflow-start SLO threshold.
WORKFLOW_START = Histogram(
    "wl_workflow_start_seconds",
    "Seconds from a design run being scheduled to its worker starting it (first attempt only)",
    buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300),
)
FLOW_RUNS = Counter(
    "wl_flow_runs_total",
    "Completed design flow runs: success = a GDS was produced, failure = it finished without one",
    ["pdk", "status"],
)


def observe_workflow_start(scheduled: datetime, started: datetime) -> None:
    WORKFLOW_START.observe(max(0.0, (started - scheduled).total_seconds()))


def serve_from_env() -> None:
    """Expose /metrics on WL_METRICS_PORT for a process that has no HTTP server of its own."""
    port = os.environ.get("WL_METRICS_PORT")
    if port:
        start_http_server(int(port))
