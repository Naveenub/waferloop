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
PLATFORM_TOPICS = ("agent.events", "flow.events")  # design/agent plane, not fab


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


class AgentEvent(BaseModel):
    """One step of an agent run (`agent_run` / `agent_step` / `tool_call` in schema_v0.sql).

    `kind` is the step kind (e.g. message, tool_call, approval, status). `tool`, `exit_code` and
    `duration_ms` are set only for tool calls; `status` only for status changes. `seq` orders the
    events of one run. Keep payloads out of here: `detail` holds short scalars, large content stays
    in the store and is referenced by `ref`.
    """

    topic: str = "agent.events"
    tenant_id: UUID
    agent_run_id: UUID
    workflow_id: str
    seq: int
    ts: Ts
    kind: str
    role: str | None = None
    tool: str | None = None
    status: str | None = None
    exit_code: int | None = None
    duration_ms: int | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: Finite | None = None
    ref: str | None = None
    detail: dict[str, str | int | float] = {}


class FlowEvent(BaseModel):
    """A flow or stage state change (`flow_run` / `stage_run` in schema_v0.sql).

    `stage` is None for a whole-flow event. `status` is the new status. `flow_run_id` carries no
    tenant of its own in Postgres, so the tenant is stamped here for isolation downstream.
    """

    topic: str = "flow.events"
    tenant_id: UUID
    flow_run_id: UUID
    flow: str
    stage: str | None = None
    status: str
    ts: Ts
    config_hash: str | None = None
    log_uri: str | None = None
    detail: dict[str, str | int | float] = {}
