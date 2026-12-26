"""Design endpoints (P7): submit a spec, start the `design_wf` workflow, poll status, fetch artifacts.

All routes sit under `/v1/tenants/{tenant_id}/projects/{project_id}/designs` and are guarded like every tenant route:
submit needs `design:run` + OpenFGA `can_edit`, the reads need `design:read` + `can_view`. A run belongs to the tenant
and project that started it (Temporal memo); any other tenant/project asking for its id gets 404, never its data.

The run id is a hash of tenant, project, spec and pdk, so resubmitting the same spec attaches to the existing run
(`WorkflowIDConflictPolicy.USE_EXISTING` in design_wf) and ids of other tenants cannot be guessed or collided with.
Responses carry fixed texts only.

Artifacts are read from `$WAFERLOOP_WORK_ROOT/<run_id>/` (the workflow's work directory), allow-listed by suffix, and
never followed through symlinks.

Human gates (`spec`, `release`): `POST .../{run_id}/approvals/{gate}` records one named human's decision and
`GET .../{run_id}/approvals` lists them. Deciding needs `release:approve` + OpenFGA `can_approve` (the `approver` role;
an engineer cannot approve their own run). The decision is an `approval.<gate>` event in the hash-chained audit log,
which is the record: it is written first and, if it cannot be written, nothing is decided (503). Then the decision is sent
to the run as an `approval` signal: a `spec` rejection stops the run before its next stage, and a run submitted here waits
for its `release` decision after the flow finishes (the status shows the result meanwhile). A signal that cannot be
delivered is 503 with the decision kept; repeating the request re-sends it (409). A gate is decided once. A `release`
approval also needs the finished flow (COMPLETED, or the result is ready and the run waits for this decision) with green
tool results (`flow_ok`); a rejection never does. The `approval` table is not used yet: it has no RLS policy and is not
granted to `wl_app`.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Any, Literal

from audit_events import approval, audit_from_env
from authz import Principal
from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from adapters.open.pdk import PDKS
from apps.api.auth import require

router = APIRouter()

_ID = r"^[A-Za-z0-9_.@-]{1,128}$"
_RUN = r"^design-[0-9a-f]{32}$"
_NAME = r"^[A-Za-z0-9_.-]{1,64}$"
_REL = r"^[A-Za-z0-9_][A-Za-z0-9_./+-]{0,254}$"
TenantId = Annotated[str, PathParam(pattern=_ID)]
ProjectId = Annotated[str, PathParam(pattern=_ID)]
RunId = Annotated[str, PathParam(pattern=_RUN)]
Gate = Annotated[str, PathParam(pattern=r"^(spec|release)$")]

# .vcd/.fst/.ghw are waveforms for the Surfer viewer
ARTIFACT_SUFFIXES = frozenset({".gds", ".odb", ".json", ".rpt", ".vcd", ".fst", ".ghw"})
MAX_ARTIFACTS = 200
TERMINAL = {"COMPLETED", "FAILED", "CANCELED", "TERMINATED", "TIMED_OUT"}
AUDIT_PATH_ENV = "WL_AUDIT_PATH"
MAX_REASON = 256
_decide_lock = (
    threading.Lock()
)  # check-then-append of one decision; the audit file lock keeps the chain itself linear


class BlockSpec(BaseModel):
    """The subset of an eval suite block a tenant may submit. `extra_files` (reads this repo) and `source_edits` are not
    accepted: the source is a pinned upstream commit and nothing else."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=_NAME)
    top: str = Field(pattern=_NAME)
    source: str = Field(pattern=r"^git:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    rev: str = Field(pattern=r"^[0-9a-f]{40}$")
    files: list[Annotated[str, Field(pattern=_REL)]] = Field(min_length=1, max_length=200)
    include_dirs: list[Annotated[str, Field(pattern=_REL)]] = Field(
        default_factory=list, max_length=50
    )
    clock_port: str | None = Field(default=None, pattern=_NAME)
    clock_period_ns: float = Field(gt=0, le=10_000)
    frontend: str | None = Field(default=None, pattern=r"^(yosys|slang)$")
    defines: list[
        Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}(=[A-Za-z0-9_.-]{0,64})?$")]
    ] = Field(default_factory=list, max_length=32)

    @field_validator("files", "include_dirs")
    @classmethod
    def _no_escape(cls, v: list[str]) -> list[str]:
        if any(".." in p.split("/") for p in v):
            raise ValueError("paths must stay inside the source tree")
        return v


class DesignSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: BlockSpec
    pdk: str

    @field_validator("pdk")
    @classmethod
    def _pdk_known(cls, v: str) -> str:
        if v not in PDKS:
            raise ValueError("unknown pdk")
        return v


class DesignRun(BaseModel):
    run_id: str
    status: str  # RUNNING | COMPLETED | FAILED | CANCELED | TERMINATED | TIMED_OUT
    result: dict[str, Any] | None = None  # the BlockResult, once COMPLETED


class Artifact(BaseModel):
    path: str
    size: int


class ApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(default=None, max_length=MAX_REASON)

    @model_validator(mode="after")
    def _reject_needs_reason(self) -> ApprovalIn:
        if self.decision == "rejected" and not (self.reason and self.reason.strip()):
            raise ValueError("a rejection needs a reason")
        return self


class Approval(BaseModel):
    gate: str
    decision: str  # approved | rejected
    decided_by: str
    decided_at: str
    reason: str | None = None


def run_id_for(tenant_id: str, project_id: str, spec: DesignSpec) -> str:
    body = json.dumps(spec.model_dump(), sort_keys=True, separators=(",", ":"))
    h = hashlib.sha256(f"{tenant_id}\0{project_id}\0{body}".encode()).hexdigest()
    return f"design-{h[:32]}"


_client: Any = None


async def temporal_client() -> Any:
    """Dependency: a connected Temporal client, or 503. Tests override it."""
    global _client  # noqa: PLW0603
    if _client is None:
        try:
            from design_wf.workflow import connect  # optional `temporal` extra

            _client = await connect()
        except Exception:  # noqa: BLE001 - not installed or unreachable: fixed text, retry next call
            raise HTTPException(status_code=503, detail="workflow engine unavailable") from None
    return _client


async def _owned_handle(
    client: Any, tenant_id: str, project_id: str, run_id: str
) -> tuple[Any, Any]:
    """The handle and description of `run_id`, or 404 if it does not exist or belongs to another tenant/project."""
    from temporalio.service import RPCError

    handle = client.get_workflow_handle(run_id)
    try:
        desc = await handle.describe()
        memo = await desc.memo()
    except RPCError:
        raise HTTPException(status_code=404, detail="no such run") from None
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="workflow engine unavailable") from None
    if memo.get("tenant_id") != tenant_id or memo.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="no such run")
    return handle, desc


async def _flow_state(handle: Any) -> dict[str, Any] | None:
    """The workflow's `flow_state` query, or None if it cannot answer (older run, worker down)."""
    from design_wf.workflow import DesignBlockWorkflow

    try:
        state = await handle.query(DesignBlockWorkflow.flow_state)
    except Exception:  # noqa: BLE001
        return None
    return state if isinstance(state, dict) else None


async def _signal(handle: Any, a: Approval) -> None:
    """Tell the run about a recorded decision. A run that is already closed has nothing waiting: not an error."""
    from design_wf.workflow import ApprovalSignal, DesignBlockWorkflow
    from temporalio.service import RPCError, RPCStatusCode

    try:
        await handle.signal(
            DesignBlockWorkflow.approval,
            ApprovalSignal(gate=a.gate, decision=a.decision, by=a.decided_by, reason=a.reason),
        )
    except RPCError as e:
        if e.status != RPCStatusCode.NOT_FOUND:
            raise HTTPException(
                status_code=503, detail="decision recorded; workflow not signalled"
            ) from None
    except Exception:  # noqa: BLE001
        raise HTTPException(
            status_code=503, detail="decision recorded; workflow not signalled"
        ) from None


_BASE = "/v1/tenants/{tenant_id}/projects/{project_id}/designs"


@router.post(_BASE, status_code=202)
async def submit_design(
    tenant_id: TenantId,
    project_id: ProjectId,
    spec: DesignSpec,
    _: Annotated[
        Principal, Depends(require("design:run", relation="can_edit", resource_param="project_id"))
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> DesignRun:
    """Start the design workflow for this spec and return at once; poll `GET .../designs/{run_id}`."""
    from design_wf.workflow import (
        TASK_QUEUE,
        BlockRequest,
        DesignBlockWorkflow,
        WorkflowIDConflictPolicy,
    )

    rid = run_id_for(tenant_id, project_id, spec)
    req = BlockRequest(
        spec.block.model_dump(exclude_none=True),
        spec.pdk,
        rid,
        gates=["release"],
        tenant=tenant_id,
        project=project_id,
    )
    try:
        await client.start_workflow(
            DesignBlockWorkflow.run,
            req,
            id=rid,
            task_queue=TASK_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            memo={"tenant_id": tenant_id, "project_id": project_id},
        )
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="workflow engine unavailable") from None
    return DesignRun(run_id=rid, status="RUNNING")


@router.get(_BASE + "/{run_id}")
async def design_status(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    _: Annotated[
        Principal, Depends(require("design:read", relation="can_view", resource_param="project_id"))
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> DesignRun:
    handle, desc = await _owned_handle(client, tenant_id, project_id, run_id)
    status = desc.status.name if desc.status is not None else "RUNNING"
    result = None
    if status == "COMPLETED":
        try:
            result = await handle.result()
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=503, detail="workflow engine unavailable") from None
    elif status == "RUNNING":
        state = await _flow_state(handle)  # a finished flow waiting for its release decision
        if state is not None and state.get("finished"):
            result = state.get("result")
    return DesignRun(run_id=run_id, status=status, result=result)


def _root(run_id: str) -> Path:
    return Path(os.environ.get("WAFERLOOP_WORK_ROOT", "work/flow")).resolve() / run_id


def resolve_artifact(
    run_id: str, artifact_path: str, suffixes: frozenset[str] = ARTIFACT_SUFFIXES
) -> Path:
    """The file of `artifact_path` under the run's work directory, or 404. Allow-listed by suffix, never through a
    symlink."""
    p = _root(run_id) / artifact_path
    try:
        inside = (
            p.resolve() == p
        )  # root is already resolved: a symlink anywhere in the path breaks equality
    except OSError:
        inside = False
    if (
        ".." in artifact_path.split("/")
        or not inside
        or p.suffix not in suffixes
        or p.is_symlink()
        or not p.is_file()
    ):
        raise HTTPException(status_code=404, detail="no such artifact")
    return p


@router.get(_BASE + "/{run_id}/artifacts")
async def design_artifacts(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    _: Annotated[
        Principal, Depends(require("design:read", relation="can_view", resource_param="project_id"))
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> list[Artifact]:
    await _owned_handle(client, tenant_id, project_id, run_id)
    root = _root(run_id)
    out: list[Artifact] = []
    if root.is_dir() and not root.is_symlink():
        for p in sorted(root.rglob("*")):
            if len(out) >= MAX_ARTIFACTS:
                break
            if p.suffix in ARTIFACT_SUFFIXES and p.is_file() and not p.is_symlink():
                out.append(Artifact(path=p.relative_to(root).as_posix(), size=p.stat().st_size))
    return out


@router.get(_BASE + "/{run_id}/artifacts/{artifact_path:path}")
async def design_artifact(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    artifact_path: Annotated[str, PathParam(pattern=_REL)],
    _: Annotated[
        Principal, Depends(require("design:read", relation="can_view", resource_param="project_id"))
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> FileResponse:
    await _owned_handle(client, tenant_id, project_id, run_id)
    p = resolve_artifact(run_id, artifact_path)
    return FileResponse(p, media_type="application/octet-stream", filename=p.name)


def _decisions(tenant_id: str, run_id: str) -> list[Approval]:
    """Decisions on `run_id`, oldest first, read from this tenant's `approval.*` audit records. 503 if there is no log."""
    raw = os.environ.get(AUDIT_PATH_ENV, "").strip()
    path = Path(raw) if raw else None
    if path is None or path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=503, detail="audit log is not available")
    out: list[Approval] = []
    resource = f"design:{run_id}"
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # a record being appended right now
            if (
                not isinstance(rec, dict)
                or rec.get("tenant_id") != tenant_id
                or rec.get("resource") != resource
            ):
                continue
            action, actor, detail = rec.get("action"), rec.get("actor"), rec.get("detail")
            if not (
                isinstance(action, str)
                and action.startswith("approval.")
                and isinstance(actor, str)
            ):
                continue
            if rec.get("outcome") not in ("approved", "rejected") or not isinstance(
                rec.get("ts"), str
            ):
                continue
            reason = detail.get("reason") if isinstance(detail, dict) else None
            out.append(
                Approval(
                    gate=action.removeprefix("approval."),
                    decision=rec["outcome"],
                    decided_by=actor.removeprefix("user:"),
                    decided_at=rec["ts"],
                    reason=reason if isinstance(reason, str) else None,
                )
            )
    return out


@router.get(_BASE + "/{run_id}/approvals")
async def design_approvals(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    _: Annotated[
        Principal, Depends(require("design:read", relation="can_view", resource_param="project_id"))
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> list[Approval]:
    await _owned_handle(client, tenant_id, project_id, run_id)
    return _decisions(tenant_id, run_id)


@router.post(_BASE + "/{run_id}/approvals/{gate}", status_code=201)
async def decide_gate(
    tenant_id: TenantId,
    project_id: ProjectId,
    run_id: RunId,
    gate: Gate,
    body: ApprovalIn,
    p: Annotated[
        Principal,
        Depends(require("release:approve", relation="can_approve", resource_param="project_id")),
    ],
    client: Annotated[Any, Depends(temporal_client)],
) -> Approval:
    """Record the caller's decision on a human gate of this run (once per gate)."""
    handle, desc = await _owned_handle(client, tenant_id, project_id, run_id)
    if gate == "release" and body.decision == "approved":
        # The reviewer gate: tools verify, the human approves. No release without a finished, green run.
        status = desc.status.name if desc.status is not None else "RUNNING"
        result: Any = None
        if status == "COMPLETED":
            try:
                result = await handle.result()
            except Exception:  # noqa: BLE001
                raise HTTPException(status_code=503, detail="workflow engine unavailable") from None
        elif status == "RUNNING":  # the run waits for this decision once its flow has finished
            state = await _flow_state(handle)
            if state is not None and state.get("finished"):
                result = state.get("result")
        if result is None:
            raise HTTPException(status_code=409, detail="run has not completed")
        if not isinstance(result, dict) or result.get("flow_ok") is not True:
            raise HTTPException(status_code=409, detail="tool results are not green")
    try:
        audit = audit_from_env()
    except Exception:  # noqa: BLE001 - missing config or an unusable path
        audit = None
    if audit is None:
        raise HTTPException(status_code=503, detail="audit log is not configured")
    with _decide_lock:
        prior = next((a for a in _decisions(tenant_id, run_id) if a.gate == gate), None)
        if prior is None:
            detail: dict[str, Any] = {"project": project_id}
            if body.reason and body.reason.strip():
                detail["reason"] = body.reason.strip()
            try:
                rec = approval(
                    audit,
                    actor=f"user:{p.sub}",
                    kind=gate,
                    resource=f"design:{run_id}",
                    outcome=body.decision,
                    tenant_id=tenant_id,
                    detail=detail,
                )
            except Exception:  # noqa: BLE001 - no audit record, no decision
                raise HTTPException(status_code=503, detail="audit log is not available") from None
    if prior is not None:
        with suppress(
            HTTPException
        ):  # a signal lost after the record was written is re-sent by a repeat request
            await _signal(handle, prior)
        raise HTTPException(status_code=409, detail="gate already decided")
    decided = Approval(
        gate=gate,
        decision=body.decision,
        decided_by=p.sub,
        decided_at=rec["ts"],
        reason=detail.get("reason"),
    )
    await _signal(handle, decided)
    return decided
