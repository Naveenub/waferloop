import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tools.obs import measure_api_p95 as m


def _serve(delay: float = 0.0, status: int = 200):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            time.sleep(delay if self.path != "/healthz" else 0)
            code = 200 if self.path == "/healthz" else status
            self.send_response(code)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _run(base, tmp_path, *extra):
    out = tmp_path / "r.json"
    args = ["--base-url", base, "--requests", "60", "--min-samples", "50", "--warmup", "4",
            "--out", str(out), *extra]  # fmt: skip
    return m.main(args), out


def test_objective_comes_from_slos_yaml():
    assert m.objective_ms() == 500.0


def test_percentile_is_nearest_rank():
    assert m.percentile(list(range(1, 101)), 0.95) == 95
    assert m.percentile([7], 0.95) == 7


def test_fast_api_meets(tmp_path):
    srv, base = _serve()
    try:
        rc, out = _run(base, tmp_path, "--path", "/v1/pdks")
    finally:
        srv.shutdown()
    assert rc == 0 and json.loads(out.read_text())["met"] is True


def test_slow_api_does_not_meet(tmp_path):
    srv, base = _serve(delay=0.08)
    try:
        rc, out = _run(base, tmp_path, "--path", "/v1/pdks", "--objective-ms", "50")
    finally:
        srv.shutdown()
    assert rc == 1 and "client p95" in json.loads(out.read_text())["reasons"][0]


def test_fast_errors_do_not_pass(tmp_path):
    srv, base = _serve(status=500)
    try:
        rc, out = _run(base, tmp_path, "--path", "/v1/pdks")
    finally:
        srv.shutdown()
    assert rc == 1 and "failed requests" in " ".join(json.loads(out.read_text())["reasons"])


def test_too_few_samples_does_not_pass(tmp_path):
    srv, base = _serve()
    try:
        rc, _ = _run(base, tmp_path, "--min-samples", "5000")
    finally:
        srv.shutdown()
    assert rc == 1


def test_unreachable_is_a_preflight_failure(tmp_path):
    assert m.main(["--base-url", "http://127.0.0.1:9", "--out", str(tmp_path / "x.json")]) == 2


def test_server_view_uses_the_bucket_edge():
    inf = math.inf
    before = {0.1: 0, 0.5: 0, 1: 0, inf: 0}
    ok = {0.1: 90, 0.5: 96, 1: 100, inf: 100}
    bad = {0.1: 50, 0.5: 90, 1: 100, inf: 100}
    assert m.server_view(before, ok, 0.5)["met"] is True
    assert m.server_view(before, bad, 0.5)["met"] is False
    assert m.server_view(before, before, 0.5)["met"] is False
    # an objective that is not a bucket edge cannot be proven from the histogram
    assert m.server_view(before, ok, 0.3)["met"] is False


def test_scrape_ignores_the_metrics_route(monkeypatch):
    def line(le, route, n):
        return f'{m.METRIC}_bucket{{le="{le}",method="GET",route="{route}",status="200"}} {n}\n'

    body = (
        line("0.5", "/v1/pdks", 3.0) + line("+Inf", "/v1/pdks", 4.0) + line("0.5", "/metrics", 9.0)
    )
    monkeypatch.setattr(m, "_get", lambda *a: (200, body.encode()))
    assert m.scrape_buckets("http://x", "", 1) == {0.5: 3.0, math.inf: 4.0}


def test_bad_objective_file(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("slos:\n  - {name: api_latency, objective: fast}\n")
    with pytest.raises(ValueError):
        m.objective_ms(f)
