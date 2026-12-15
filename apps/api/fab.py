"""Fab endpoints (P7): excursions, SPC charts, SOP copilot.

All routes sit under `/v1/tenants/{tenant_id}/` and are guarded like every tenant route (apps/api/auth.py): the role 
grants the permission and the token's tenant is the path's tenant. Fab data is tenant-wide, so there is no OpenFGA 
project check. Responses carry fixed texts only.

    GET  .../excursions[?status=]       fab:read           list, without the root cause
    GET  .../excursions/{id}            fab:read           with the ranked hypotheses
    POST .../excursions/{id}/decision   excursion:confirm  the human gate: confirm one or reject all
    GET  .../spc/charts                 fab:read           stored chart limits
    POST .../spc/evaluate               fab:analyze        limits from a baseline, rule hits, CUSUM
    POST .../sop/ask                    fab:read           cited SOP answer, or a refusal

Excursions and charts are read from Postgres (`app.state.db`, the `wl_app` connection that `main.py` opens when 
`WL_APP_PG_URL` is set; 503 without it). Isolation is the forced RLS of migrations 0003/0004: every transaction binds the 
tenant first, and the row policies do the rest. The token's `tenant_id` is the tenant's `name`; the `tenant` row gives 
the uuid to bind (`wl_app` may read that table). The connection is shared, so one transaction runs at a time: 
interleaving two would let one request run under the other's bound tenant.

A decision is made once, by a named human, through `excursion.confirm` and `persist.persist_decision`: the row is locked, 
the `approval.excursion` event is written inside the transaction, and no audit record means no decision (503). The API 
never produces hypotheses: they come from the pipeline (Dagster assets, `tools/fab_pilot`) and are stored.

The SOP copilot is the deterministic retriever of `fab_analytics.sop_qdrant`, one Qdrant collection per tenant, no LLM in 
the path: text and citations come from the index, or the answer is a refusal. Env: `WL_SOP_EMBEDDER` (`bge-m3` or `hash`,
must match what the ingest asset used; unset = 503), `WL_SOP_EMBEDDER_MODEL`, `WL_SOP_CALIBRATION_FILE`, 
`WL_QDRANT_URL`, `WL_QDRANT_API_KEY`. Retrieved text is untrusted: render it as text.

Heavy libraries (numpy/pandas/scipy, Qdrant) are imported when a route needs them, as in designs.py.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from functools import lru_cache
from typing import Annotated, Any, Literal
from uuid import UUID

from audit_events import Audit, audit_from_env
from authz import Principal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from rls_guard import bind_tenant

from apps.api.auth import require

log = logging.getLogger("waferloop.api.fab")
router = APIRouter()

_ID = r"^[A-Za-z0-9_.@-]{1,128}$"
TenantId = Annotated[str, PathParam(pattern=_ID)]
_BASE = "/v1/tenants/{tenant_id}"

MAX_POINTS = 10_000
MAX_ROWS = 200
Status = Literal["open", "hypotheses_ready", "confirmed", "rejected"]
Rule = Literal["WE1", "WE2", "WE3", "WE4", "N5", "N6"]
# Bounded rather than just finite: the limits are arithmetic on these, and an overflow would not be valid JSON. 
Reading = Annotated[float, Field(strict=True, ge=-1e15, le=1e15)]

# One shared connection: a transaction and its bound tenant must not interleave with another's.
_db_lock = threading.Lock()


# ---- models


class ExcursionSummary(BaseModel):
    id: UUID
    fab_id: UUID
    chart_id: UUID | None
    detected_at: datetime
    status: str  # open -> hypotheses_ready -> confirmed | rejected
    confirmed_by: str | None


class ExcursionDetail(ExcursionSummary):
    root_cause: dict[str, Any] | None  # {"hypotheses": [...], "confirmed": {...} | None, ...}


class Decision(BaseModel):
    """`accepted_rank` is an index into the hypotheses; null rejects all of them. It has no default on purpose: an omitted 
    field must not read as a rejection."""

    model_config = ConfigDict(extra="forbid")
    accepted_rank: int | None = Field(strict=True, ge=0, le=999)


class Chart(BaseModel):
    id: UUID
    fab_id: UUID
    param: str | None
    step_id: UUID | None
    ucl: float | None
    lcl: float | None
    cl: float | None
    rules: dict[str, Any] | None


class SpcIn(BaseModel):
    """Phase I limits come from the first `baseline_n` points (as `mcp_fab`'s `spc_evaluate`); every point is then checked 
    against them. A human still vets the baseline window: `baseline_findings` is a screen, not a clearance."""

    model_config = ConfigDict(extra="forbid")
    values: list[Reading] = Field(min_length=8, max_length=MAX_POINTS)
    baseline_n: int = Field(strict=True, ge=8)
    rules: list[Rule] = Field(
        default_factory=lambda: ["WE1", "WE2", "WE3", "WE4"], min_length=1, max_length=6
    )

    @model_validator(mode="after")
    def _baseline_fits(self) -> SpcIn:
        if self.baseline_n > len(self.values):
            raise ValueError("baseline_n is longer than values")
        return self


class Hit(BaseModel):
    rule: str
    index: int


class Cusum(BaseModel):
    alarm_index: int
    shift_start: int


class SpcOut(BaseModel):
    cl: float
    ucl: float
    lcl: float
    sigma: float
    hits: list[Hit]
    cusum: Cusum | None
    baseline_findings: list[str]


class SopQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)
    ]


class SopCitation(BaseModel):
    doc_id: str
    section: str
    score: float
    text: str


class SopAnswer(BaseModel):
    refused: bool
    text: str
    citations: list[SopCitation]


# ---- database


@contextmanager
def _tenant_tx(request: Request, tenant_name: str) -> Iterator[tuple[Any, UUID]]:
    """A transaction on the shared `wl_app` connection with the caller's tenant bound; 404 if the tenant has no row."""
    conn = getattr(request.app.state, "db", None)
    if conn is None:
        raise HTTPException(status_code=503, detail="database is not configured")
    try:
        with _db_lock, conn.transaction():
            cur = conn.cursor()
            cur.execute("select id from tenant where name = %s", (tenant_name,))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="no such tenant")
            bind_tenant(conn, row[0])
            yield conn, row[0]
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - fixed text to the caller, the cause to the log
        log.exception("fab database error")
        raise HTTPException(status_code=503, detail="database unavailable") from None


def _as_tenant(audit: Audit, name: str) -> Audit:
    """`persist_decision` records the tenant's uuid; every other audit record of this API, and `GET .../audit`, name the 
    tenant as the token does."""
    return lambda **kw: audit(**{**kw, "tenant_id": name})


_SUMMARY = "select id, fab_id, chart_id, detected_at, status, confirmed_by from excursion"


@router.get(_BASE + "/excursions")
def list_excursions(
    tenant_id: TenantId,
    _: Annotated[Principal, Depends(require("fab:read"))],
    request: Request,
    status: Status | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_ROWS)] = 50,
) -> list[ExcursionSummary]:
    """Newest first. Only this tenant's rows exist for the connection (RLS), whatever the filter."""
    sql, args = _SUMMARY, []
    if status is not None:
        sql, args = sql + " where status = %s", [status]
    with _tenant_tx(request, tenant_id) as (conn, _tid):
        cur = conn.cursor()
        cur.execute(sql + " order by detected_at desc, id limit %s", (*args, limit))
        rows = cur.fetchall()
    return [
        ExcursionSummary(**dict(zip(ExcursionSummary.model_fields, r, strict=True))) for r in rows
    ]


_DETAIL = (
    _SUMMARY.replace("confirmed_by from", "confirmed_by, root_cause from") + " where id = %s::uuid"
)


@router.get(_BASE + "/excursions/{excursion_id}")
def get_excursion(
    tenant_id: TenantId,
    excursion_id: UUID,
    _: Annotated[Principal, Depends(require("fab:read"))],
    request: Request,
) -> ExcursionDetail:
    with _tenant_tx(request, tenant_id) as (conn, _tid):
        cur = conn.cursor()
        cur.execute(_DETAIL, (str(excursion_id),))
        row = cur.fetchone()
    if row is None:  # another tenant's id looks the same as an id that does not exist
        raise HTTPException(status_code=404, detail="no such excursion")
    return ExcursionDetail(**dict(zip(ExcursionDetail.model_fields, row, strict=True)))


def _excursion_libs() -> tuple[Any, Any]:
    try:
        from fab_analytics import excursion

        from tools.fab_pilot import persist
    except ImportError:  # the `fab` extra (numpy, pandas, scipy) is not installed
        raise HTTPException(status_code=503, detail="fab analytics unavailable") from None
    return excursion, persist


@router.post(_BASE + "/excursions/{excursion_id}/decision")
def decide_excursion(
    tenant_id: TenantId,
    excursion_id: UUID,
    body: Decision,
    p: Annotated[Principal, Depends(require("excursion:confirm"))],
    request: Request,
) -> ExcursionDetail:
    """The human gate: the caller (an approver) confirms hypothesis `accepted_rank` or rejects all of them. Decided once: 
    409 for an excursion that is not `hypotheses_ready`, 422 for a rank that does not exist."""
    excursion, persist = _excursion_libs()
    try:
        audit = audit_from_env()
    except Exception:  # noqa: BLE001 - missing config or an unusable path
        audit = None
    if audit is None:
        raise HTTPException(status_code=503, detail="audit log is not configured")
    with _tenant_tx(request, tenant_id) as (conn, tid):
        cur = conn.cursor()
        cur.execute(
            _DETAIL + " for update", (str(excursion_id),)
        )  # a second API process waits, then sees it decided
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such excursion")
        rec = excursion.ExcursionRecord(**dict(zip(ExcursionDetail.model_fields, row, strict=True)))
        try:
            decided = excursion.confirm(rec, p.sub, body.accepted_rank)
        except ValueError:
            raise HTTPException(
                status_code=409, detail="excursion is not awaiting a decision"
            ) from None
        except IndexError:
            raise HTTPException(status_code=422, detail="no such hypothesis") from None
        try:
            persist.persist_decision(
                conn, tid, decided, audit=_as_tenant(audit, tenant_id)
            )  # audit record first, inside the transaction
        except Exception:  # noqa: BLE001 - no audit record, no decision
            log.exception("excursion decision was not recorded")
            raise HTTPException(status_code=503, detail="decision could not be recorded") from None
    return ExcursionDetail(**decided.model_dump())


# ---- SPC


@router.get(_BASE + "/spc/charts")
def list_charts(
    tenant_id: TenantId,
    _: Annotated[Principal, Depends(require("fab:read"))],
    request: Request,
    limit: Annotated[int, Query(ge=1, le=MAX_ROWS)] = 100,
) -> list[Chart]:
    with _tenant_tx(request, tenant_id) as (conn, _tid):
        cur = conn.cursor()
        cur.execute(
            "select id, fab_id, param, step_id, ucl, lcl, cl, rules from spc_chart "
            "order by param, id limit %s",
            (limit,),
        )
        rows = cur.fetchall()
    return [Chart(**dict(zip(Chart.model_fields, r, strict=True))) for r in rows]


@router.post(_BASE + "/spc/evaluate")
def evaluate_spc(
    tenant_id: TenantId,
    body: SpcIn,
    _: Annotated[Principal, Depends(require("fab:analyze"))],
) -> SpcOut:
    """Individuals chart: limits from the first `baseline_n` values, Western Electric / Nelson hits and the CUSUM alarm
    over all of them. Computes on the posted values only; no tenant data is read or stored."""
    try:
        import numpy as np
        from fab_analytics import spc
    except ImportError:  # the `fab` extra is not installed
        raise HTTPException(status_code=503, detail="fab analytics unavailable") from None
    x = np.asarray(body.values, dtype=float)
    try:
        lim = spc.limits_from_baseline(x[: body.baseline_n])
    except ValueError:  # at least 8 points is already enforced: what is left is a flat baseline
        raise HTTPException(status_code=422, detail="baseline has zero variation") from None
    alarm = spc.cusum_alarm(x, lim)
    return SpcOut(
        cl=lim.cl,
        ucl=lim.ucl,
        lcl=lim.lcl,
        sigma=lim.sigma,
        hits=[Hit(**asdict(h)) for h in spc.evaluate(x, lim, tuple(body.rules))],
        cusum=Cusum(alarm_index=alarm[0], shift_start=alarm[1]) if alarm else None,
        baseline_findings=spc.vet_baseline(x[: body.baseline_n]),
    )


# ---- SOP copilot


@lru_cache(maxsize=1)
def _sop_backend() -> tuple[Any, Any, float]:
    """(Qdrant client, embedder, refusal threshold), built once per process (loading bge-m3 is not per-request work).
    Mirrors `dagster_defs.QdrantResource`: the query side must use the embedder that ingested the SOPs."""
    from fab_analytics import sop_qdrant as q

    kind = os.environ.get("WL_SOP_EMBEDDER", "").strip()
    if kind == "hash":  # lexical baseline for smoke runs; its cosine scale is not bge-m3's
        return q.connect(), q.HashEmbedder(), 0.05
    if kind != "bge-m3":
        raise ValueError("WL_SOP_EMBEDDER must be bge-m3 or hash")
    model = os.environ.get("WL_SOP_EMBEDDER_MODEL", "").strip() or "BAAI/bge-m3"
    calibration = os.environ.get("WL_SOP_CALIBRATION_FILE", "").strip()
    if calibration:
        min_score = q.load_calibrated_min_score(calibration, model)
    else:
        log.warning(
            "SOP min_score %s is not calibrated: run `make sop-calibrate`", q.UNCALIBRATED_MIN_SCORE
        )
        min_score = q.UNCALIBRATED_MIN_SCORE
    return q.connect(), q.Bgem3Embedder(model), min_score


def sop_index(tenant_id: str) -> Any:
    """This tenant's retriever (collection `sop_<tenant>`), never another's. Tests replace it."""
    if not os.environ.get("WL_SOP_EMBEDDER", "").strip():
        raise HTTPException(status_code=503, detail="sop copilot is not configured")
    from fab_analytics.sop_qdrant import QdrantSopIndex

    client, embedder, min_score = _sop_backend()
    return QdrantSopIndex(client, embedder, tenant_id, min_score=min_score)


@router.post(_BASE + "/sop/ask")
def ask_sop(
    tenant_id: TenantId,
    body: SopQuestion,
    _: Annotated[Principal, Depends(require("fab:read"))],
) -> SopAnswer:
    """A POST so the question stays out of URLs and access logs. Refuses (`refused` true, no citations) when no SOP
    section scores above the threshold: the copilot never answers without a source."""
    try:
        a = sop_index(tenant_id).answer(body.question)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - not installed, Qdrant down, a tenant id the index refuses, wrong model
        log.exception("sop retrieval failed")
        raise HTTPException(status_code=503, detail="sop index unavailable") from None
    return SopAnswer(
        refused=a.refused, text=a.text, citations=[SopCitation(**asdict(c)) for c in a.citations]
    )
