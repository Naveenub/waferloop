"""FastAPI gateway (P7): status API, authenticated tenant endpoints, web UI (Next.js static export of apps/web).

Public: repo metadata only (PDKs, phase checklists), `/healthz`, `/metrics`, `/v1/auth/config`. `/v1/me` and everything 
under `/v1/tenants/{tenant_id}/` need a Keycloak access token and pass `authz.authorize` (role, tenant, and OpenFGA for 
project resources); see apps/api/auth.py. A new endpoint that reads tenant data goes under that prefix with 
`Depends(require(...))`; apps/api/test_auth.py fails if a tenant route is left unguarded.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from authz import Principal
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from rls_guard import assert_rls_enforced

from adapters.open.pdk import PDKS
from apps.api.auth import OIDC_PATH, browser_origin, oidc_config, principal, require
from apps.api.designs import router as designs_router
from apps.api.viewers import router as viewers_router
from apps.api.viewers import surfer_dir
from apps.api.fab import router as fab_router
from tools.obs.metrics import API_LATENCY

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
WEB = ROOT / "apps" / "web" / "out"  # `make web-build` (next build, output: "export")
_ITEM = re.compile(r"^\s*- \[([ xX])\] (.*)$")
_PHASE = re.compile(r"^phase-(\d+)-checklist\.md$")

PG_URL_ENV = "WL_APP_PG_URL"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # No URL = no database (repo-metadata mode). With one, refuse to start on a connection that would bypass RLS.
    url = os.environ.get(PG_URL_ENV, "").strip()
    if not url:
        yield
        return
    import psycopg  # optional dependency: `pip install waferloop[data]`

    conn = psycopg.connect(url, autocommit=True)  # the wl_app role, never the owner
    try:
        assert_rls_enforced(conn)
        app.state.db = conn
        yield
    finally:
        conn.close()


app = FastAPI(title="waferloop", version="0.0.1", lifespan=_lifespan)
app.include_router(designs_router)
app.include_router(fab_router)
app.include_router(viewers_router)
if (WEB / "_next").is_dir():
    app.mount("/_next", StaticFiles(directory=WEB / "_next"), name="next-assets")

# PT-11: headers on every response. The UI is a static Next.js export: its scripts load from this origin, and the few
# inline ones Next emits are allowed by hash (`_inline_script_hashes`), so there is no 'unsafe-inline' for scripts. The UI
# renders API text through React (escaped) and sets no inline styles, so style-src is 'self' only.
_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}
SURFER_PREFIX = "/viewers/surfer"
# Surfer is a third-party WASM app we serve unmodified from WL_SURFER_DIR. It needs wasm compilation and inline
# bootstrap, so it gets its own, looser policy, but only on its own path. It may fetch only this origin and blob: URLs
# (the UI hands it the waveform as a blob), and only this origin may frame it.
_SURFER_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' blob:; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'"
)
_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*type=\"application/json\")[^>]*>(.*?)</script>", re.S)
_hash_cache: tuple[tuple[tuple[str, int], ...], str] | None = None


def _inline_script_hashes() -> str:
    """`'sha256-...'` sources for every inline script in the exported pages (cached until a file changes)."""
    global _hash_cache  # noqa: PLW0603
    files = sorted(WEB.rglob("*.html")) if WEB.is_dir() else []
    sig = tuple((str(f), f.stat().st_mtime_ns) for f in files)
    if _hash_cache is not None and _hash_cache[0] == sig:
        return _hash_cache[1]
    seen: set[str] = set()
    for f in files:
        for body in _INLINE_SCRIPT.findall(f.read_text(encoding="utf-8")):
            seen.add("'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'")
    out = " ".join(sorted(seen))
    _hash_cache = (sig, out)
    return out


def _csp() -> str:
    # The UI signs in with the authorization-code flow + PKCE, so its script may POST to the realm's token endpoint:
    # that one origin (WL_OIDC_BROWSER_URL) is added to connect-src, nothing else. blob: images are the layout tiles.
    origin = browser_origin()
    connect = f"'self' {origin}" if origin else "'self'"
    scripts = " ".join(["'self'", _inline_script_hashes()]).strip()
    return (
        f"default-src 'none'; script-src {scripts}; style-src 'self'; img-src 'self' blob:; frame-src 'self'; "
        f"connect-src {connect}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


METRICS_TOKEN_ENV = "WL_METRICS_TOKEN"


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's own 422 body, except that a NaN or Infinity in the request (Python's JSON parser
    # accepts both) is not echoed back in `input`: it cannot be written as JSON, and the default
    # handler turned such a request into a 500.
    finite = {float: lambda v: v if math.isfinite(v) else None}
    detail = jsonable_encoder(exc.errors(), custom_encoder=finite)
    return JSONResponse(status_code=422, content={"detail": detail})


@app.middleware("http")
async def _secure(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    surfer = request.url.path.startswith(SURFER_PREFIX + "/")
    for k, v in _HEADERS.items():
        response.headers.setdefault(k, "SAMEORIGIN" if surfer and k == "X-Frame-Options" else v)
    response.headers.setdefault("Content-Security-Policy", _SURFER_CSP if surfer else _csp())
    if request.url.path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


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
def metrics(request: Request) -> Response:
    # PT-11: when WL_METRICS_TOKEN is set the scrape must present it (Prometheus `authorization`).
    token = os.environ.get(METRICS_TOKEN_ENV, "")
    if token:
        sent = request.headers.get("authorization", "")
        if not hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
            raise HTTPException(status_code=401, detail="metrics token required")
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


# ---- identity

# Same shape authz.py accepts for a tenant or project id (`_FGA_ID`); anything else is a 422.
_ID = r"^[A-Za-z0-9_.@-]{1,128}$"
TenantId = Annotated[str, PathParam(pattern=_ID)]
ProjectId = Annotated[str, PathParam(pattern=_ID)]


class AuthConfig(BaseModel):
    """What the browser needs to sign in. Public by design (the UI is a public PKCE client)."""

    client_id: str
    authorization_endpoint: str
    token_endpoint: str
    end_session_endpoint: str


class Me(BaseModel):
    sub: str
    tenant_id: str
    roles: list[str]


class ProjectAccess(BaseModel):
    tenant_id: str
    project_id: str


class AuditRecord(BaseModel):
    seq: int
    ts: str
    tenant_id: str
    actor: str
    action: str
    resource: str
    outcome: str
    detail: dict[str, object]


@app.get("/v1/auth/config")
def auth_config() -> AuthConfig:
    cfg = oidc_config()
    if cfg is None:
        raise HTTPException(status_code=503, detail="authentication is not configured")
    base = f"{cfg.browser_realm_url}{OIDC_PATH}"
    return AuthConfig(
        client_id=cfg.web_client_id,
        authorization_endpoint=f"{base}/auth",
        token_endpoint=f"{base}/token",
        end_session_endpoint=f"{base}/logout",
    )


@app.get("/v1/me")
def me(p: Annotated[Principal, Depends(principal)]) -> Me:
    return Me(sub=p.sub, tenant_id=p.tenant_id, roles=sorted(p.roles))


@app.get("/v1/tenants/{tenant_id}/projects/{project_id}")
def project(
    tenant_id: TenantId,
    project_id: ProjectId,
    _: Annotated[
        Principal,
        Depends(require("design:read", relation="can_view", resource_param="project_id")),
    ],
) -> ProjectAccess:
    """Resource-level check: role, tenant and OpenFGA `can_view`. There is no project store yet; the design endpoints are
    in apps/api/designs.py."""
    return ProjectAccess(tenant_id=tenant_id, project_id=project_id)


AUDIT_PATH_ENV = "WL_AUDIT_PATH"


@app.get("/v1/tenants/{tenant_id}/audit")
def tenant_audit(
    tenant_id: TenantId,
    _: Annotated[Principal, Depends(require("audit:read"))],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditRecord]:
    """The last `limit` audit records of this tenant (never another tenant's), oldest first."""
    raw = os.environ.get(AUDIT_PATH_ENV, "").strip()
    path = Path(raw) if raw else None
    if path is None or path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=503, detail="audit log is not available")
    out: deque[AuditRecord] = deque(maxlen=limit)
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # a record being appended right now
            if isinstance(rec, dict) and rec.get("tenant_id") == tenant_id:
                try:
                    out.append(AuditRecord.model_validate(rec))
                except ValueError:
                    continue
    return list(out)


_FALLBACK = (
    "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>waferloop</title></head>"
    "<body><h1>waferloop</h1><p>The web UI is not built. Run <code>make web-build</code> and restart the API.</p>"
    "<p>The API is up: <a href=\"/docs\">/docs</a>.</p></body></html>"
)


@app.get("/", include_in_schema=False)
def index() -> Response:
    page = WEB / "index.html"
    if page.is_file() and not page.is_symlink():
        return FileResponse(page)
    return HTMLResponse(_FALLBACK)


_surfer = surfer_dir()
if _surfer is not None:  # unpacked Surfer web build (`make surfer-fetch`), served unmodified
    app.mount(SURFER_PREFIX, StaticFiles(directory=_surfer, html=True), name="surfer")
