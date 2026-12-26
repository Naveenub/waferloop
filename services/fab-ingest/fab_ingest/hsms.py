"""Real SECS/GEM over HSMS (TCP) using `secsgem` (extra: `secs`; LGPL-2.1, imported as a library).

Licence: secsgem is only ever *imported* here, never vendored, copied or patched; see docs/legal/secsgem-lgpl.md and
`make licence-check`. Do not add `import secsgem` anywhere else.

Wire layout comes from a per-tool `DataDictionary` (fab_ingest.dictionary), not from constants.
The default dictionary is the demo convention:
  S6F11 CEID 1001 ProcessStart  RPT 1001: [clock, lot_id, wafer_id, step, recipe_id, chamber]
  S6F11 CEID 1002 ProcessEnd    RPT 1002: [clock, wafer_id, chamber]
  S6F1  trace data   TRID -> param, STIME = sample time, SV = [chamber, value]
`clock` is an ISO-8601 timestamp with offset, carried in the report because S6F11 has no time of its own. GEM's 12/16-digit
clock formats are read too (see `DataDictionary.parse_time`). With `request_online=True` the host sends S1F17 before report
setup. Events with no timestamp or an unknown CEID/RPTID/TRID are rejected (dead-lettered), not guessed.

Report setup: with `setup_reports=True` the host configures each tool itself (S2F33 define report, S2F35 link event report,
S2F37 enable event) from the dictionary and requires a zero ACK for each, so the tool, not a convention, decides what it
sends. Report decoding is by RPTID, in dictionary order. DATAID/VID/CEID/RPTID are sent as secsgem's smallest unsigned
integer type; for a tool that demands fixed-width IDs pass `u4_ids=True` (all four go out as U4). Checked on the wire
format and against `hsms_peer.ToolPeer` (an independent E37/E5 implementation), not yet against a real tool.

Reconnect: when a tool drops (power cycle, network), secsgem 0.3.0 reconnects at the HSMS layer but its GEM state machine
then raises and the host never redoes S1F17/S2F33/S2F35/S2F37, so a tool that forgot the host's reports stays silent
forever. The collector therefore replaces the dropped session with a fresh one and repeats online request and report setup
(`reconnect=True`, backoff `reconnect_delay` .. `reconnect_max_delay`); `reconnects` counts them, `last_error` says why
a try failed.

Transport: plain HSMS is accepted only on loopback. For anything else pass a `TlsConfig` (mutual TLS, see fab_ingest.tls)
or explicitly set `allow_insecure=True`.

`HsmsEquipment` is a simulator that speaks these messages over a real socket; `HsmsCollector` is the host side (active
connect, one session per tool) feeding `Ingestor`.
"""

import queue
import socket
import threading
import time
from collections.abc import Iterable
from typing import Any
from uuid import UUID

import secsgem.common
import secsgem.gem
import secsgem.hsms
import secsgem.secs

from fab_ingest.dictionary import CLOCK, DataDictionary
from fab_ingest.gem import SecsMessage
from fab_ingest.pipeline import Ingestor, Sink
from fab_ingest.tls import LOOPBACK, TlsConfig, TlsEgress, TlsIngress, is_loopback

DRACK_OK = LRACK_OK = ERACK_OK = 0
# Seconds without COMMUNICATING before the host opens a fresh session: doubles from the first value up to the second.
SELECT_RETRY_FIRST, SELECT_RETRY_MAX = 1.0, 3.0


def _settings(host: str, port: int, active: bool, device) -> secsgem.hsms.HsmsSettings:
    mode = secsgem.hsms.HsmsConnectMode.ACTIVE if active else secsgem.hsms.HsmsConnectMode.PASSIVE
    return secsgem.hsms.HsmsSettings(address=host, port=port, connect_mode=mode, device_type=device)


def _free_loopback_port() -> int:
    with socket.socket() as s:
        s.bind((LOOPBACK, 0))
        return s.getsockname()[1]


# ---- equipment side (simulator) -------------------------------------------------------------
class HsmsEquipment:
    """Simulated tool. With `strict_reports=True` it behaves like a real tool: an event is sent only if the host defined
    its report (S2F33), linked it (S2F35) and enabled it (S2F37)."""

    def __init__(
        self,
        name: str,
        host: str = "127.0.0.1",
        port: int = 5000,
        *,
        dictionary: DataDictionary | None = None,
        tls: TlsConfig | None = None,
        strict_reports: bool = False,
    ):
        self.name = name
        self.dictionary = dictionary or DataDictionary.default()
        self.strict_reports = strict_reports
        self._reports: dict[int, tuple[int, ...]] = {}  # RPTID -> VIDs
        self._links: dict[int, list[int]] = {}  # CEID -> RPTIDs
        self._enabled: set[int] = set()
        self._ingress: TlsIngress | None = None
        inner_host, inner_port = host, port
        if tls is not None:  # secsgem listens on loopback; the TLS front door takes host:port
            inner_host, inner_port = LOOPBACK, _free_loopback_port()
            self._ingress = TlsIngress((host, port), inner_port, tls)
        self._h = secsgem.gem.GemHandler(
            _settings(inner_host, inner_port, False, secsgem.common.DeviceType.EQUIPMENT)
        )
        for f, fn in ((33, self._on_s2f33), (35, self._on_s2f35), (37, self._on_s2f37)):
            self._h.register_stream_function(2, f, fn)

    def start(self, timeout: float = 10.0) -> None:
        if self._ingress:
            self._ingress.start()
        self._h.enable()

    def wait_connected(self, timeout: float = 10.0) -> bool:
        return self._h.waitfor_communicating(timeout)

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the simulated tool BEFORE its host. secsgem 0.3.0's passive-side disable() hangs forever if the peer
        already disconnected *or never connected* (its listener thread dies without clearing a flag), so it runs in a
        daemon thread and is abandoned after `timeout`. Real tools are passive on their own side, so production code never
        calls this."""
        t = threading.Thread(target=self._h.disable, daemon=True)
        t.start()
        t.join(timeout)
        if self._ingress:
            self._ingress.stop()

    # -- host-driven report setup (what a real tool answers) ------------------------------------
    def _on_s2f33(self, handler, message):
        f = handler.settings.streams_functions.decode(message)
        data = [(int(r.RPTID.get()), tuple(int(v) for v in r.VID.get())) for r in f.DATA]
        ack = DRACK_OK
        for rptid, vids in data:
            if rptid in self._reports and vids:
                ack = int(secsgem.secs.data_items.DRACK.RPTID_REDEFINED)
            elif any(v not in self.dictionary.variables for v in vids):
                ack = int(secsgem.secs.data_items.DRACK.VID_UNKNOWN)
        if ack == DRACK_OK:
            if not data:  # empty list deletes every report and link
                self._reports.clear()
                self._links.clear()
                self._enabled.clear()
            for rptid, vids in data:
                if vids:
                    self._reports[rptid] = vids
                else:
                    self._reports.pop(rptid, None)
                    for rl in self._links.values():
                        if rptid in rl:
                            rl.remove(rptid)
        return handler.stream_function(2, 34)(ack)

    def _on_s2f35(self, handler, message):
        f = handler.settings.streams_functions.decode(message)
        links = [(int(e.CEID.get()), [int(r) for r in e.RPTID.get()]) for e in f.DATA]
        ack = LRACK_OK
        for ceid, rptids in links:
            if ceid not in self.dictionary.events:
                ack = int(secsgem.secs.data_items.LRACK.CEID_UNKNOWN)
            elif any(r not in self._reports for r in rptids):
                ack = int(secsgem.secs.data_items.LRACK.RPTID_UNKNOWN)
            elif any(r in self._links.get(ceid, []) for r in rptids):
                ack = int(secsgem.secs.data_items.LRACK.CEID_LINKED)
        if ack == LRACK_OK:
            for ceid, rptids in links:
                if rptids:
                    self._links.setdefault(ceid, []).extend(rptids)
                else:
                    self._links.pop(ceid, None)
        return handler.stream_function(2, 36)(ack)

    def _on_s2f37(self, handler, message):
        f = handler.settings.streams_functions.decode(message)
        ceids = [int(c) for c in f.CEID.get()] or list(self.dictionary.events)
        if any(c not in self.dictionary.events for c in ceids):
            return handler.stream_function(2, 38)(int(secsgem.secs.data_items.ERACK.CEID_UNKNOWN))
        if f.CEED.get():
            self._enabled.update(ceids)
        else:
            self._enabled.difference_update(ceids)
        return handler.stream_function(2, 38)(ERACK_OK)

    # -- data -----------------------------------------------------------------------------------
    def _value(self, vid: int, m: SecsMessage) -> str:
        name = self.dictionary.variables[vid]
        return m.ts.isoformat() if name == CLOCK else str(m.body[name])

    def _rpts(self, ceid: int, m: SecsMessage) -> list[dict]:
        ev = self.dictionary.events[ceid]
        if not self.strict_reports:
            return [{"RPTID": ev.rptid, "V": [self._value(v, m) for v in ev.vids]}]
        if ceid not in self._enabled:
            raise RuntimeError(f"CEID {ceid} not enabled by the host (S2F37)")
        return [
            {"RPTID": r, "V": [self._value(v, m) for v in self._reports[r]]}
            for r in self._links.get(ceid, [])
        ]

    def send(self, m: SecsMessage) -> None:
        h, sf = self._h, self._h.stream_function
        if (m.stream, m.function) == (6, 11):
            ceid = int(m.body["ceid"])
            if ceid not in self.dictionary.events:
                raise ValueError(f"unsupported CEID {ceid}")
            reply = h.send_and_waitfor_response(
                sf(6, 11)({"DATAID": 1, "CEID": ceid, "RPT": self._rpts(ceid, m)})
            )
            if reply is None or reply.header.function != 12:
                raise ConnectionError("no S6F12 acknowledge from host")
        elif (m.stream, m.function) == (6, 1):
            b = m.body
            try:
                trid = self.dictionary.trid(b["param"])
            except KeyError:
                raise ValueError(f"no TRID for param {b['param']}") from None
            h.send_stream_function(
                sf(6, 1)(
                    {
                        "TRID": trid,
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
        *,
        dictionaries: dict[str, DataDictionary] | None = None,
        default_dictionary: DataDictionary | None = None,
        tls: TlsConfig | None = None,
        allow_insecure: bool = False,
        setup_reports: bool = False,
        u4_ids: bool = False,
        request_online: bool = False,
        reconnect: bool = True,
        reconnect_delay: float = 1.0,
        reconnect_max_delay: float = 30.0,
    ):
        if tls is None and not allow_insecure:
            remote = [n for n, (host, _) in endpoints.items() if not is_loopback(host)]
            if remote:
                raise ValueError(
                    f"plaintext HSMS to non-loopback tool(s) {remote}: pass tls=TlsConfig(...) "
                    "or allow_insecure=True (not for production)"
                )
        self.ingestor = Ingestor(tenant_id, equipment_ids, sink)
        self._dicts = dictionaries or {}
        self._default = default_dictionary or DataDictionary.default()
        self._setup_reports = setup_reports
        self._u4_ids = u4_ids
        self._request_online = request_online
        self._endpoints, self._tls = dict(endpoints), tls
        self._handlers: dict[str, secsgem.gem.GemHandler] = {}
        self._tunnels: dict[str, TlsEgress] = {}
        self._dial: dict[str, tuple[str, int]] = {}
        self._reconnect = reconnect
        self._delay, self._max_delay = reconnect_delay, reconnect_max_delay
        self._stopping = threading.Event()
        self._lost: queue.Queue = queue.Queue()
        self._supervisor: threading.Thread | None = None
        self.reconnects: dict[str, int] = {n: 0 for n in endpoints}
        self.last_error: dict[str, str] = {}
        self._count = 0
        self._count_lock = threading.Lock()

    def dictionary(self, name: str) -> DataDictionary:
        return self._dicts.get(name, self._default)

    @property
    def received(self) -> int:
        return self._count

    def _open(self, name: str) -> "secsgem.gem.GemHandler":
        host, port = self._dial[name]
        h = secsgem.gem.GemHandler(_settings(host, port, True, secsgem.common.DeviceType.HOST))
        h.register_stream_function(6, 11, self._cb(name, self._on_s6f11))
        h.register_stream_function(6, 1, self._cb(name, self._on_s6f1))
        h.protocol.events.disconnected += lambda _d, n=name, hh=h: self._on_lost(n, hh)
        self._handlers[name] = h
        return h

    def _on_lost(self, name: str, h) -> None:
        if not self._stopping.is_set() and self._handlers.get(name) is h:
            self._lost.put((name, h))

    def _wait_session(self, name: str, h, timeout: float):
        """Wait for COMMUNICATING, replacing a session that stalls; returns the handler that got there.

        secsgem 0.3.0 can process a Select.req before the passive side has marked itself connected: it answers, then
        fails to enter SELECTED, rejects our S1F13 and only retries after T3 (45 s). A new connection clears that.
        It can happen several times in a row on a loaded machine, so the first retries come early."""
        end = time.monotonic() + timeout
        wait = SELECT_RETRY_FIRST
        while not h.waitfor_communicating(min(wait, max(end - time.monotonic(), 0))):
            if time.monotonic() >= end or self._stopping.is_set():
                why = self._tunnels[name].last_error if name in self._tunnels else None
                raise ConnectionError(
                    f"HSMS session to {name} did not reach COMMUNICATING"
                    + (f" ({why})" if why else "")
                )
            self._disable(h)
            h = self._open(name)
            h.enable()
            wait = min(wait * 2, SELECT_RETRY_MAX)
        return h

    def _bring_up(self, name: str, h, timeout: float) -> None:
        h = self._wait_session(name, h, timeout)
        if self._request_online:
            self._go_online(name, h)
        if self._setup_reports:
            self._configure_reports(name, h)

    def start(self, timeout: float = 15.0) -> None:
        for name, (host, port) in self._endpoints.items():
            if self._tls is not None:  # secsgem dials a loopback tunnel; the tunnel dials the tool
                tun = self._tunnels[name] = TlsEgress((host, port), self._tls)
                host, port = LOOPBACK, tun.start()
            self._dial[name] = (host, port)
            self._open(name)
        for h in self._handlers.values():
            h.enable()
        for name, h in list(self._handlers.items()):
            self._bring_up(name, h, timeout)
        if self._reconnect and self._supervisor is None:
            self._supervisor = threading.Thread(target=self._supervise, daemon=True)
            self._supervisor.start()

    @staticmethod
    def _disable(h, timeout: float = 2.0) -> None:
        """secsgem's disable() can hang on a dead peer; give it `timeout` and move on."""
        t = threading.Thread(target=h.disable, daemon=True)
        t.start()
        t.join(timeout)

    def _supervise(self) -> None:
        """Replace a dropped session with a fresh one and redo online request and report setup."""
        while not self._stopping.is_set():
            try:
                name, old = self._lost.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._handlers.get(name) is not old:
                continue
            delay = self._delay
            while not self._stopping.is_set():
                self._disable(old)
                h = self._open(name)
                try:
                    h.enable()
                    self._bring_up(name, h, 10.0)
                except (ConnectionError, OSError) as e:
                    self.last_error[name] = str(e)[:200]
                    old = self._handlers[name]  # _bring_up may have replaced h
                    if self._stopping.wait(delay):
                        return
                    delay = min(delay * 2, self._max_delay)
                    continue
                self.last_error.pop(name, None)
                self.reconnects[name] += 1
                break

    def stop(self) -> None:
        self._stopping.set()
        # join first, or a reconnect in flight can open a session after the loop below
        if self._supervisor is not None:
            self._supervisor.join(timeout=15.0)
        for h in self._handlers.values():
            self._disable(h)
        for t in self._tunnels.values():
            t.stop()

    def _setup_messages(self, name: str, h) -> list[tuple[str, Any]]:
        d, sf = self.dictionary(name), h.stream_function
        evs = list(d.events.values())
        i = secsgem.secs.variables.U4 if self._u4_ids else int
        return [
            ("S2F33 clear", sf(2, 33)({"DATAID": i(1), "DATA": []})),
            (
                "S2F33 define",
                sf(2, 33)(
                    {
                        "DATAID": i(1),
                        "DATA": [{"RPTID": i(e.rptid), "VID": [i(v) for v in e.vids]} for e in evs],
                    }
                ),
            ),
            (
                "S2F35 link",
                sf(2, 35)(
                    {
                        "DATAID": i(1),
                        "DATA": [{"CEID": i(e.ceid), "RPTID": [i(e.rptid)]} for e in evs],
                    }
                ),
            ),
            ("S2F37 enable", sf(2, 37)({"CEED": True, "CEID": [i(e.ceid) for e in evs]})),
        ]

    def setup_wire(self, name: str) -> dict[str, bytes]:
        """Encoded S2F33/S2F35/S2F37 the host sends to `name`, by label; opens no connection."""
        h = secsgem.gem.GemHandler(
            _settings(LOOPBACK, _free_loopback_port(), True, secsgem.common.DeviceType.HOST)
        )
        return {label: m.encode() for label, m in self._setup_messages(name, h)}

    def _go_online(self, name: str, h) -> None:
        """S1F17; ONLACK 0 (accepted) or 2 (already online)."""
        reply = h.send_and_waitfor_response(h.stream_function(1, 17)())
        if reply is None or reply.header.function != 18:
            raise ConnectionError(f"{name}: no S1F18 reply to S1F17")
        ack = int(h.settings.streams_functions.decode(reply).get())
        if ack not in (0, 2):
            raise ConnectionError(f"{name}: S1F17 refused, ONLACK={ack}")

    def _configure_reports(self, name: str, h) -> None:
        """S2F33 (clear, then define) -> S2F35 link -> S2F37 enable; any non-zero ACK is fatal."""
        for label, msg in self._setup_messages(name, h):
            reply = h.send_and_waitfor_response(msg)
            if reply is None:
                raise ConnectionError(f"{name}: no reply to {label}")
            ack = int(h.settings.streams_functions.decode(reply).get())
            if ack != 0:
                raise ConnectionError(f"{name}: {label} refused, ACK={ack}")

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
        d = self.dictionary(name)
        try:
            f = handler.settings.streams_functions.decode(message)
            ceid = int(f.CEID.get())
            ev = d.events[ceid]
            rpt = next((r for r in f.RPT if int(r.RPTID.get()) == ev.rptid), None)
            if rpt is None:
                raise ValueError(f"CEID {ceid} carries no report {ev.rptid}")
            vals = [str(x) for x in rpt.V.get()]
            names = d.fields(ceid)
            if len(vals) != len(names):
                raise ValueError(f"report has {len(vals)} values, expected {len(names)}")
            fields = dict(zip(names, vals, strict=True))
            ts = d.parse_time(fields.pop(CLOCK))
            body = {"ceid": ceid, "role": ev.role, "event_name": ev.name, **fields}
        except (KeyError, ValueError, IndexError, TypeError) as e:
            self._reject(name, "S6F11", f"bad event report: {e!r}"[:200])
            return reply
        self.ingestor.feed(SecsMessage(6, 11, name, ts, body))
        return reply

    def _on_s6f1(self, name, handler, message):
        d = self.dictionary(name)
        try:
            f = handler.settings.streams_functions.decode(message)
            param = d.trace[int(f.TRID.get())]
            chamber, value = f.SV.get()
            ts = d.parse_time(f.STIME.get())
            body = {"chamber": str(chamber), "param": param, "value": float(value)}
        except (KeyError, ValueError, TypeError) as e:
            self._reject(name, "S6F1", f"bad trace data: {e!r}"[:200])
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
