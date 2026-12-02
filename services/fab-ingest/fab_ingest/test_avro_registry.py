import json
import uuid
from datetime import UTC, datetime

import pytest

from fab_ingest.avro_registry import MODELS, ApicurioClient, avro_schema, decode, encode
from fab_ingest.events import EqpEvent, Measurement, SensorSample, TrackEvent

fastavro = pytest.importorskip("fastavro")
T, E, NOW = uuid.uuid4(), uuid.uuid4(), datetime(2026, 1, 1, tzinfo=UTC)
SAMPLES = [
    SensorSample(tenant_id=T, equipment_id=E, chamber="C1", param="p", ts=NOW, value=1.5),
    EqpEvent(
        tenant_id=T, equipment_id=E, ts=NOW, ceid=7, name="x", data={"a": "s", "b": 2, "c": 0.5}
    ),
    TrackEvent(
        tenant_id=T,
        equipment_id=E,
        chamber="C1",
        lot_id="L",
        wafer_id="W",
        step="s",
        recipe_id="r",
        ts_in=NOW,
        ts_out=NOW,
    ),  # fmt: skip
    Measurement(
        tenant_id=T,
        lot_id="L",
        wafer_id="W",
        step="s",
        param="p",
        site=3,
        value=2.0,
        unit="nm",
        ts=NOW,
    ),  # fmt: skip
]


def test_every_model_has_a_valid_schema_and_roundtrips():
    assert {m.model_fields["topic"].default for m in MODELS.values()} == set(MODELS)
    for rec in SAMPLES:
        d = rec.model_dump(mode="json")
        fastavro.parse_schema(avro_schema(d["topic"]))
        sid, out = decode(d["topic"], encode(d["topic"], d, 42))
        assert sid == 42 and out == d


def test_schema_fields_follow_the_models():
    for topic, model in MODELS.items():
        assert [f["name"] for f in avro_schema(topic)["fields"]] == list(model.model_fields)


def test_wire_format_and_bad_record_rejected():
    d = SAMPLES[0].model_dump(mode="json")
    p = encode(d["topic"], d, 1)
    assert p[0] == 0 and int.from_bytes(p[1:5], "big") == 1
    with pytest.raises(ValueError):
        decode(d["topic"], b"\x01" + p[1:])
    with pytest.raises(Exception):  # noqa: B017 - fastavro raises on a wrong type
        encode(d["topic"], {**d, "value": "not a number"}, 1)


def test_registry_registers_once_per_topic_with_backward_compat():
    calls = []

    def post(url, body, t):
        calls.append(("POST", url, body))
        return {"id": 9}

    def put(url, body, t):
        calls.append(("PUT", url, body))
        return {}

    c = ApicurioClient("http://apicurio:8080/", post=post, put=put)
    assert c.schema_id("mes.track") == 9 and c.schema_id("mes.track") == 9
    assert [m for m, *_ in calls] == ["PUT", "POST"]
    assert calls[0][1].endswith("/apis/ccompat/v7/config/mes.track-value")
    assert calls[0][2] == {"compatibility": "BACKWARD"}
    assert json.loads(calls[1][2]["schema"])["name"] == "TrackEvent"
    with pytest.raises(KeyError):
        c.schema_id("agent.events")  # no model yet: never silently falls back to JSON
