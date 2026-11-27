"""Decode -> validate -> publish. Rejects are returned (dead-letter), never silently dropped."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ValidationError

from fab_ingest.events import Measurement
from fab_ingest.gem import Decoder, SecsMessage


class Sink(Protocol):
    def publish(self, topic: str, record: dict) -> None: ...


class MemorySink:
    def __init__(self) -> None:
        self.topics: dict[str, list[dict]] = defaultdict(list)

    def publish(self, topic: str, record: dict) -> None:
        self.topics[topic].append(record)


class KafkaSink:
    """JSON over Kafka for P3. Avro/Protobuf + Apicurio is the P5 target (kafka_topics.yaml)."""

    def __init__(self, bootstrap: str):
        from confluent_kafka import Producer  # type: ignore[import-not-found]

        self._p = Producer({"bootstrap.servers": bootstrap, "enable.idempotence": True})

    def publish(self, topic: str, record: dict) -> None:
        import json

        self._p.produce(topic, json.dumps(record).encode())

    def flush(self) -> None:
        self._p.flush()


@dataclass
class IngestResult:
    published: dict[str, int] = field(default_factory=dict)
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (what, reason)


def _emit(rec: BaseModel, sink: Sink, res: IngestResult) -> None:
    d = rec.model_dump(mode="json")
    sink.publish(d["topic"], d)
    res.published[d["topic"]] = res.published.get(d["topic"], 0) + 1


def ingest(
    messages: Iterable[SecsMessage],
    measurements: Iterable[Measurement],
    sink: Sink,
    tenant_id: UUID,
    equipment_ids: dict[str, UUID],
) -> IngestResult:
    dec, res = Decoder(tenant_id, equipment_ids), IngestResult()
    for m in messages:
        try:
            for rec in dec.decode(m):
                _emit(rec, sink, res)
        except (ValidationError, KeyError, ValueError) as e:
            res.rejected.append((f"S{m.stream}F{m.function}@{m.equipment}", str(e)[:200]))
    for meas in measurements:
        _emit(meas, sink, res)
    return res
