import json
import uuid
from datetime import UTC, datetime

import pytest

from fab_ingest.avro_registry import (
    MODELS,
    ApicurioClient,
    AvroKafkaSink,
    avro_schema,
    decode,
    encode,
)
from fab_ingest.events import (
    AgentEvent,
    EqpEvent,
    FlowEvent,
    Measurement,
    SensorSample,
    TrackEvent,
)
from fab_ingest.pipeline import IngestResult, _emit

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
    AgentEvent(
        tenant_id=T,
        agent_run_id=E,
        workflow_id="design",
        seq=1,
        ts=NOW,
        kind="tool_call",
        role="assistant",
        tool="yosys",
        exit_code=0,
        duration_ms=120,
        tokens_in=10,
        cost_usd=0.002,
        detail={"n": 1, "s": "x", "f": 0.5},
    ),  # fmt: skip
    AgentEvent(tenant_id=T, agent_run_id=E, workflow_id="design", seq=2, ts=NOW, kind="status"),
    FlowEvent(tenant_id=T, flow_run_id=E, flow="rtl_to_gds", status="running", ts=NOW),
    FlowEvent(
        tenant_id=T,
        flow_run_id=E,
        flow="rtl_to_gds",
        stage="route",
        status="failed",
        ts=NOW,
        config_hash="abc",
        log_uri="s3://b/log",
        detail={"drc": 3},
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
        c.schema_id("no.such.topic")  # no model: never silently falls back to JSON


def test_every_kafka_topic_has_an_avro_model():
    from pathlib import Path

    import yaml

    cfg = yaml.safe_load((Path(__file__).parents[3] / "data" / "kafka_topics.yaml").read_text())
    assert set(cfg["topics"]) == set(MODELS)


def test_optional_fields_are_null_unions_and_missing_required_is_rejected():
    fields = {f["name"]: f for f in avro_schema("agent.events")["fields"]}
    assert fields["tool"]["type"] == ["null", "string"] and fields["tool"]["default"] is None
    assert fields["cost_usd"]["type"] == ["null", "double"]
    assert avro_schema("flow.events")["namespace"] == "io.waferloop.platform"
    d = SAMPLES[5].model_dump(mode="json")
    d.pop("kind")
    with pytest.raises(Exception):  # noqa: B017 - fastavro raises on a missing required field
        encode("agent.events", d, 1)


class FakeMsg:
    def topic(self):
        return "flow.events"


class FakeProducer:
    def __init__(self, fail=False, left=0):
        self.sent, self.fail, self.left = [], fail, left

    def produce(self, topic, value, on_delivery=None):
        self.sent.append((topic, value))
        if self.fail:
            on_delivery("broker down", FakeMsg())

    def flush(self):
        return self.left


def _sink(**kw):
    reg = ApicurioClient("http://r", post=lambda *a: {"id": 5}, put=lambda *a: {})
    prod = FakeProducer(**kw)
    return AvroKafkaSink("unused", reg, producer=prod), prod


def test_sink_publishes_avro_for_every_topic_via_emit():
    sink, prod = _sink()
    res = IngestResult()
    for rec in SAMPLES:
        _emit(rec, sink, res)
    sink.flush()
    assert len(prod.sent) == len(SAMPLES) and all(v[0] == 0 for _, v in prod.sent)
    assert {t for t, _ in prod.sent} == set(MODELS)
    topic, payload = prod.sent[-1]
    assert decode(topic, payload)[1] == SAMPLES[-1].model_dump(mode="json")


def test_sink_refuses_unknown_topic_and_surfaces_delivery_failures():
    sink, _ = _sink()
    with pytest.raises(KeyError):
        sink.publish("no.such.topic", {})
    sink, _ = _sink(fail=True)
    sink.publish("flow.events", SAMPLES[7].model_dump(mode="json"))
    with pytest.raises(RuntimeError, match="delivery failure"):
        sink.flush()
    sink, _ = _sink(left=2)
    with pytest.raises(RuntimeError, match="not delivered"):
        sink.flush()
