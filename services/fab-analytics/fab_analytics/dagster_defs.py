"""Dagster assets for the fab plane (blueprint L3: Dagster for data pipelines).

  fab_topics              topic records, from a simulated line or <dir>/<topic>.jsonl dumps
  sensor_trace_clickhouse eqp.trace.raw -> ClickHouse `sensor_trace` (via ClickHouseSink)
  wafer_table             one row per wafer joined from track / metrology / traces
  cd_spc_flags            Phase II SPC on the metrology parameter; flags out-of-band wafers
  excursion_hypotheses    commonality ranking, status `proposed_not_confirmed` (a human confirms)
  sop_qdrant_index        SOP markdown -> per-tenant Qdrant collection

Run: `dagster dev -m fab_analytics.dagster_defs` (needs the `orch` extra). Defaults use the
simulator, an in-memory Qdrant and the hash embedder so the graph runs with no services; point the
resources at real ClickHouse/Qdrant/bge-m3 through config for deployments.
"""

import json
import warnings
from pathlib import Path
from typing import Any

import dagster as dg
import numpy as np
import pandas as pd
from fab_ingest import MemorySink, ingest
from fab_ingest.clickhouse_sink import ClickHouseSink
from fab_ingest.clickhouse_sink import connect as ch_connect
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

from fab_analytics import excursion, spc
from fab_analytics.copilots import chunk_markdown
from fab_analytics.sop_qdrant import (
    UNCALIBRATED_MIN_SCORE,
    Bgem3Embedder,
    HashEmbedder,
    QdrantSopIndex,
    load_calibrated_min_score,
)
from fab_analytics.sop_qdrant import connect as qdrant_connect
from fab_analytics.tables import build_wafer_table

TOPICS = ("eqp.trace.raw", "eqp.events", "mes.track", "metrology.results")


# ---- resources
class TopicsResource(dg.ConfigurableResource):
    source: str = "sim"  # "sim" | "jsonl"
    jsonl_dir: str = ""
    sim_lots: int = 40
    sim_wafers_per_lot: int = 5
    sim_fault_equipment: str = "ETCH-01"
    sim_fault_chamber: str = "B"
    sim_fault_start: int = 60  # < 0 disables the fault

    def load(self) -> dict[str, list[dict]]:
        if self.source == "jsonl":
            d = Path(self.jsonl_dir)
            return {
                t: [
                    json.loads(line) for line in (d / f"{t}.jsonl").read_text().splitlines() if line
                ]
                for t in TOPICS
                if (d / f"{t}.jsonl").exists()
            }
        if self.source != "sim":
            raise ValueError(f"unknown topics source {self.source!r}")
        fault = (
            Fault(self.sim_fault_equipment, self.sim_fault_chamber, self.sim_fault_start)
            if self.sim_fault_start >= 0
            else None
        )
        out = simulate_line(self.sim_lots, self.sim_wafers_per_lot, fault, seed=7)
        sink = MemorySink()
        ingest(out.messages, out.measurements, sink, TENANT_ID, equipment_ids())
        return dict(sink.topics)


class ClickHouseResource(dg.ConfigurableResource):
    host: str = "localhost"
    port: int = 8123
    user: str = "default"
    password: str = ""
    database: str = "default"

    def get_client(self) -> Any:
        return ch_connect(self.host, self.port, self.user, self.password, self.database)


class QdrantResource(dg.ConfigurableResource):
    url: str = ":memory:"  # in-memory is per-process: use a real URL outside of tests
    embedder: str = "hash"  # "hash" | "bge-m3"
    embedder_model: str = "BAAI/bge-m3"  # or a local directory for air-gapped installs
    min_score: float = UNCALIBRATED_MIN_SCORE  # used only when no calibration_file is given
    calibration_file: str = ""  # record from `make sop-calibrate`; must match embedder_model

    def get_client(self) -> Any:
        return qdrant_connect(self.url)

    def resolved_min_score(self) -> float:
        if self.embedder == "hash":
            return 0.05
        if self.calibration_file:
            return load_calibrated_min_score(self.calibration_file, self.embedder_model)
        warnings.warn(
            f"SOP min_score {self.min_score} is not calibrated: run `make sop-calibrate` and set "
            "QdrantResource.calibration_file",
            stacklevel=2,
        )
        return self.min_score

    def index(self, tenant_id: str, client: Any | None = None) -> QdrantSopIndex:
        emb = HashEmbedder() if self.embedder == "hash" else Bgem3Embedder(self.embedder_model)
        return QdrantSopIndex(
            client or self.get_client(), emb, tenant_id, min_score=self.resolved_min_score()
        )


class FabConfig(dg.Config):
    tenant_id: str = str(TENANT_ID)
    metro_param: str = "CD_nm"
    baseline_n: int = 50
    flag_sigma: float = 2.5
    factors: list[str] = ["etch_tool", "litho_tool", "dep_tool"]
    sop_dir: str = ""


# ---- assets
@dg.asset(group_name="fab_ingest")
def fab_topics(topics: TopicsResource) -> dict[str, list[dict]]:
    return topics.load()


@dg.asset(group_name="fab_ingest")
def sensor_trace_clickhouse(
    fab_topics: dict[str, list[dict]], clickhouse: ClickHouseResource
) -> dg.MaterializeResult:
    with ClickHouseSink(clickhouse.get_client()) as sink:
        for rec in fab_topics.get("eqp.trace.raw", []):
            sink.publish("eqp.trace.raw", rec)
    return dg.MaterializeResult(metadata={"rows_written": sink.written})


@dg.asset(group_name="fab_analytics")
def wafer_table(config: FabConfig, fab_topics: dict[str, list[dict]]) -> pd.DataFrame:
    return build_wafer_table(fab_topics, config.metro_param)


@dg.asset_check(asset=wafer_table)
def wafer_table_has_metrology(config: FabConfig, wafer_table: pd.DataFrame) -> dg.AssetCheckResult:
    missing = float(wafer_table[config.metro_param].isna().mean()) if len(wafer_table) else 1.0
    return dg.AssetCheckResult(
        passed=len(wafer_table) > 0 and missing < 0.05,
        metadata={"wafers": len(wafer_table), "missing_fraction": missing},
    )


@dg.asset(group_name="fab_analytics")
def cd_spc_flags(config: FabConfig, wafer_table: pd.DataFrame) -> dg.Output[pd.DataFrame]:
    """Limits come from the first `baseline_n` wafers; only later wafers can raise rule hits."""
    t = wafer_table.copy()
    x = t[config.metro_param].to_numpy(dtype=float)
    if len(x) <= config.baseline_n or np.isnan(x[: config.baseline_n]).any():
        raise ValueError("not enough clean baseline wafers for SPC limits")
    lim = spc.limits_from_baseline(x[: config.baseline_n])
    hits = spc.evaluate(x[config.baseline_n :], lim)
    first = min((config.baseline_n + h.index for h in hits), default=None)
    t["flag"] = (t[config.metro_param] - lim.cl).abs() > config.flag_sigma * lim.sigma
    return dg.Output(
        t,
        metadata={
            "cl": lim.cl, "sigma": lim.sigma, "n_flagged": int(t["flag"].sum()),
            "first_rule_hit_wafer_index": -1 if first is None else first,
        },
    )  # fmt: skip


@dg.asset(group_name="fab_analytics")
def excursion_hypotheses(config: FabConfig, cd_spc_flags: pd.DataFrame) -> dg.Output[list[dict]]:
    """Proposals only. Nothing here sets `confirmed_by`; that stays a named-human action."""
    factors = [f for f in config.factors if f in cd_spc_flags.columns]
    hyps = excursion.rank_commonality(cd_spc_flags, "flag", factors)
    return dg.Output(
        [h.model_dump() for h in hyps],
        metadata={"n_hypotheses": len(hyps), "status": "proposed_not_confirmed",
                  "top": hyps[0].evidence if hyps else "none"},
    )  # fmt: skip


@dg.asset(group_name="fab_knowledge")
def sop_qdrant_index(config: FabConfig, qdrant: QdrantResource) -> dg.MaterializeResult:
    if not config.sop_dir:
        raise ValueError("set sop_dir in the asset config")
    idx = qdrant.index(config.tenant_id)
    docs = sorted(Path(config.sop_dir).glob("*.md"))
    n = sum(idx.replace_doc(p.name, p.read_text()) for p in docs)
    assert n == sum(len(chunk_markdown(p.name, p.read_text())) for p in docs)
    return dg.MaterializeResult(
        metadata={"documents": len(docs), "chunks": n, "collection": idx.collection}
    )


defs = dg.Definitions(
    assets=[
        fab_topics, sensor_trace_clickhouse, wafer_table, cd_spc_flags, excursion_hypotheses,
        sop_qdrant_index,
    ],
    asset_checks=[wafer_table_has_metrology],
    resources={
        "topics": TopicsResource(),
        "clickhouse": ClickHouseResource(
            host=dg.EnvVar("WL_CH_HOST"), password=dg.EnvVar("WL_CH_PASSWORD")
        ),
        "qdrant": QdrantResource(),
    },
)  # fmt: skip
