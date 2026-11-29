import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from rtl_fix.gateway import CostMeter, gateway_complete


class _H(BaseHTTPRequestHandler):
    seen: dict = {}
    cost: str | None = None

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        _H.seen = {
            "path": self.path,
            "auth": self.headers["Authorization"],
            "body": json.loads(self.rfile.read(n)),
        }
        out = json.dumps(
            {
                "choices": [{"message": {"content": "pong"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            }
        ).encode()
        self.send_response(200)
        if _H.cost is not None:
            self.send_header("x-litellm-response-cost", _H.cost)        
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_gateway_roundtrip():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = gateway_complete(f"http://127.0.0.1:{srv.server_port}", "k", model="m")
        assert c("ping") == "pong"
    finally:
        srv.shutdown()
    assert _H.seen["path"] == "/v1/chat/completions"
    assert _H.seen["auth"] == "Bearer k"
    assert _H.seen["body"]["model"] == "m"
    assert _H.seen["body"]["messages"][0]["content"] == "ping"


def _serve():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_meter_uses_cost_header(monkeypatch):
    monkeypatch.delenv("WL_PRICE_IN_PER_MTOK", raising=False)
    _H.cost = "0.0123"
    srv, meter = _serve(), CostMeter()
    try:
        c = gateway_complete(f"http://127.0.0.1:{srv.server_port}", "k", meter=meter)
        c("a"), c("b")
    finally:
        srv.shutdown()
        _H.cost = None
    assert meter.usd == 0.0246 and meter.calls == 2 and meter.unpriced_calls == 0
    assert (meter.tokens_in, meter.tokens_out) == (2000, 1000)


def test_meter_falls_back_to_token_prices_then_flags_unpriced(monkeypatch):
    srv, meter = _serve(), CostMeter()
    try:
        c = gateway_complete(f"http://127.0.0.1:{srv.server_port}", "k", meter=meter)
        monkeypatch.setenv("WL_PRICE_IN_PER_MTOK", "1.0")
        monkeypatch.setenv("WL_PRICE_OUT_PER_MTOK", "2.0")
        c("a")  # 1000*1 + 500*2 = 2000 per-million -> 0.002
        monkeypatch.delenv("WL_PRICE_IN_PER_MTOK")
        c("b")  # no header, no prices
    finally:
        srv.shutdown()
    assert abs(meter.usd - 0.002) < 1e-12
    assert meter.unpriced_calls == 1


def test_bad_cost_header_is_unpriced(monkeypatch):
    monkeypatch.delenv("WL_PRICE_IN_PER_MTOK", raising=False)
    meter = CostMeter()
    meter.record({"prompt_tokens": 1}, "not-a-number")
    meter.record({"prompt_tokens": 1}, "-1")
    assert meter.usd == 0.0 and meter.unpriced_calls == 2
