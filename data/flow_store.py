"""Writes design-plane results: `flow_run`, `stage_run`, `artifact`, `violation`, `ppa_metric` (and their parents).

Runs on the `wl_app` connection under row-level security; every transaction binds the tenant. One `stage_run` row per tool
call, so a retried activity shows both calls. `RecordingBackend` wraps a FlowBackend and records each result as it
returns. A failed write raises `RecordError`, so the activity is retried rather than finishing with results missing.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adapters.contract import StageResult
from adapters.manifest import config_hash
from adapters.open.artifact_store import S3ArtifactStore, local_artifact, sha256_and_size
from data.rls_guard import bind_tenant

_NS = uuid.UUID("0b8f4f0a-2f5e-4d53-9d0b-6a3c1c9e4f21")
STAGES = ("lint", "synthesize", "place_route", "sta", "drc", "lvs", "simulate", "formal")
KNOBS = ("core_util", "target_density_pct", "clock_period_ns")  # what the tuner hashes
MAX_VIOLATIONS = 1000


class RecordError(RuntimeError):
    """A result could not be stored. Not a ValueError/KeyError: the workflow must retry it."""


class UnknownTenant(LookupError):
    pass


def _id(*parts: object) -> uuid.UUID:
    return uuid.uuid5(_NS, "\0".join(map(str, parts)))


def _text(v: object) -> str | None:
    return None if v is None else str(v).replace("\0", "")


class FlowStore:
    def __init__(
        self,
        conn: Any,
        tenant: str,
        *,
        work_root: Path,
        artifacts: S3ArtifactStore | None = None,
    ) -> None:
        row = conn.execute("select id from tenant where name = %s", (tenant,)).fetchone()
        if row is None:
            raise UnknownTenant(f"no tenant row for {tenant!r}")
        self.conn, self.tenant_id, self.work_root = conn, row[0], Path(work_root)
        self.artifacts = artifacts
        self.flow_run_id: uuid.UUID | None = None

    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self.conn.transaction():
            bind_tenant(self.conn, self.tenant_id)
            yield

    def start(self, project: str, run_key: str, block: dict, pdk: str) -> uuid.UUID:
        """Idempotent: a later stage or a retry of the same run finds the same rows."""
        config = {"block": block, "pdk": pdk}
        with self._tx():
            run = self.conn.execute
            run(
                "insert into project(id, tenant_id, name, pdk) values (%s, %s, %s, %s) "
                "on conflict (tenant_id, name) do nothing",
                (_id(self.tenant_id, project), self.tenant_id, project, pdk),
            )
            project_id = run(
                "select id from project where tenant_id = %s and name = %s",
                (self.tenant_id, project),
            ).fetchone()[0]
            design_id = _id(project_id, block["name"])
            run(
                "insert into design(id, project_id, name, top_module) values (%s, %s, %s, %s) "
                "on conflict (id) do nothing",
                (design_id, project_id, block["name"], block.get("top")),
            )
            version_id = _id(design_id, block.get("source"), block.get("rev"))
            run(
                "insert into design_version(id, design_id, git_sha, rtl_uri) "
                "values (%s, %s, %s, %s) on conflict (id) do nothing",
                (version_id, design_id, block.get("rev"), block.get("source")),
            )
            self.flow_run_id = _id(project_id, run_key)
            run(
                "insert into flow_run(id, design_version_id, flow, config, config_hash, "
                "tool_versions, status, started_at) "
                "values (%s, %s, 'design', %s::jsonb, %s, '{}', 'running', now()) "
                "on conflict (id) do update set status = 'running', finished_at = null",
                (self.flow_run_id, version_id, json.dumps(config), config_hash(config)),
            )
        return self.flow_run_id

    def stage(self, stage: str, result: StageResult, cfg: dict, started: datetime) -> None:
        stage_id = uuid.uuid4()
        knobs = {k: cfg[k] for k in KNOBS if k in cfg}
        uris: dict[str, str] = {}
        files: list[tuple[str, str, str | None, int | None]] = []
        for kind, uri in result.artifacts.items():
            path = local_artifact(uri, self.work_root)
            sha = size = None
            if path is not None:
                sha, size = sha256_and_size(path)
                if self.artifacts:
                    key = f"{self.tenant_id}/{self.flow_run_id}/{stage_id}/{kind}/{path.name}"
                    uri = self.artifacts.put(path, key)
            uris[result.artifacts[kind]] = uri
            files.append((kind, uri, sha, size))
        with self._tx():
            run = self.conn.execute
            run(
                "insert into stage_run(id, flow_run_id, stage, status, log_uri, started_at, "
                "finished_at, config_hash, metrics) "
                "values (%s, %s, %s, %s, %s, %s, now(), %s, %s::jsonb)",
                (
                    stage_id,
                    self.flow_run_id,
                    stage,
                    result.status,
                    uris.get(result.log_uri, result.log_uri),
                    started,
                    config_hash(knobs),
                    json.dumps(result.metrics),
                ),
            )
            for kind, uri, sha, size in files:
                run(
                    "insert into artifact(id, stage_run_id, kind, uri, sha256, bytes) "
                    "values (%s, %s, %s, %s, %s, %s)",
                    (uuid.uuid4(), stage_id, kind, uri, sha, size),
                )
            for v in result.violations[:MAX_VIOLATIONS]:
                run(
                    "insert into violation(stage_run_id, kind, rule, severity, bbox, message) "
                    "values (%s, %s, %s, %s, %s::jsonb, %s)",
                    (
                        stage_id,
                        _text(v.get("kind")),
                        _text(v.get("rule")),
                        _text(v.get("severity")),
                        None if v.get("bbox") is None else json.dumps(v["bbox"]),
                        _text(v.get("message")),
                    ),
                )
            if result.tool_version:
                run(
                    "update flow_run set tool_versions = tool_versions || %s::jsonb where id = %s",
                    (json.dumps({stage: result.tool_version}), self.flow_run_id),
                )

    def finish(self, *, ok: bool, best_config_hash: str | None) -> None:
        """Close the run. `ppa_metric` comes from the place_route call of the tuner's best trial."""
        with self._tx():
            run = self.conn.execute
            run(
                "update flow_run set status = %s, finished_at = now() where id = %s",
                ("done" if ok else "failed", self.flow_run_id),
            )
            row = run(
                "select metrics from stage_run where flow_run_id = %s and stage = 'place_route' "
                "and config_hash = %s order by finished_at desc limit 1",
                (self.flow_run_id, best_config_hash),
            ).fetchone()
            if row is None:
                return
            m = row[0]
            drc, lvs = m.get("drc_count"), m.get("lvs_clean")
            run(
                "insert into ppa_metric(flow_run_id, wns_ns, tns_ns, area_um2, power_mw, "
                "utilization, drc_count, lvs_clean) values (%s, %s, %s, %s, %s, %s, %s, %s) "
                "on conflict (flow_run_id) do update set wns_ns = excluded.wns_ns, "
                "tns_ns = excluded.tns_ns, area_um2 = excluded.area_um2, "
                "power_mw = excluded.power_mw, utilization = excluded.utilization, "
                "drc_count = excluded.drc_count, lvs_clean = excluded.lvs_clean",
                (
                    self.flow_run_id,
                    m.get("wns_ns"),
                    m.get("tns_ns"),
                    m.get("area_um2"),
                    m.get("power_mw"),
                    m.get("utilization"),
                    None if drc is None else int(drc),
                    None if lvs is None else lvs == 1.0,
                ),
            )


class RecordingBackend:
    """A FlowBackend that records every stage result. Results pass through unchanged (tools need the local paths)."""

    def __init__(self, inner: Any, store: FlowStore) -> None:
        self._inner, self._store = inner, store

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name not in STAGES:
            return attr
        return self._recorded(name, attr)

    def _recorded(self, stage: str, fn: Callable[..., StageResult]) -> Callable[..., StageResult]:
        def call(*args: Any, **kwargs: Any) -> StageResult:
            started = datetime.now(UTC)
            result = fn(*args, **kwargs)
            cfg = kwargs.get("cfg", args[-1] if args else {})
            try:
                self._store.stage(stage, result, cfg, started)
            except Exception as e:
                raise RecordError(f"could not record {stage}: {type(e).__name__}") from e
            return result

        return call
