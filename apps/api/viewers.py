"""Viewer endpoints (P7): layout rendering for GDS artifacts, and what viewers this server has.

Layout: `GET .../designs/{run_id}/layout/info?path=` (top cell, bbox, layers) and `.../layout/render?path=&x0&y0&x1&y1&w&h`
(a PNG of that window, in microns). Both are guarded like the artifact routes (`design:read` + OpenFGA `can_view`), the run
must belong to the caller's tenant and project, and `path` goes through the same resolver as downloads (`.gds` only, no
symlinks). The rendering is KLayout in a separate process (GPL: never imported here) running
`services/viewer/klayout_render.py` with a scrubbed environment, a wall-clock timeout, CPU and memory limits, at most
`MAX_PARALLEL` at a time, and fixed error texts. Only the machine that runs it needs KLayout (`WL_KLAYOUT_BIN`, default
`klayout`); without it the routes answer 503.

`WL_KLAYOUT_PYTHON=1` runs the same script under this interpreter with the `klayout` pip module
instead and needs no KLayout application (the module is only looked up here, never imported).
Measured: a render takes about 0.2 s that way, against 1.4 to 2 s for `klayout -b` to start
(Ubuntu's 0.28.16), which on its own is over the 500 ms `api_latency` objective in
infra/slo/slos.yaml.

Waveforms: Surfer runs in the browser. The API only serves the `.vcd/.fst/.ghw` artifacts (see designs.py) and, when
`WL_SURFER_DIR` points at an unpacked Surfer web build, that build under `/viewers/surfer/` (see apps/api/main.py).

`GET /v1/viewers` is public and says which viewers are available; it reads no tenant data.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Any

from authz import Principal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from apps.api.auth import require
from apps.api.designs import (
    _BASE,
    _REL,
    ProjectId,
    RunId,
    TenantId,
    _owned_handle,
    resolve_artifact,
    temporal_client,
)

router = APIRouter()

SCRIPT = Path(__file__).resolve().parents[2] / "services" / "viewer" / "klayout_render.py"
KLAYOUT_ENV = "WL_KLAYOUT_BIN"
PYTHON_ENV = "WL_KLAYOUT_PYTHON"
SURFER_ENV = "WL_SURFER_DIR"
MAX_GDS_MB_ENV = "WL_VIEWER_MAX_GDS_MB"
TIMEOUT_S = 30
MAX_PARALLEL = 2
MAX_PIXELS = 2048
MAX_COORD_UM = 1e7
_GDS = frozenset({".gds"})
_slots = asyncio.Semaphore(MAX_PARALLEL)


class LayerInfo(BaseModel):
    layer: int
    datatype: int
    name: str


class LayoutInfo(BaseModel):
    top_cell: str
    dbu: float
    bbox: list[float]  # x0, y0, x1, y1 in microns
    layers: list[LayerInfo]


class Viewers(BaseModel):
    layout: bool
    waveform: bool


def klayout_bin() -> str | None:
    if os.environ.get(PYTHON_ENV) == "1":  # the pip module, run by this interpreter: no executable
        return sys.executable if importlib.util.find_spec("klayout") is not None else None
    return shutil.which(os.environ.get(KLAYOUT_ENV, "").strip() or "klayout")


def surfer_dir() -> Path | None:
    raw = os.environ.get(SURFER_ENV, "").strip()
    p = Path(raw) if raw else None
    return p if p is not None and (p / "index.html").is_file() and not p.is_symlink() else None


@router.get("/v1/viewers")
def viewers() -> Viewers:
    return Viewers(layout=klayout_bin() is not None, waveform=surfer_dir() is not None)


def _limits() -> None:  # pragma: no cover - runs in the child between fork and exec
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT_S, TIMEOUT_S))
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_klayout(mode: str, gds: Path, out: Path, extra: dict[str, str]) -> None:
    """Run the batch script once. Raises HTTPException with fixed texts; tests replace this function."""
    exe = klayout_bin()
    if exe is None:
        raise HTTPException(status_code=503, detail="layout viewer unavailable")
    cmd = [exe, "-b", "-r", str(SCRIPT)]
    if os.environ.get(PYTHON_ENV) == "1":  # the pip module instead of the application
        cmd = [sys.executable, str(SCRIPT)]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(out.parent),
        "QT_QPA_PLATFORM": "offscreen",
        "WL_VIEW_MODE": mode,
        "WL_VIEW_GDS": str(gds),
        "WL_VIEW_OUT": str(out),
        **extra,
    }
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, values only in the environment
            cmd,
            env=env,
            cwd=out.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_S,
            preexec_fn=_limits if sys.platform != "win32" else None,  # noqa: PLW1509
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="layout render timed out") from None
    except OSError:
        raise HTTPException(status_code=503, detail="layout viewer unavailable") from None
    if proc.returncode != 0 or not out.is_file():
        raise HTTPException(status_code=502, detail="layout render failed")


def _gds_file(run_id: str, path: str) -> Path:
    p = resolve_artifact(run_id, path, _GDS)
    limit = int(os.environ.get(MAX_GDS_MB_ENV, "256") or "256") << 20
    if p.stat().st_size > limit:
        raise HTTPException(status_code=413, detail="layout too large to view")
    return p


async def _run(mode: str, gds: Path, name: str, extra: dict[str, str]) -> Path:
    """Run in a worker thread under the concurrency cap; the result file lives in a temp dir the caller removes."""
    try:
        await asyncio.wait_for(_slots.acquire(), timeout=5)
    except TimeoutError:
        raise HTTPException(status_code=503, detail="layout viewer busy") from None
    try:
        tmp = Path(tempfile.mkdtemp(prefix="wl-view-"))
        out = tmp / name
        try:
            await asyncio.to_thread(run_klayout, mode, gds, out, extra)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        return out
    finally:
        _slots.release()


Guard = Annotated[
    Principal, Depends(require("design:read", relation="can_view", resource_param="project_id"))
]
RelPath = Annotated[str, Query(pattern=_REL)]


@router.get(_BASE + "/{run_id}/layout/info")
async def layout_info(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    path: RelPath,
    _: Guard,
    client: Annotated[Any, Depends(temporal_client)],
) -> LayoutInfo:
    await _owned_handle(client, tenant_id, project_id, run_id)
    gds = _gds_file(run_id, path)
    out = await _run("info", gds, "info.json", {})
    try:
        return LayoutInfo.model_validate(json.loads(out.read_text(encoding="utf-8")))
    except ValueError:
        raise HTTPException(status_code=502, detail="layout render failed") from None
    finally:
        shutil.rmtree(out.parent, ignore_errors=True)


def _coord(v: float | None) -> float | None:
    if v is not None and (not math.isfinite(v) or abs(v) > MAX_COORD_UM):
        raise HTTPException(status_code=422, detail="coordinate out of range")
    return v


@router.get(_BASE + "/{run_id}/layout/render")
async def layout_render(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    path: RelPath,
    _: Guard,
    client: Annotated[Any, Depends(temporal_client)],
    x0: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    y0: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    x1: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    y1: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    w: Annotated[int, Query(ge=64, le=MAX_PIXELS)] = 900,
    h: Annotated[int, Query(ge=64, le=MAX_PIXELS)] = 600,
) -> Response:
    """A PNG of the window (x0,y0)-(x1,y1) in microns, or of the whole layout when no window is given."""
    box = [_coord(v) for v in (x0, y0, x1, y1)]
    if any(v is None for v in box) != all(v is None for v in box):
        raise HTTPException(status_code=422, detail="give all four of x0, y0, x1, y1 or none")
    if box[0] is not None and (box[0] >= box[2] or box[1] >= box[3]):  # type: ignore[operator]
        raise HTTPException(status_code=422, detail="empty window")
    await _owned_handle(client, tenant_id, project_id, run_id)
    gds = _gds_file(run_id, path)
    extra = {"WL_VIEW_SIZE": f"{w}x{h}"}
    if box[0] is not None:
        extra["WL_VIEW_BBOX"] = ",".join(repr(float(v)) for v in box)  # type: ignore[arg-type]
    out = await _run("render", gds, "view.png", extra)
    try:
        data = out.read_bytes()
    finally:
        shutil.rmtree(out.parent, ignore_errors=True)
    return Response(content=data, media_type="image/png")
