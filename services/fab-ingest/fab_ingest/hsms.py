"""Real SECS/GEM over HSMS (TCP) using `secsgem` (extra: `secs`; LGPL-2.1, imported as a library).

Wire conventions (a fab maps its own CEIDs/RPTIDs/TRIDs the same way, via these tables):
  S6F11 CEID 1001 ProcessStart  RPT 1001: [clock, lot_id, wafer_id, step, recipe_id, chamber]
  S6F11 CEID 1002 ProcessEnd    RPT 1002: [clock, wafer_id, chamber]
  S6F1  trace data   TRID -> param (TRACE_PARAMS), STIME = sample time, SV = [chamber, value]
`clock` is an ISO-8601 timestamp with offset, carried in the report because S6F11 has no time of its
own. Events with no timestamp or an unknown CEID/TRID are rejected (dead-lettered), not guessed.

`HsmsEquipment` is a simulator that speaks these messages over a real socket; `HsmsCollector` is the
host side (active connect, one session per tool) feeding `Ingestor`.
"""

import threading
import time
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

import secsgem.common
import secsgem.gem
import secsgem.hsms
import secsgem.secs

from fab_ingest.gem import CEID_PROCESS_END, CEID_PROCESS_START, SecsMessage
from fab_ingest.pipeline import Ingestor, Sink

TRACE_PARAMS = {1: "rf_power_W", 2: "pressure_mTorr"}
_TRID = {v: k for k, v in TRACE_PARAMS.items()}
_START_KEYS = ("lot_id", "wafer_id", "step", "recipe_id", "chamber")
_END_KEYS = ("wafer_id", "chamber")
_KEYS = {CEID_PROCESS_START: _START_KEYS, CEID_PROCESS_END: _END_KEYS}


def _settings(host: str, port: int, active: bool, device) -> secsgem.hsms.HsmsSettings:
    mode = secsgem.hsms.HsmsConnectMode.ACTIVE if active else secsgem.hsms.HsmsConnectMode.PASSIVE
    return secsgem.hsms.HsmsSettings(address=host, port=port, connect_mode=mode, device_type=device)


# ---- equipment side (simulator) -------------------------------------------------------------
class HsmsEquipment:
    def __init__(self, name: str, host: str = "127.0.0.1", port: int = 5000):
        self.name = name
        self._h = secsgem.gem.GemHandler(
            _settings(host, port, False, secsgem.common.DeviceType.EQUIPMENT)
        )

    def start(self, timeout: float = 10.0) -> None:
        self._h.enable()

    def wait_connected(self, timeout: float = 10.0) -> bool:
        return self._h.waitfor_communicating(timeout)

    def stop(self) -> None:
        """Stop the simulated tool BEFORE its host. secsgem 0.3.0's passive-side disable() hangs
        forever if the peer already disconnected (its listener thread dies without clearing a flag).
        Real tools are passive on their own side, so production code never calls this."""
        self._h.disable()

    def send(self, m: SecsMessage) -> None:
        h, sf = self._h, self._h.stream_function
        if (m.stream, m.function) == (6, 11):
            ceid = int(m.body["ceid"])
            if ceid not in _KEYS:
                raise ValueError(f"unsupported CEID {ceid}")
            keys = _KEYS[ceid]
            v = [m.ts.isoformat(), *[str(m.body[k]) for k in keys]]
            reply = h.send_and_waitfor_response(
                sf(6, 11)({"DATAID": 1, "CEID": ceid, "RPT": [{"RPTID": ceid, "V": v}]})
            )
            if reply is None or reply.header.function != 12:
                raise ConnectionError("no S6F12 acknowledge from host")
        elif (m.stream, m.function) == (6, 1):
            b = m.body
            if b["param"] not in _TRID:
                raise ValueError(f"no TRID for param {b['param']}")
            h.send_stream_function(
                sf(6, 1)(
                    {
                        "TRID": _TRID[b["param"]],
                        "SMPLN": 1,
                        "STIME": m.ts.isoformat(),
                        "SV": [b["chamber"], secsgem.secs.variables.F8(float(b["value"]))],
                    }
                )
            )
        else:
            raise ValueError(f"unsupported S{m.stream}F{m.function}")


# ---- host side ------------------------------------------------------------------------------
class HsmsCollector:
    def __init__(
        self,
        endpoints: dict[str, tuple[str, int]],
        tenant_id: UUID,
        equipment_ids: dict[str, UUID],
        sink: Sink,
    ):
        self.ingestor = Ingestor(tenant_id, equipment_ids, sink)
        self._handlers: dict[str, secsgem.gem.GemHandler] = {}
        self._count = 0
        self._count_lock = threading.Lock()
        for name, (host, port) in endpoints.items():
            h = secsgem.gem.GemHandler(_settings(host, port, True, secsgem.common.DeviceType.HOST))
            h.register_stream_function(6, 11, self._cb(name, self._on_s6f11))
            h.register_stream_function(6, 1, self._cb(name, self._on_s6f1))
            self._handlers[name] = h

    @property
    def received(self) -> int:
        return self._count

    def start(self, timeout: float = 15.0) -> None:
        for h in self._handlers.values():
            h.enable()
        for name, h in self._handlers.items():
            if not h.waitfor_communicating(timeout):
                raise ConnectionError(f"HSMS session to {name} did not reach COMMUNICATING")

    def stop(self) -> None:
        for h in self._handlers.values():
            h.disable()

    def wait_for(self, n: int, timeout: float = 15.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self._count >= n:
                return True
            time.sleep(0.01)
        return False

    def _cb(self, name: str, fn):
        def cb(handler, message):
            with self._count_lock:
                self._count += 1
            return fn(name, handler, message)

        return cb

    def _reject(self, name: str, sf: str, why: str) -> None:
        with self.ingestor._lock:
            self.ingestor.result.rejected.append((f"{sf}@{name}", why))

    def _on_s6f11(self, name, handler, message):
        reply = handler.stream_function(6, 12)(0)
        try:
            f = handler.settings.streams_functions.decode(message)
            ceid = int(f.CEID.get())
            rpt = f.RPT[0]
            vals = [str(x) for x in rpt.V.get()]
            keys = _KEYS[ceid]
            if len(vals) != len(keys) + 1:
                raise ValueError(f"report has {len(vals)} values, expected {len(keys) + 1}")
            body = {"ceid": ceid, **dict(zip(keys, vals[1:], strict=True))}
            ts = datetime.fromisoformat(vals[0])
        except (KeyError, ValueError, IndexError, TypeError) as e:
            self._reject(name, "S6F11", f"bad event report: {e}")
            return reply
        self.ingestor.feed(SecsMessage(6, 11, name, ts, body))
        return reply

    def _on_s6f1(self, name, handler, message):
        try:
            f = handler.settings.streams_functions.decode(message)
            param = TRACE_PARAMS[int(f.TRID.get())]
            chamber, value = f.SV.get()
            ts = datetime.fromisoformat(f.STIME.get())
            body = {"chamber": str(chamber), "param": param, "value": float(value)}
        except (KeyError, ValueError, TypeError) as e:
            self._reject(name, "S6F1", f"bad trace data: {e}")
            return None
        self.ingestor.feed(SecsMessage(6, 1, name, ts, body))
        return None


def replay(messages: Iterable[SecsMessage], equipment: dict[str, HsmsEquipment]) -> int:
    """Push simulated messages through each tool's own HSMS connection; returns count sent."""
    n = 0
    for m in messages:
        equipment[m.equipment].send(m)
        n += 1
    return n
