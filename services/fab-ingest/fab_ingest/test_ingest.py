import base64
import zlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from fab_ingest import TOPICS, MemorySink, SensorSample, ingest
from fab_ingest.gem import Decoder, SecsMessage
from fab_ingest.loaders import load_secom, load_wm811k
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

TS = datetime(2026, 11, 1, tzinfo=UTC)


def _run(**kw):
    out = simulate_line(**kw)
    sink = MemorySink()
    res = ingest(out.messages, out.measurements, sink, TENANT_ID, equipment_ids())
    return out, sink, res


def test_topics_match_kafka_config():
    cfg = yaml.safe_load((Path(__file__).parents[3] / "data" / "kafka_topics.yaml").read_text())
    assert set(TOPICS) <= set(cfg["topics"])


def test_sim_ingest_publishes_all_topics_no_rejects():
    out, sink, res = _run(n_lots=3, wafers_per_lot=2)
    assert not res.rejected
    n_wafers = 3 * 2
    assert len(sink.topics["mes.track"]) == n_wafers * 3  # litho, etch, dep
    assert len(sink.topics["metrology.results"]) == n_wafers
    assert len(sink.topics["eqp.trace.raw"]) == n_wafers * 6  # 2 params x 3 samples
    assert len(sink.topics["eqp.events"]) == n_wafers * 3 * 2


def test_sim_is_deterministic_and_fault_shifts_cd():
    a = simulate_line(seed=1, fault=Fault("ETCH-02", "B", 0)).measurements
    b = simulate_line(seed=1, fault=Fault("ETCH-02", "B", 0)).measurements
    assert [m.value for m in a] == [m.value for m in b]
    clean = simulate_line(seed=1).measurements
    assert sum(m.value for m in a) > sum(m.value for m in clean)


def test_bad_value_and_naive_ts_rejected():
    with pytest.raises(ValidationError):
        SensorSample(
            tenant_id=TENANT_ID,
            equipment_id=equipment_ids()["ETCH-01"],
            chamber="A",
            param="p",
            ts=TS,
            value=float("nan"),
        )
    with pytest.raises(ValidationError):
        SensorSample(
            tenant_id=TENANT_ID,
            equipment_id=equipment_ids()["ETCH-01"],
            chamber="A",
            param="p",
            ts=datetime(2026, 1, 1),
            value=1.0,
        )


def test_pipeline_dead_letters_instead_of_dropping():
    bad = [
        SecsMessage(6, 1, "NOPE-9", TS, {"chamber": "A", "param": "p", "value": 1.0}),
        SecsMessage(6, 1, "ETCH-01", TS, {"chamber": "A", "param": "p", "value": float("inf")}),
        SecsMessage(9, 9, "ETCH-01", TS, {}),
        SecsMessage(6, 11, "ETCH-01", TS, {"ceid": 1002, "wafer_id": "X"}),  # end w/o start
    ]
    sink = MemorySink()
    res = ingest(bad, [], sink, TENANT_ID, equipment_ids())
    assert len(res.rejected) == 4 and not sink.topics["eqp.trace.raw"]


def test_decoder_pairs_start_end_into_track_event():
    d = Decoder(TENANT_ID, equipment_ids())
    start = {
        "ceid": 1001,
        "lot_id": "L1",
        "wafer_id": "W1",
        "step": "etch",
        "recipe_id": "R",
        "chamber": "B",
    }
    d.decode(SecsMessage(6, 11, "ETCH-01", TS, start))
    out = d.decode(
        SecsMessage(6, 11, "ETCH-01", TS.replace(minute=4), {"ceid": 1002, "wafer_id": "W1"})
    )
    tr = out[-1]
    assert tr.topic == "mes.track" and tr.chamber == "B" and tr.ts_out > tr.ts_in


def test_secom_loader(tmp_path):
    (tmp_path / "d").write_text("1 2 NaN\n4 5 6\n")
    (tmp_path / "l").write_text('-1 "19/07/2008 11:55:00"\n1 "20/07/2008 12:00:00"\n')
    x, y = load_secom(tmp_path / "d", tmp_path / "l")
    assert x.shape == (2, 3) and list(y) == [0, 1] and x.isna().sum().sum() == 1
    assert y.index[0].day == 19


def test_secom_length_mismatch(tmp_path):
    (tmp_path / "d").write_text("1 2\n")
    (tmp_path / "l").write_text('-1 "19/07/2008 11:55:00"\n1 "20/07/2008 12:00:00"\n')
    with pytest.raises(ValueError):
        load_secom(tmp_path / "d", tmp_path / "l")


def test_wm811k_refuses_pickle_unless_trusted(tmp_path):
    with pytest.raises(PermissionError):
        load_wm811k(tmp_path / "LSWMD.pkl")


# 3 rows written by Python 2.7 + pandas 0.19.2 (the LSWMD.pkl era), zlib + base64.
LEGACY_PKL = (
    "eNptU/tv0zAQTtqs67LCCoyN92M85vEIK4wxYBISICSwVqSBf6wiJ/XqijTtOQ6jEpXghxXtrx7nNEAzdpEd6+77"
    "7vKdLz9K4YDHbZ54YV8Jb0/xnnDfcs3fZSew135CaQRlwub8ntC8jSFwWjDDHF8PB1Bhc8aV8WCWzfgZoFpI2o21"
    "UDGPEvd11A+/7PCYd4RyYQ5zu6QF8+QPvBu3xTeReAFPhOvHYt9/bzwu1E5E5MFTIzhNmJNVXgjjtDcYTgr30kh3"
    "uVJ86PpKhP040SoNtQv1CcrFlFkUzlDrgNnBr104S6hNywc5oI0asQvnWOnjFrWojYBFQsvM/t5sNj8coWUbfaWD"
    "wxacJ2x+j3ejVInPyIMlNhv1ddO0ZplV9/meUDt8ABeEDpgTG/fFZjrehUvyP32Kxx3h7po9V3l5BFcIm0k0Vxqu"
    "Uos5iRYDuEZtc+oP4Doty0m+G6IFN2Vd/lO1kqmi5bFcxO+8RQrB2yaIz1iizk+buc47f3XSCkYtVMgqb4S5Sx0U"
    "+HcN36JWxk8bOX/1pD5lWaxjfDJdn23k/LWMv23q16lDq4ZZjy3L6uMyb4ELG2lzzMLso0LKexO9zliuHrJaacqO"
    "1b5fAFpTdgz4oAC0p0wHeJ+8BQ9lTeIoekQuFJiPJhOVdX6dyCW5LM0E5HfV4CN4zCrrXmPDa8CTEWzgKHMcAXgq"
    "51klMH9MApsteDaCLcKqvY7y0ZfA89D3g7SLEx77vptE3RAH9QU2r5y17yWrfOVRinm25UrK00QHaeD9BkayNFo="
)


def test_wm811k_reads_python2_era_pickle(tmp_path):
    pkl = tmp_path / "LSWMD.pkl"
    pkl.write_bytes(zlib.decompress(base64.b64decode(LEGACY_PKL)))
    maps, labels = load_wm811k(pkl, trusted=True)
    assert labels == ["Center", "none"]  # unlabelled row dropped
    assert [m.shape for m in maps] == [(3, 4), (3, 4)] and maps[0].max() == 2
