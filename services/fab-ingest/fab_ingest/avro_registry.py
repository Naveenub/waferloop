"""Avro + Apicurio for every Kafka topic (data/kafka_topics.yaml; replaces JSON-over-Kafka from P3).

Schemas are generated from the pydantic models in `events.py`, so they cannot drift from the validated records. UUIDs and 
timestamps stay ISO strings, exactly what `_emit` publishes today. Apicurio is used through its Confluent-compatible API 
(`/apis/ccompat/v7`); messages use the Confluent wire format (magic byte 0, 4-byte schema id, Avro binary). Subjects are 
`<topic>-value` and set to BACKWARD compatibility. All six topics have a model, including `agent.events` and `flow.events`; 
`AvroKafkaSink` is the only Kafka sink (the JSON `KafkaSink` is gone). Optional fields (`X | None`) become `["null", X]` 
unions with a null default. Needs the `avro` extra (fastavro) for encoding.
"""

from __future__ import annotations

import json
import struct
import urllib.request
from collections.abc import Callable
from io import BytesIO

from pydantic import BaseModel

from fab_ingest.events import (
    AgentEvent,
    EqpEvent,
    FlowEvent,
    Measurement,
    SensorSample,
    TrackEvent,
)

MODELS: dict[str, type[BaseModel]] = {
    "eqp.trace.raw": SensorSample,
    "eqp.events": EqpEvent,
    "mes.track": TrackEvent,
    "metrology.results": Measurement,
    "agent.events": AgentEvent,
    "flow.events": FlowEvent,
}
_NAMESPACE = {"agent.events": "io.waferloop.platform", "flow.events": "io.waferloop.platform"}
_SCALARS = {"string": "string", "integer": "long", "number": "double"}


def _avro_type(prop: dict):
    if "anyOf" in prop:  # only `X | None`; null first so the null default is legal
        rest = [p for p in prop["anyOf"] if p.get("type") != "null"]
        if len(rest) != 1 or len(rest) == len(prop["anyOf"]):
            raise ValueError(f"unsupported schema node {prop}")
        return ["null", _avro_type(rest[0])]
    if "type" not in prop:        
        raise ValueError(f"unsupported schema node {prop}")
    t = prop["type"]
    if t == "object":  # dict[str, str | int | float]
        return {"type": "map", "values": ["string", "long", "double"]}
    return _SCALARS[t]


def avro_schema(topic: str) -> dict:
    model = MODELS[topic]
    js = model.model_json_schema()
    fields = []
    for name, prop in js["properties"].items():
        f: dict = {"name": name, "type": _avro_type(prop)}
        if "default" in prop:
            f["default"] = prop["default"]
        fields.append(f)
    return {
        "type": "record",
        "name": model.__name__,
        "namespace": _NAMESPACE.get(topic, "io.waferloop.fab"),
        "fields": fields,
    }


Post = Callable[[str, dict, float], dict]


def _http(method: str):
    def call(url: str, body: dict, timeout: float) -> dict:
        req = urllib.request.Request(
            url,
            json.dumps(body).encode(),
            {"Content-Type": "application/vnd.schemaregistry.v1+json"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - operator-set URL
            return json.loads(r.read())

    return call


class ApicurioClient:
    def __init__(self, base_url: str, timeout: float = 5.0, post: Post | None = None,
                 put: Post | None = None):  # fmt: skip
        self._base = f"{base_url.rstrip('/')}/apis/ccompat/v7"
        self._timeout = timeout
        self._post, self._put = post or _http("POST"), put or _http("PUT")
        self._ids: dict[str, int] = {}

    def schema_id(self, topic: str) -> int:
        """Register (idempotent) and cache. An incompatible change makes the registry reject it."""
        if topic not in self._ids:
            subject = f"{topic}-value"
            self._put(
                f"{self._base}/config/{subject}", {"compatibility": "BACKWARD"}, self._timeout
            )
            r = self._post(
                f"{self._base}/subjects/{subject}/versions",
                {"schema": json.dumps(avro_schema(topic), sort_keys=True)},
                self._timeout,
            )
            self._ids[topic] = int(r["id"])
        return self._ids[topic]


def encode(topic: str, record: dict, schema_id: int) -> bytes:
    from fastavro import parse_schema, schemaless_writer

    buf = BytesIO()
    buf.write(struct.pack(">bI", 0, schema_id))
    schemaless_writer(buf, parse_schema(avro_schema(topic)), record)
    return buf.getvalue()


def decode(topic: str, payload: bytes) -> tuple[int, dict]:
    from fastavro import parse_schema, schemaless_reader

    magic, sid = struct.unpack(">bI", payload[:5])
    if magic != 0:
        raise ValueError("not Confluent wire format")
    return sid, schemaless_reader(BytesIO(payload[5:]), parse_schema(avro_schema(topic)))


class AvroKafkaSink:
    """The Kafka `Sink`. A record with no registered model is an error, never JSON.

    Delivery failures reported asynchronously by the broker are kept and raised by `flush()`, so
    an idempotent producer cannot lose a record without the caller finding out. `producer` is for
    tests; by default a confluent_kafka `Producer` is built.
    """

    def __init__(self, bootstrap: str, registry: ApicurioClient, producer=None):
        if producer is None:
            from confluent_kafka import Producer  # type: ignore[import-not-found]

            producer = Producer({"bootstrap.servers": bootstrap, "enable.idempotence": True})
        self._p = producer
        self._reg = registry
        self._errors: list[str] = []

    def _delivered(self, err, msg) -> None:
        if err is not None:
            self._errors.append(f"{msg.topic()}: {err}")        

    def publish(self, topic: str, record: dict) -> None:
        if topic not in MODELS:
            raise KeyError(f"no Avro schema for topic {topic}")
        self._p.produce(
            topic, encode(topic, record, self._reg.schema_id(topic)), on_delivery=self._delivered
        )

    def flush(self) -> None:
        remaining = self._p.flush()
        if self._errors:
            errs, self._errors = self._errors, []
            raise RuntimeError(f"{len(errs)} Kafka delivery failure(s): {errs[:3]}")
        if remaining:
            raise RuntimeError(f"{remaining} message(s) not delivered before flush returned")
