"""Typed fab records, one model per Kafka topic (data/kafka_topics.yaml).

Validation happens here so bad equipment data is rejected at the edge, not inside analytics.
"""

import math
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel


def _aware(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return ts


def _finite(v: float) -> float:
    if not math.isfinite(v):
        raise ValueError("value must be finite")
    return v


Ts = Annotated[datetime, AfterValidator(_aware)]
Finite = Annotated[float, AfterValidator(_finite)]

TOPICS = ("eqp.trace.raw", "eqp.events", "mes.track", "metrology.results")


class SensorSample(BaseModel):
    topic: str = "eqp.trace.raw"
    tenant_id: UUID
    equipment_id: UUID
    chamber: str
    param: str
    ts: Ts
    value: Finite


class EqpEvent(BaseModel):
    topic: str = "eqp.events"
    tenant_id: UUID
    equipment_id: UUID
    ts: Ts
    ceid: int
    name: str
    data: dict[str, str | int | float] = {}


class TrackEvent(BaseModel):
    """One wafer's visit to one step. `chamber` needs migration 0002."""

    topic: str = "mes.track"
    tenant_id: UUID
    equipment_id: UUID
    chamber: str
    lot_id: str
    wafer_id: str
    step: str
    recipe_id: str
    ts_in: Ts
    ts_out: Ts


class Measurement(BaseModel):
    topic: str = "metrology.results"
    tenant_id: UUID
    lot_id: str
    wafer_id: str
    step: str
    param: str
    site: int
    value: Finite
    unit: str
    ts: Ts
