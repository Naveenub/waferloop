"""Avro + Apicurio for the fab topics (data/kafka_topics.yaml; replaces JSON-over-Kafka from P3).

Schemas are generated from the pydantic models in `events.py`, so they cannot drift from the
validated records. UUIDs and timestamps stay ISO strings, exactly what `_emit` publishes today.
Apicurio is used through its Confluent-compatible API (`/apis/ccompat/v7`); messages use the
Confluent wire format (magic byte 0, 4-byte schema id, Avro binary). Subjects are `<topic>-value`
and set to BACKWARD compatibility. `agent.events` and `flow.events` have no record models yet.
Needs the `avro` extra (fastavro) for encoding.
"""

from __future__ import annotations

import json
import struct
import urllib.request
from collections.abc import Callable
from io import BytesIO

from pydantic import BaseModel

from fab_ingest.events import EqpEvent, Measurement, SensorSample, TrackEvent

MODELS: dict[str, type[BaseModel]] = {
    "eqp.trace.raw": SensorSample,
    "eqp.events": EqpEvent,
    "mes.track": TrackEvent,
    "metrology.results": Measurement,
}
_SCALARS = {"string": "string", "integer": "long", "number": "double"}


def _avro_type(prop: dict):
    if "anyOf" in prop or "type" not in prop:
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
        "namespace": "io.waferloop.fab",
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
    """Drop-in for `KafkaSink`. A record with no registered model is an error, never JSON."""

    def __init__(self, bootstrap: str, registry: ApicurioClient):
        from confluent_kafka import Producer  # type: ignore[import-not-found]

        self._p = Producer({"bootstrap.servers": bootstrap, "enable.idempotence": True})
        self._reg = registry

    def publish(self, topic: str, record: dict) -> None:
        if topic not in MODELS:
            raise KeyError(f"no Avro schema for topic {topic}")
        self._p.produce(topic, encode(topic, record, self._reg.schema_id(topic)))

    def flush(self) -> None:
        self._p.flush()
