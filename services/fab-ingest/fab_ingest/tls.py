"""TLS for HSMS without touching secsgem (which speaks plain TCP only).

HSMS-SS (SEMI E37) defines no TLS, so production tools are reached through a TLS tunnel. Both ends
are done here with stdlib `ssl`, mutual authentication, TLS >= 1.2, and certificate + hostname
verification always on:

  host side       secsgem --(127.0.0.1, plaintext)--> TlsEgress  ==TLS==>  tool / tool-side tunnel
  tool side (sim) TLS client ==TLS==> TlsIngress --(127.0.0.1, plaintext)--> secsgem (passive)

The plaintext hop never leaves loopback; both tunnel listeners that carry plaintext bind 127.0.0.1.
Real tools that cannot do TLS need a tunnel (e.g. stunnel) on the tool's network segment, not here.
"""

import logging
import socket
import ssl
import threading
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)
LOOPBACK = "127.0.0.1"


@dataclass(frozen=True)
class TlsConfig:
    ca_file: str  # CA that signed the PEER's certificate
    cert_file: str  # our certificate (mutual TLS: both sides present one)
    key_file: str
    server_hostname: str | None = None  # name to verify on the tool's cert; default: dialed host

    def client_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(self.ca_file)
        ctx.load_cert_chain(self.cert_file, self.key_file)
        return ctx

    def server_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.verify_mode = ssl.CERT_REQUIRED  # client certificate mandatory
        ctx.load_verify_locations(self.ca_file)
        ctx.load_cert_chain(self.cert_file, self.key_file)
        return ctx


def is_loopback(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


def _close(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass


def _relay(a: socket.socket, b: socket.socket) -> None:
    def pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            _close(src)
            _close(dst)

    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join(2)


class _Listener:
    def __init__(self, bind: tuple[str, int]):
        self._bind = bind
        self._srv: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conns: set[socket.socket] = set()
        self._lock = threading.Lock()
        self.port = 0
        self.last_error: str | None = None

    def start(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(self._bind)
        s.listen(4)
        s.settimeout(0.2)
        self._srv, self.port = s, s.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        if self._srv:
            _close(self._srv)
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            _close(c)
        if self._thread:
            self._thread.join(2)

    def _accept_loop(self) -> None:
        assert self._srv is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _track(self, s: socket.socket) -> None:
        with self._lock:
            self._conns.add(s)

    def _fail(self, what: str, exc: Exception) -> None:
        self.last_error = f"{what}: {exc}"
        log.warning("tls tunnel: %s", self.last_error)

    def _handle(self, conn: socket.socket) -> None:
        raise NotImplementedError


class TlsEgress(_Listener):
    """Host side: accepts plaintext on loopback, dials the tool over TLS, relays both ways."""

    def __init__(self, remote: tuple[str, int], cfg: TlsConfig, connect_timeout: float = 5.0):
        super().__init__((LOOPBACK, 0))
        self.remote, self.cfg, self._timeout = remote, cfg, connect_timeout
        self._ctx = cfg.client_context()

    def _handle(self, local: socket.socket) -> None:
        self._track(local)
        try:
            raw = socket.create_connection(self.remote, timeout=self._timeout)
            self._track(raw)
            tls = self._ctx.wrap_socket(
                raw, server_hostname=self.cfg.server_hostname or self.remote[0]
            )
            tls.settimeout(None)
            self._track(tls)
        except (OSError, ssl.SSLError) as e:
            self._fail(f"TLS to {self.remote[0]}:{self.remote[1]} failed", e)
            _close(local)
            return
        _relay(local, tls)


class TlsIngress(_Listener):
    """Tool side (simulator/tests): mutual TLS on `bind`, relayed to a loopback plaintext port."""

    def __init__(self, bind: tuple[str, int], target_port: int, cfg: TlsConfig):
        super().__init__(bind)
        self.target_port, self._ctx = target_port, cfg.server_context()

    def _handle(self, raw: socket.socket) -> None:
        self._track(raw)
        try:
            raw.settimeout(5.0)
            tls = self._ctx.wrap_socket(raw, server_side=True)
            tls.settimeout(None)
            self._track(tls)
        except (OSError, ssl.SSLError) as e:
            self._fail("inbound TLS handshake failed", e)
            _close(raw)
            return
        plain = None
        for _ in range(20):  # secsgem's passive listener may be re-opening between sessions
            try:
                plain = socket.create_connection((LOOPBACK, self.target_port), timeout=1.0)
                break
            except OSError:
                time.sleep(0.1)
        if plain is None:
            self._fail("target not listening", OSError(self.target_port))
            _close(tls)
            return
        plain.settimeout(None)
        self._track(plain)
        _relay(tls, plain)
