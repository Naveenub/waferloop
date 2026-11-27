import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from rtl_fix.gateway import gateway_complete


class _H(BaseHTTPRequestHandler):
    seen: dict = {}

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        _H.seen = {
            "path": self.path,
            "auth": self.headers["Authorization"],
            "body": json.loads(self.rfile.read(n)),
        }
        out = json.dumps({"choices": [{"message": {"content": "pong"}}]}).encode()
        self.send_response(200)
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
