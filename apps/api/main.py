"""FastAPI gateway (P7): read-only status API plus the static web UI in apps/web.

Serves repo metadata only (PDKs, phase checklists). It touches no tenant data and no database, so
it needs no auth yet; add authN/Z (Keycloak/OpenFGA) before any endpoint reads tenant rows.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from adapters.open.pdk import PDKS
from tools.obs.metrics import API_LATENCY

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
WEB = ROOT / "apps" / "web"
_ITEM = re.compile(r"^\s*- \[([ xX])\] (.*)$")
_PHASE = re.compile(r"^phase-(\d+)-checklist\.md$")

app = FastAPI(title="waferloop", version="0.0.1")


@app.middleware("http")
async def _observe(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    start, status = time.perf_counter(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        # the template, so ids and scanners cannot blow up the label set
        path = getattr(route, "path", "unmatched")
        if path != "/metrics":
            API_LATENCY.labels(request.method, path, str(status)).observe(
                time.perf_counter() - start
            )


class Item(BaseModel):
    done: bool
    text: str


class Checklist(BaseModel):
    phase: str
    title: str
    done: int
    open: int
    items: list[Item]


def _parse(path: Path) -> Checklist:
    lines = path.read_text(encoding="utf-8").splitlines()
    title = next((ln.lstrip("# ").strip() for ln in lines if ln.startswith("#")), path.stem)
    items = [Item(done=m[1] != " ", text=m[2]) for ln in lines if (m := _ITEM.match(ln))]
    n_done = sum(i.done for i in items)
    return Checklist(
        phase="P" + _PHASE.match(path.name)[1],  # type: ignore[index]
        title=title,
        done=n_done,
        open=len(items) - n_done,
        items=items,
    )


def _checklists() -> list[Checklist]:
    paths = [p for p in DOCS.glob("phase-*-checklist.md") if _PHASE.match(p.name)]
    return [_parse(p) for p in sorted(paths, key=lambda p: int(_PHASE.match(p.name)[1]))]  # type: ignore[index]


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/pdks")
def pdks() -> list[dict[str, str]]:
    return [{"key": p.key, "librelane_name": p.librelane_name} for p in PDKS.values()]


@app.get("/v1/checklists")
def checklists() -> list[Checklist]:
    return _checklists()


@app.get("/v1/checklists/{phase}")
def checklist(phase: str) -> Checklist:
    for c in _checklists():
        if c.phase.lower() == phase.lower():
            return c
    raise HTTPException(status_code=404, detail="no such checklist")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")
