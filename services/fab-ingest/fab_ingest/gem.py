"""SECS/GEM message-level model and decoder.

Transport-independent: the decoder works on (stream, function, body). `fab_ingest.hsms` feeds it
from real HSMS connections (secsgem); `fab_ingest.sim` feeds it directly. Supported messages:
  S6F11  event report  -> EqpEvent (+ TrackEvent on CEID 1002 ProcessEnd)
  S6F1   trace data    -> SensorSample
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from fab_ingest.events import EqpEvent, SensorSample, TrackEvent

CEID_PROCESS_START = 1001
CEID_PROCESS_END = 1002
CEID_NAMES = {CEID_PROCESS_START: "ProcessStart", CEID_PROCESS_END: "ProcessEnd"}


@dataclass(frozen=True)
class SecsMessage:
    stream: int
    function: int
    equipment: str
    ts: datetime
    body: dict[str, Any] = field(default_factory=dict)


class Decoder:
    """Stateful: ProcessStart is remembered so ProcessEnd can emit a complete TrackEvent."""

    def __init__(self, tenant_id: UUID, equipment_ids: dict[str, UUID]):
        self.tenant_id = tenant_id
        self.equipment_ids = equipment_ids
        self._open: dict[tuple[str, str], SecsMessage] = {}

    def decode(self, msg: SecsMessage) -> list[EqpEvent | SensorSample | TrackEvent]:
        eid = self.equipment_ids.get(msg.equipment)
        if eid is None:
            raise KeyError(f"unknown equipment {msg.equipment}")
        kind = (msg.stream, msg.function)
        if kind == (6, 1):
            b = msg.body
            return [
                SensorSample(
                    tenant_id=self.tenant_id,
                    equipment_id=eid,
                    chamber=b["chamber"],
                    param=b["param"],
                    ts=msg.ts,
                    value=b["value"],
                )
            ]
        if kind == (6, 11):
            ceid = int(msg.body["ceid"])
            data = {k: v for k, v in msg.body.items() if k != "ceid"}
            out: list[EqpEvent | SensorSample | TrackEvent] = [
                EqpEvent(
                    tenant_id=self.tenant_id,
                    equipment_id=eid,
                    ts=msg.ts,
                    ceid=ceid,
                    name=CEID_NAMES.get(ceid, f"CEID{ceid}"),
                    data=data,
                )
            ]
            key = (msg.equipment, str(msg.body.get("wafer_id", "")))
            if ceid == CEID_PROCESS_START:
                self._open[key] = msg
            elif ceid == CEID_PROCESS_END:
                start = self._open.pop(key, None)
                if start is None:
                    raise ValueError(f"ProcessEnd without ProcessStart for {key}")
                b = start.body
                out.append(
                    TrackEvent(
                        tenant_id=self.tenant_id,
                        equipment_id=eid,
                        chamber=b["chamber"],
                        lot_id=b["lot_id"],
                        wafer_id=b["wafer_id"],
                        step=b["step"],
                        recipe_id=b["recipe_id"],
                        ts_in=start.ts,
                        ts_out=msg.ts,
                    )
                )
            return out
        raise ValueError(f"unsupported message S{msg.stream}F{msg.function}")
