import pytest

pytest.importorskip("dagster")
pytest.importorskip("qdrant_client")

import dagster as dg  # noqa: E402

from fab_analytics import dagster_defs as d  # noqa: E402


class FakeCH(d.ClickHouseResource):
    """Records inserts instead of talking to a server."""

    def get_client(self):
        class C:
            rows = 0

            def insert(self, table, data, column_names):
                FakeCH_rows.append(len(data))

        return C()


FakeCH_rows: list[int] = []


def _run(assets, tmp_path=None, **cfg):
    FakeCH_rows.clear()
    return dg.materialize(
        assets,
        resources={
            "topics": d.TopicsResource(),
            "clickhouse": FakeCH(),
            "qdrant": d.QdrantResource(),
        },
        run_config={"ops": {k: {"config": v} for k, v in cfg.items()}} if cfg else None,
    )


def test_defs_load_and_register_every_asset():
    keys = {k.to_user_string() for k in d.defs.resolve_asset_graph().get_all_asset_keys()}
    assert keys == {
        "fab_topics", "sensor_trace_clickhouse", "wafer_table", "cd_spc_flags",
        "excursion_hypotheses", "sop_qdrant_index",
    }  # fmt: skip


def test_pipeline_finds_the_injected_etch_chamber_and_does_not_confirm():
    res = _run([d.fab_topics, d.wafer_table, d.cd_spc_flags, d.excursion_hypotheses])
    assert res.success
    hyps = res.output_for_node("excursion_hypotheses")
    assert hyps and (hyps[0]["factor"], hyps[0]["level"].endswith("/B")) == ("etch_tool", True)
    assert hyps[0]["p_adjusted"] < 0.05
    ev = res.get_asset_materialization_events()
    meta = next(e for e in ev if e.asset_key.to_user_string() == "excursion_hypotheses")
    assert meta.materialization.metadata["status"].value == "proposed_not_confirmed"


def test_trace_rows_reach_the_clickhouse_writer():
    res = _run([d.fab_topics, d.sensor_trace_clickhouse])
    assert (
        res.success
        and sum(FakeCH_rows) == len(res.output_for_node("fab_topics")["eqp.trace.raw"]) > 0
    )


def test_asset_check_fails_on_an_empty_wafer_table():
    import pandas as pd

    r = d.wafer_table_has_metrology(d.FabConfig(), pd.DataFrame({"CD_nm": []}))
    assert not r.passed


def test_spc_asset_refuses_without_a_clean_baseline():
    import pandas as pd

    with pytest.raises(ValueError, match="baseline"):
        d.cd_spc_flags(d.FabConfig(baseline_n=50), pd.DataFrame({"CD_nm": [1.0] * 10}))


def test_sop_asset_indexes_markdown_into_per_tenant_collection(tmp_path):
    (tmp_path / "etch.md").write_text(
        "# Seasoning\nRun SEASON-03 after a wet clean.\n# Alarm\nStop the lot.\n"
    )
    res = _run(
        [d.sop_qdrant_index], sop_qdrant_index={"sop_dir": str(tmp_path), "tenant_id": "fab1"}
    )
    assert res.success
    ev = res.get_asset_materialization_events()[0].materialization.metadata
    assert ev["chunks"].value == 2 and ev["collection"].value == "sop_fab1"


def test_uncalibrated_embedder_threshold_warns_and_a_calibration_file_replaces_it(tmp_path):
    import json

    r = d.QdrantResource(embedder="bge-m3", embedder_model="/m")
    with pytest.warns(UserWarning, match="not calibrated"):
        assert r.resolved_min_score() == 0.35
    f = tmp_path / "cal.json"
    f.write_text(json.dumps({"min_score": 0.61, "model": "/m", "enough_data": True}))
    cal = d.QdrantResource(embedder="bge-m3", embedder_model="/m", calibration_file=str(f))
    assert cal.resolved_min_score() == 0.61
    assert d.QdrantResource().resolved_min_score() == 0.05  # hash embedder: lexical, own scale
