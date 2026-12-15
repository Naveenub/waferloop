"""Measure API p95 latency against the api_latency objective in infra/slo/slos.yaml (P7).

Two measurements of one run, both against the objective ("p95 < 500ms", read from slos.yaml):
  client:  wall-clock time per request as a caller sees it, nearest-rank p95 (overall, per route).
  server:  the delta of `wl_api_request_duration_seconds` on /metrics across the run (what
           Prometheus and the ApiLatencySloBreach alert see). 0.5 s is a bucket edge, so "at least
           95% of requests <= 0.5 s" is exact; the interpolated p95 is shown for information only.
Any non-2xx response, or fewer than --min-samples requests, means the objective is NOT met: a fast
error must not pass. Public routes by default; pass --path for others, WL_API_TOKEN for a Bearer.

Exit: 0 met, 1 ran and not met, 2 preflight failed (API unreachable, bad arguments, no objective).
  make api-p95 API_URL=http://localhost:8000     # then tick the P7 line in phase-7-checklist.md
Run it against the k3d deployment (not a laptop uvicorn) for the number that counts.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SLOS = Path(__file__).resolve().parents[2] / "infra" / "slo" / "slos.yaml"
METRIC = "wl_api_request_duration_seconds"
DEFAULT_PATHS = ["/healthz", "/v1/pdks", "/v1/checklists", "/v1/checklists/P7", "/v1/viewers"]
_OBJECTIVE = re.compile(r"p95\s*<\s*(\d+(?:\.\d+)?)\s*ms")
_BUCKET = re.compile(rf"^{METRIC}_bucket\{{(.*)\}}\s+([0-9.eE+-]+)$")


def objective_ms(slos: Path = SLOS) -> float:
    import yaml

    for s in yaml.safe_load(slos.read_text(encoding="utf-8"))["slos"]:
        if s["name"] == "api_latency":
            m = _OBJECTIVE.search(s["objective"])
            if m:
                return float(m[1])
    raise ValueError(f"no 'p95 < N ms' api_latency objective in {slos}")


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile, q in (0, 1]."""
    s = sorted(values)
    return s[max(0, math.ceil(q * len(s)) - 1)]


def _get(url: str, token: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (operator-given URL)
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def scrape_buckets(base: str, metrics_token: str, timeout: float) -> dict[float, float] | None:
    """Cumulative bucket counts over all label sets except /metrics; None if unreadable."""
    try:
        status, body = _get(base + "/metrics", metrics_token, timeout)
    except OSError:
        return None
    if status != 200:
        return None
    out: dict[float, float] = {}
    for line in body.decode("utf-8", "replace").splitlines():
        m = _BUCKET.match(line)
        if not m or 'route="/metrics"' in m[1]:
            continue
        le = re.search(r'le="([^"]+)"', m[1])
        if le:
            k = math.inf if le[1] == "+Inf" else float(le[1])
            out[k] = out.get(k, 0.0) + float(m[2])
    return out or None


def server_view(before: dict[float, float], after: dict[float, float], limit_s: float) -> dict:
    d = {k: after.get(k, 0.0) - before.get(k, 0.0) for k in after}
    total = d.get(math.inf, 0.0)
    if total <= 0:
        return {"count": 0, "met": False, "note": "no requests recorded in the run"}
    edges = sorted(k for k in d if k != math.inf)
    within = max((d[k] for k in edges if k <= limit_s + 1e-9), default=0.0)
    p95, prev_edge, prev_n = None, 0.0, 0.0
    for k in edges:  # histogram_quantile linear interpolation
        if d[k] >= 0.95 * total:
            span = d[k] - prev_n
            p95 = k if span <= 0 else prev_edge + (k - prev_edge) * (0.95 * total - prev_n) / span
            break
        prev_edge, prev_n = k, d[k]
    on_edge = any(abs(k - limit_s) < 1e-9 for k in edges)
    return {
        "count": int(total),
        "share_within_limit": within / total,
        "p95_interpolated_s": p95,
        "limit_is_bucket_edge": on_edge,
        "met": on_edge and within / total >= 0.95,
    }


def run_load(base: str, paths: list[str], n: int, workers: int, token: str, timeout: float) -> dict:
    lat: dict[str, list[float]] = {p: [] for p in paths}
    errors: list[str] = []
    lock, counter = threading.Lock(), iter(range(n))

    def work() -> None:
        while True:
            with lock:
                i = next(counter, None)
            if i is None:
                return
            p = paths[i % len(paths)]
            t0 = time.perf_counter()
            try:
                status, _ = _get(base + p, token, timeout)
                bad = None if 200 <= status < 300 else f"{p} -> HTTP {status}"
            except OSError as e:
                bad = f"{p} -> {type(e).__name__}"
            dt = time.perf_counter() - t0
            with lock:
                lat[p].append(dt)
                if bad:
                    errors.append(bad)

    ts = [threading.Thread(target=work) for _ in range(workers)]
    t0 = time.perf_counter()
    [t.start() for t in ts]
    [t.join() for t in ts]
    return {"lat": lat, "errors": errors, "elapsed_s": time.perf_counter() - t0}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default=os.environ.get("WL_API_URL", "http://localhost:8000"))
    ap.add_argument(
        "--path", action="append", help=f"route to hit, repeatable (default {DEFAULT_PATHS})"
    )
    ap.add_argument("--requests", type=int, default=1000)
    ap.add_argument("--warmup", type=int, default=50)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--min-samples", type=int, default=500, help="fewer requests = not met")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--objective-ms", type=float, help="override slos.yaml (tests only)")
    ap.add_argument("--out", default="api_p95.json")
    a = ap.parse_args(argv)

    base = a.base_url.rstrip("/")
    paths = a.path or DEFAULT_PATHS
    token, mtoken = os.environ.get("WL_API_TOKEN", ""), os.environ.get("WL_METRICS_TOKEN", "")
    try:
        limit_ms = a.objective_ms if a.objective_ms else objective_ms()
        if a.requests < 1 or a.concurrency < 1:
            raise ValueError("--requests and --concurrency must be >= 1")
        status, _ = _get(base + "/healthz", "", a.timeout)
        if status != 200:
            raise ValueError(f"{base}/healthz returned HTTP {status}")
    except (OSError, ValueError) as e:
        print(f"preflight failed: {e}", file=sys.stderr)
        return 2

    if a.warmup:
        run_load(base, paths, a.warmup, a.concurrency, token, a.timeout)  # connections, caches
    before = scrape_buckets(base, mtoken, a.timeout)
    res = run_load(base, paths, a.requests, a.concurrency, token, a.timeout)
    after = scrape_buckets(base, mtoken, a.timeout)

    allv = [v for vs in res["lat"].values() for v in vs]
    client_p95_ms = percentile(allv, 0.95) * 1000
    server = server_view(before, after, limit_ms / 1000) if before and after else None
    reasons = []
    if len(allv) < a.min_samples:
        reasons.append(f"only {len(allv)} samples (< {a.min_samples})")
    if res["errors"]:
        reasons.append(f"{len(res['errors'])} failed requests, e.g. {res['errors'][0]}")
    if client_p95_ms >= limit_ms:
        reasons.append(f"client p95 {client_p95_ms:.1f} ms >= {limit_ms:g} ms")
    if server is not None and not server["met"]:
        reasons.append("server histogram does not show 95% of requests within the limit")
    report = {
        "objective_ms": limit_ms,
        "base_url": base,
        "requests": len(allv),
        "concurrency": a.concurrency,
        "elapsed_s": round(res["elapsed_s"], 2),
        "client_p95_ms": round(client_p95_ms, 2),
        "client_p50_ms": round(percentile(allv, 0.5) * 1000, 2),
        "client_max_ms": round(max(allv) * 1000, 2),
        "per_route_p95_ms": {
            p: round(percentile(v, 0.95) * 1000, 2) for p, v in res["lat"].items() if v
        },
        "server": server if server is not None else "unavailable (/metrics unreadable)",
        "met": not reasons,
        "reasons": reasons,
    }
    Path(a.out).write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
