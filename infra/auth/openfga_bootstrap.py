"""Idempotent OpenFGA bootstrap, run as a Job in wl-identity (infra/k3s/identity.yaml).

Ensures the store exists, loads `openfga-model.json` if the store's latest model differs, writes
the dev tuples that are missing, runs the fixture checks against the live server (a wrong answer
fails the Job), then publishes `store_id` and `model_id` to the ConfigMap `openfga-ids` so callers
can build `data.authz.OpenFga`. Standard library only.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

Request = Callable[[str, str, dict | None], dict]  # (method, path, body) -> decoded JSON
Publish = Callable[[dict[str, str]], None]

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def http_request(base: str, timeout: float = 10.0) -> Request:
    def call(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            f"{base.rstrip('/')}{path}",
            None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - operator URL
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}") from e

    return call


def wait_ready(request: Request, tries: int = 60, delay: float = 2.0) -> None:
    for _ in range(tries):
        try:
            if request("GET", "/healthz", None).get("status") == "SERVING":
                return
        except Exception:  # noqa: BLE001 - server still starting
            pass
        time.sleep(delay)
    raise RuntimeError("openfga did not become ready")


def ensure_store(request: Request, name: str) -> str:
    token = ""
    while True:
        page = request("GET", f"/stores?page_size=100&continuation_token={token}", None)
        for s in page.get("stores", []):
            if s.get("name") == name:
                return s["id"]
        token = page.get("continuation_token") or ""
        if not token:
            break
    return request("POST", "/stores", {"name": name})["id"]


def _direct(entries: list[dict] | None) -> list[tuple]:
    return sorted(
        (
            e.get("type"),
            e.get("relation") or "",
            e.get("wildcard") is not None,
            e.get("condition") or "",
        )
        for e in entries or []
    )


def model_shape(model: dict) -> dict:
    """Comparable form of a model: the server may add empty fields, so compare only what matters."""
    out: dict = {}
    for t in model.get("type_definitions", []):
        rels = t.get("relations") or {}
        meta = (t.get("metadata") or {}).get("relations") or {}
        out[t["type"]] = (
            {r: json.dumps(d, sort_keys=True) for r, d in rels.items()},
            {r: _direct((m or {}).get("directly_related_user_types")) for r, m in meta.items()},
        )
    return {"schema_version": model.get("schema_version"), "types": out}


def ensure_model(request: Request, store_id: str, model: dict) -> str:
    base = f"/stores/{store_id}/authorization-models"
    latest = request("GET", f"{base}?page_size=1", None).get("authorization_models") or []
    if latest and model_shape(latest[0]) == model_shape(model):
        return latest[0]["id"]
    return request("POST", base, model)["authorization_model_id"]


def _key(t: dict) -> tuple[str, str, str]:
    return t["user"], t["relation"], t["object"]


def ensure_tuples(request: Request, store_id: str, model_id: str, tuples: list[dict]) -> int:
    have: set[tuple[str, str, str]] = set()
    token = ""
    while True:
        page = request(
            "POST",
            f"/stores/{store_id}/read",
            {"page_size": 100, "continuation_token": token},
        )
        have |= {_key(t["key"]) for t in page.get("tuples", [])}
        token = page.get("continuation_token") or ""
        if not token:
            break
    missing = [t for t in tuples if _key(t) not in have]
    for i in range(0, len(missing), 100):  # OpenFGA accepts at most 100 writes per call
        request(
            "POST",
            f"/stores/{store_id}/write",
            {
                "writes": {"tuple_keys": missing[i : i + 100]},
                "authorization_model_id": model_id,
            },
        )
    return len(missing)


def run_checks(request: Request, store_id: str, model_id: str, checks: list[dict]) -> None:
    bad = []
    for c in checks:
        r = request(
            "POST",
            f"/stores/{store_id}/check",
            {
                "authorization_model_id": model_id,
                "tuple_key": {"user": c["user"], "relation": c["relation"], "object": c["object"]},
            },
        )
        if r.get("allowed") is not c["allowed"]:
            bad.append(f"{c['user']} {c['relation']} {c['object']}: want {c['allowed']}, got {r}")
    if bad:
        raise RuntimeError("model checks failed:\n" + "\n".join(bad))


def bootstrap(
    request: Request, store_name: str, model: dict, fixtures: dict, publish: Publish | None
) -> dict[str, str]:
    wait_ready(request)
    store_id = ensure_store(request, store_name)
    model_id = ensure_model(request, store_id, model)
    written = ensure_tuples(request, store_id, model_id, fixtures.get("tuples", []))
    run_checks(request, store_id, model_id, fixtures.get("checks", []))
    ids = {"store_id": store_id, "model_id": model_id}
    if publish:
        publish(ids)
    print(f"openfga ready: store={store_id} model={model_id} tuples_written={written}")
    return ids


def configmap_publisher(name: str) -> Publish:
    """Create or replace ConfigMap `name` in this pod's namespace through the Kubernetes API."""
    ns = (SA_DIR / "namespace").read_text().strip()
    token = (SA_DIR / "token").read_text().strip()
    ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))
    base = f"https://kubernetes.default.svc/api/v1/namespaces/{ns}/configmaps"

    def call(method: str, url: str, body: dict) -> None:
        req = urllib.request.Request(
            url,
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=10, context=ctx):  # noqa: S310
            pass

    def publish(data: dict[str, str]) -> None:
        body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name}, "data": data}
        try:
            call("POST", base, body)
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            call("PUT", f"{base}/{name}", body)

    return publish


def main() -> int:
    env = os.environ
    model = json.loads(Path(env.get("MODEL_PATH", "/config/openfga-model.json")).read_text())
    fixtures = json.loads(
        Path(env.get("TUPLES_PATH", "/config/openfga-dev-tuples.json")).read_text()
    )
    ids_cm = env.get("PUBLISH_CONFIGMAP", "openfga-ids")
    try:
        bootstrap(
            http_request(env.get("OPENFGA_URL", "http://openfga:8080")),
            env.get("OPENFGA_STORE_NAME", "waferloop"),
            model,
            fixtures,
            configmap_publisher(ids_cm) if ids_cm else None,
        )
    except Exception as e:  # noqa: BLE001
        print(f"bootstrap failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
