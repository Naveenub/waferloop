"""Independent HSMS-SS tool peer for tests: raw sockets, hand-written SEMI E37 framing and SECS-II
item coding, and NO `secsgem` import.

Why it exists: `HsmsEquipment` is built on the same library (secsgem) as the host-side collector, so
a library-wide misreading of E37/E5 would pass both ends unnoticed. This peer is a second, separate
reading of the standard. It is still not a vendor tool: see docs/phase-3-checklist.md.

It behaves like a strict tool and has switches for the quirks tools really have:

  u4_only         S2F33/S2F35/S2F37 IDs must be U4 on the wire, else DRACK/LRACK 2, ERACK 1
  s1f13_first     the tool opens with S1F13 and is not COMMUNICATING until the host answers S1F14
  gem_clock       the clock variable goes out as 16-digit GEM time (needs a [time] offset)
  tx_chunk        write the wire in pieces of N bytes (TCP gives no message boundaries)
  coalesce        hand two consecutive messages to TCP in one write
  linktest_every  the tool sends its own LINKTEST.req every N seconds and expects a response
  forget_setup    report definitions are lost on reconnect (tool power cycle)
"""

import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from fab_ingest.dictionary import CLOCK, DataDictionary

# SEMI E37 session types
DATA, SELECT_REQ, SELECT_RSP, LINKTEST_REQ, LINKTEST_RSP, SEPARATE = 0, 1, 2, 5, 6, 9

# SECS-II format codes (SEMI E5), already shifted left by 2
_L, _B, _BOOL, _A = 0o00 << 2, 0o10 << 2, 0o11 << 2, 0o20 << 2
_U1, _U2, _U4, _U8 = 0o51 << 2, 0o52 << 2, 0o54 << 2, 0o50 << 2
_I1, _I2, _I4, _I8 = 0o31 << 2, 0o32 << 2, 0o34 << 2, 0o30 << 2
_F4, _F8 = 0o44 << 2, 0o40 << 2
_UINT = {_U1: 1, _U2: 2, _U4: 4, _U8: 8}


@dataclass(frozen=True)
class U:
    """An unsigned integer of a given byte width, so the wire width is explicit."""

    value: int
    width: int = 4


@dataclass(frozen=True)
class Item:
    fmt: int
    value: object


def _head(fmt: int, n: int) -> bytes:
    nb = 1 if n < 256 else 2 if n < 65536 else 3
    return bytes([fmt | nb]) + n.to_bytes(nb, "big")


def enc(x) -> bytes:
    if isinstance(x, (list, tuple)):
        return _head(_L, len(x)) + b"".join(enc(i) for i in x)
    if isinstance(x, U):
        code = {1: _U1, 2: _U2, 4: _U4, 8: _U8}[x.width]
        return _head(code, x.width) + x.value.to_bytes(x.width, "big")
    if isinstance(x, bool):
        return _head(_BOOL, 1) + (b"\x01" if x else b"\x00")
    if isinstance(x, bytes):
        return _head(_B, len(x)) + x
    if isinstance(x, str):
        raw = x.encode("ascii")
        return _head(_A, len(raw)) + raw
    if isinstance(x, float):
        return _head(_F8, 8) + struct.pack(">d", x)
    raise TypeError(f"cannot encode {type(x)}")


def dec(buf: bytes, pos: int = 0):
    """Returns (value, new_pos); lists -> list, unsigned -> U, I* -> int, A -> str, B -> bytes."""
    fmt = buf[pos]
    nlb = fmt & 3
    if nlb == 0:
        raise ValueError("zero length-bytes")
    n = int.from_bytes(buf[pos + 1 : pos + 1 + nlb], "big")
    pos += 1 + nlb
    code = fmt & ~3
    if code == _L:
        out = []
        for _ in range(n):
            v, pos = dec(buf, pos)
            out.append(v)
        return out, pos
    raw = buf[pos : pos + n]
    if len(raw) != n:
        raise ValueError("truncated item")
    pos += n
    if code == _A:
        return raw.decode("ascii"), pos
    if code == _B:
        return bytes(raw), pos
    if code == _BOOL:
        return bool(raw[0]), pos
    if code in _UINT:
        w = _UINT[code]
        if n % w:
            raise ValueError("bad unsigned length")
        vals = [U(int.from_bytes(raw[i : i + w], "big"), w) for i in range(0, n, w)]
        return (vals[0] if len(vals) == 1 else vals), pos
    if code in (_I1, _I2, _I4, _I8):
        return int.from_bytes(raw, "big", signed=True), pos
    if code in (_F4, _F8):
        return struct.unpack(">f" if code == _F4 else ">d", raw)[0], pos
    raise ValueError(f"unknown format {fmt:#x}")


def _as_ids(v) -> list[U] | None:
    """A list of IDs, or None if any is not a U item."""
    items = v if isinstance(v, list) else [v]
    return items if all(isinstance(i, U) for i in items) else None


@dataclass
class Frame:
    session: int
    b2: int
    b3: int
    ptype: int
    stype: int
    system: int
    body: bytes = b""

    def wire(self) -> bytes:
        hdr = struct.pack(
            ">HBBBBI", self.session, self.b2, self.b3, self.ptype, self.stype, self.system
        )
        return struct.pack(">I", len(hdr) + len(self.body)) + hdr + self.body


@dataclass
class ToolPeer:
    dictionary: DataDictionary
    port: int = 0
    host: str = "127.0.0.1"
    session_id: int = 0
    u4_only: bool = False
    s1f13_first: bool = False
    gem_clock: bool = False
    tx_chunk: int = 0
    coalesce: bool = False
    linktest_every: float = 0.0
    forget_setup: bool = False
    log: list = field(default_factory=list)  # (direction, "S6F11" | "select" | ...)

    def __post_init__(self):
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((self.host, self.port))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._conn: socket.socket | None = None
        self._lock = threading.Lock()
        self._sys = 0
        self._stop = False
        self.selected = threading.Event()
        self.communicating = threading.Event()
        self.online = False
        self.reports: dict[int, list[int]] = {}
        self.links: dict[int, list[int]] = {}
        self.enabled: set[int] = set()
        self.acks: list[tuple[str, int]] = []
        self._replies: dict[int, tuple[Frame, object]] = {}
        self._cv = threading.Condition()
        self.linktest_rsp = 0
        self.connections = 0
        self._t = threading.Thread(target=self._serve, daemon=True)

    # -- lifecycle -----------------------------------------------------------------------------
    def start(self) -> "ToolPeer":
        self._t.start()
        return self

    def stop(self) -> None:
        self._stop = True
        self.drop()
        try:
            self._srv.close()
        except OSError:
            pass

    def drop(self) -> None:
        """Cut the TCP connection the way a power-cycled tool does."""
        with self._lock:
            c, self._conn = self._conn, None
        self.selected.clear()
        self.communicating.clear()
        if c:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()

    # -- framing -------------------------------------------------------------------------------
    def _next_sys(self) -> int:
        self._sys += 1
        return self._sys

    def _send(self, *frames: Frame) -> None:
        data = [f.wire() for f in frames]
        if self.coalesce and len(data) == 1:
            data = [data[0]]
        blob = b"".join(data) if self.coalesce else None
        with self._lock:
            c = self._conn
            if c is None:
                raise ConnectionError("no host connected")
            chunks = [blob] if blob is not None else data
            for part in chunks:
                if self.tx_chunk:
                    for i in range(0, len(part), self.tx_chunk):
                        c.sendall(part[i : i + self.tx_chunk])
                        time.sleep(0.001)
                else:
                    c.sendall(part)

    def _data(self, s: int, f: int, w: bool, body, system: int | None = None) -> Frame:
        raw = enc(body) if body is not None else b""
        return Frame(self.session_id, (0x80 if w else 0) | s, f, 0, DATA,
                     system if system is not None else self._next_sys(), raw)  # fmt: skip

    def _recv_exact(self, c: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            part = c.recv(n - len(buf))
            if not part:
                raise ConnectionError("peer closed")
            buf += part
        return buf

    def _read_frame(self, c: socket.socket) -> Frame:
        (ln,) = struct.unpack(">I", self._recv_exact(c, 4))
        if ln < 10:
            raise ConnectionError(f"bad HSMS length {ln}")
        raw = self._recv_exact(c, ln)
        s, b2, b3, pt, st, sysb = struct.unpack(">HBBBBI", raw[:10])
        return Frame(s, b2, b3, pt, st, sysb, raw[10:])

    # -- the tool's side of the conversation ---------------------------------------------------
    def _serve(self) -> None:
        while not self._stop:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            self.connections += 1
            with self._lock:
                self._conn = c
            if self.forget_setup:
                self.reports.clear(), self.links.clear(), self.enabled.clear()
            self.online = False
            lt = None
            if self.linktest_every:
                lt = threading.Thread(target=self._linktests, args=(c,), daemon=True)
                lt.start()
            try:
                while not self._stop:
                    self._on_frame(self._read_frame(c))
            except (ConnectionError, OSError, ValueError):
                pass
            finally:
                self.selected.clear()
                self.communicating.clear()
                with self._lock:
                    if self._conn is c:
                        self._conn = None
                try:
                    c.close()
                except OSError:
                    pass

    def _linktests(self, c) -> None:
        while not self._stop and self._conn is c:
            time.sleep(self.linktest_every)
            if self.selected.is_set():
                try:
                    self._send(Frame(0xFFFF, 0, 0, 0, LINKTEST_REQ, self._next_sys()))
                except (ConnectionError, OSError):
                    return

    def _on_frame(self, fr: Frame) -> None:
        if fr.stype == SELECT_REQ:
            self.log.append(("rx", "select"))
            self._send(Frame(fr.session, 0, 0, 0, SELECT_RSP, fr.system))
            self.selected.set()
            if self.s1f13_first:
                threading.Thread(target=self._establish, daemon=True).start()
            else:
                self.communicating.set()
        elif fr.stype == LINKTEST_REQ:
            self._send(Frame(0xFFFF, 0, 0, 0, LINKTEST_RSP, fr.system))
        elif fr.stype == LINKTEST_RSP:
            self.linktest_rsp += 1
        elif fr.stype == SEPARATE:
            raise ConnectionError("separate")
        elif fr.stype == DATA:
            self._on_data(fr)

    def _establish(self) -> None:
        reply = self.request(1, 13, [])
        if reply is not None and reply[0] == (1, 14):
            body = reply[1]
            if isinstance(body, list) and body and isinstance(body[0], (bytes, U)):
                ack = body[0][0] if isinstance(body[0], bytes) else body[0].value
                if ack == 0:
                    self.communicating.set()

    def request(self, s: int, f: int, body, timeout: float = 5.0):
        """Send a primary with the W-bit; returns ((s, f), decoded body) of the reply, or None."""
        sysb = self._next_sys()
        with self._cv:
            self._replies[sysb] = None  # type: ignore[assignment]
        self._send(self._data(s, f, True, body, sysb))
        end = time.monotonic() + timeout
        with self._cv:
            while self._replies.get(sysb) is None:
                left = end - time.monotonic()
                if left <= 0 or not self._cv.wait(left):
                    self._replies.pop(sysb, None)
                    return None
            return self._replies.pop(sysb)

    def _on_data(self, fr: Frame) -> None:
        s, f, w = fr.b2 & 0x7F, fr.b3, bool(fr.b2 & 0x80)
        body = dec(fr.body)[0] if fr.body else None
        self.log.append(("rx", f"S{s}F{f}"))
        with self._cv:
            if fr.system in self._replies and self._replies[fr.system] is None and f % 2 == 0:
                self._replies[fr.system] = ((s, f), body)
                self._cv.notify_all()
                return
        handler = {
            (1, 1): self._s1f1, (1, 13): self._s1f13, (1, 17): self._s1f17,
            (2, 33): self._s2f33, (2, 35): self._s2f35, (2, 37): self._s2f37,
        }.get((s, f))  # fmt: skip
        if handler is None:
            if w:  # E5: a function the tool does not know is answered with the abort S{s}F0
                self._send(self._data(s, 0, False, None, fr.system))
            return
        rep = handler(body)
        if w and rep is not None:
            self._send(self._data(s, f + 1, False, rep, fr.system))

    def _s1f1(self, _b):
        return ["T-OEM", "1.0"]

    def _s1f13(self, _b):
        self.communicating.set()
        return [b"\x00", ["T-OEM", "1.0"]]

    def _s1f17(self, _b):
        if self.online:
            self.acks.append(("S1F18", 2))
            return b"\x02"
        self.online = True
        self.acks.append(("S1F18", 0))
        return b"\x00"

    def _fmt_ok(self, *vals) -> bool:
        return (not self.u4_only) or all(i.width == 4 for v in vals for i in v)

    def _s2f33(self, body):
        dataid, data = body
        flat = [dataid]
        for r, vids in data:
            flat += [r] + (vids if isinstance(vids, list) else [vids])
        ids = _as_ids(flat)
        if ids is None or not self._fmt_ok(ids):
            self.acks.append(("S2F34", 2))
            return b"\x02"
        if not data:
            self.reports.clear(), self.links.clear(), self.enabled.clear()
        ack = 0
        for r, vids in data:
            vids = [v.value for v in (vids if isinstance(vids, list) else [vids])]
            if any(v not in self.dictionary.variables for v in vids):
                ack = 4
            elif r.value in self.reports and vids:
                ack = 3
        if ack == 0:
            for r, vids in data:
                vs = vids if isinstance(vids, list) else [vids]
                self.reports[r.value] = [v.value for v in vs]
        self.acks.append(("S2F34", ack))
        return bytes([ack])

    def _s2f35(self, body):
        dataid, data = body
        flat = [dataid]
        for c, rs in data:
            flat += [c] + (rs if isinstance(rs, list) else [rs])
        ids = _as_ids(flat)
        if ids is None or not self._fmt_ok(ids):
            self.acks.append(("S2F36", 2))
            return b"\x02"
        ack = 0
        for c, rs in data:
            rs = [r.value for r in (rs if isinstance(rs, list) else [rs])]
            if c.value not in self.dictionary.events:
                ack = 4
            elif any(r not in self.reports for r in rs):
                ack = 5
        if ack == 0:
            for c, rs in data:
                self.links[c.value] = [r.value for r in (rs if isinstance(rs, list) else [rs])]
        self.acks.append(("S2F36", ack))
        return bytes([ack])

    def _s2f37(self, body):
        ceed, ceids = body
        ids = _as_ids(ceids) if ceids != [] else []
        if ids is None or not self._fmt_ok(ids):
            self.acks.append(("S2F38", 1))
            return b"\x01"
        want = [c.value for c in ids] or list(self.dictionary.events)
        if any(c not in self.dictionary.events for c in want):
            self.acks.append(("S2F38", 1))
            return b"\x01"
        (self.enabled.update if ceed else self.enabled.difference_update)(want)
        self.acks.append(("S2F38", 0))
        return b"\x00"

    # -- tool-initiated data -------------------------------------------------------------------
    def _val(self, vid: int, fields: dict, ts: datetime):
        name = self.dictionary.variables[vid]
        if name == CLOCK:
            if not self.gem_clock:
                return ts.isoformat()
            return ts.strftime("%Y%m%d%H%M%S") + f"{ts.microsecond // 10000:02d}"
        v = fields[name]
        return v

    def event(self, ceid: int, fields: dict, ts: datetime, *, wait: float = 5.0) -> bool:
        """S6F11 with W-bit; True if the host answered S6F12 with ACKC6 0."""
        if ceid not in self.enabled:
            raise RuntimeError(f"CEID {ceid} not enabled by the host")
        idw = 4
        rpts = [[U(r, idw), [self._val(v, fields, ts) for v in self.reports[r]]]
                for r in self.links.get(ceid, [])]  # fmt: skip
        reply = self.request(6, 11, [U(1, idw), U(ceid, idw), rpts], timeout=wait)
        if reply is None or reply[0] != (6, 12):
            return False
        ack = reply[1]
        return (ack[0] if isinstance(ack, bytes) else ack.value) == 0 if ack is not None else False

    def trace(self, param: str, chamber: str, value: float, ts: datetime) -> None:
        trid = self.dictionary.trid(param)
        body = [U(trid, 4), U(1, 4), ts.isoformat(), [chamber, float(value)]]
        self._send(self._data(6, 1, False, body))

    def poke(self, s: int, f: int, body, *, wait: float = 3.0):
        """Any primary the tool wants to send (alarms, unknown streams); returns the reply."""
        return self.request(s, f, body, timeout=wait)
