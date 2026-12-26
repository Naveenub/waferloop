"""Temporal wrapper for one (block, pdk) design run (blueprint section 10).

One workflow = one run of the design graph through `eval.runner.PipelineRunner`, one activity per graph stage (synth,
tune, ...), each with a timeout, a heartbeat, and bounded retries. Graph state lives in the LangGraph checkpointer
(Postgres with `tenant_id` + WL_APP_PG_URL, else this worker's memory), so a retry resumes at the failed stage instead
of rerunning the flow. The LangGraph loops keep their own attempt caps inside a stage; Temporal retries only cover
infrastructure failures (worker crash, sandbox or gateway outage), so a rejected design is a result, never a retry. A
later stage that finds no checkpoint (memory mode, worker restarted) restarts the workflow from stage one.

Human gates: the API sends an `approval` signal after it has written the decision to the audit log (the record). The
workflow keeps the first decision per gate (`spec`, `release`). A `spec` rejection stops the run before its next stage,
and a run rejected during its last stage is reported as rejected.
With `release` in `BlockRequest.gates` the workflow stays open after the flow finishes, serves the result through the
`flow_state` query, and waits up to RELEASE_WAIT for the release decision; the decisions are returned under `approvals`.

Idempotency: the workflow id is the run key. Submitting the same key twice attaches to the existing run instead of
starting a second  one, and the work directory is keyed by it, so a retry rewrites its own files only.

  python -m design_wf.workflow worker    # server: WL_TEMPORAL_ADDR, default localhost:7233
  python -m design_wf.workflow submit <suite.yaml> <block> <pdk>
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():  # activity-only code, not sandboxed workflow code
    from adapters.open.artifact_store import store_from_env
    from data.flow_store import FlowStore, RecordingBackend, UnknownTenant

TASK_QUEUE = "wl-design"
GATES = ("spec", "release")
DECISIONS = ("approved", "rejected")
RELEASE_WAIT = timedelta(days=7)  # an undecided release gate ends the run without a decision
NAMESPACE = "waferloop"  # DEFAULT_NAMESPACE in infra/k3s/temporal.yaml
_KEY = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")


@dataclass
class BlockRequest:
    block: dict  # a suite block (eval/suites/*.yaml)
    pdk: str
    run_key: str  # idempotency key; also the work-dir name
    tenant_id: str | None = (
        None  # with WL_APP_PG_URL: log agent_step rows and checkpoint graph state
    )
    gates: list[str] = field(default_factory=list)  # gates the run waits for; only "release" blocks
    tenant: str | None = None  # tenant name; with `project` and WL_APP_PG_URL: store flow results
    project: str | None = None


@dataclass
class ApprovalSignal:
    gate: str  # spec | release
    decision: str  # approved | rejected
    by: str
    reason: str | None = None


def run_key(suite_sha256: str, block: str, pdk: str) -> str:
    """Same suite bytes + block + pdk -> same key, so a resubmit finds the existing run."""
    return f"design-{suite_sha256[:12]}-{block}-{pdk}"


_MEM: Any = None  # ponytail: never evicted – add delete_thread if workers run long


def _memory_persist(key: str) -> tuple[Any, Any]:
    global _MEM  # noqa: PLW0603
    if _MEM is None:
        from langgraph.checkpoint.memory import InMemorySaver

        _MEM = InMemorySaver()
    return None, _MEM


def _run_stage(req: BlockRequest, first: bool) -> dict:
    from pathlib import Path

    from eval.cli_runner import default_runner

    if not _KEY.match(req.run_key):
        raise ApplicationError("bad run_key", non_retryable=True)
    from tools.obs.metrics import FLOW_RUNS

    runner = default_runner()
    runner.work_root = Path(runner.work_root) / req.run_key
    runner.work_root.mkdir(parents=True, exist_ok=True)
    # Tool jobs go under the backend root: align it, or the API lists no artifacts.
    runner.backend.work_root = runner.work_root.resolve()
    close = store = conn = None
    runner.persist = _memory_persist
    if req.tenant_id and os.environ.get("WL_APP_PG_URL"):
        from agents.graphs.persist import pg_persist

        runner.persist, close = pg_persist(os.environ["WL_APP_PG_URL"], req.tenant_id)
    try:
        if req.tenant and req.project and os.environ.get("WL_APP_PG_URL"):
            conn, store = _result_store(req, runner.work_root.resolve())
            store.start(req.project, req.run_key, req.block, req.pdk)
            runner.backend = RecordingBackend(runner.backend, store)
        out = runner.step(req.block, req.pdk, first=first)
        res = out.pop("result")
        if res is not None:
            if store:
                store.finish(
                    ok=res.flow_ok and not res.stop_reason, best_config_hash=res.config_hash
                )          
            # Completed runs only: an infra error is retried and counted once it finishes.
            FLOW_RUNS.labels(res.pdk, "success" if res.flow_ok else "failure").inc()
            out["result"] = asdict(res)
        return out
    except UnknownTenant as e:
        raise ApplicationError(str(e), non_retryable=True) from e
    except (KeyError, ValueError) as e:  # malformed block or unknown pdk: retrying cannot help
        raise ApplicationError(f"bad request: {e}", non_retryable=True) from e
    finally:
        if close:
            close()
        if conn:
            conn.close()


def _result_store(req: BlockRequest, work_root: Any) -> tuple[Any, FlowStore]:
    import psycopg

    conn = psycopg.connect(os.environ["WL_APP_PG_URL"], autocommit=True)
    try:
        artifacts = store_from_env(req.tenant)
        return conn, FlowStore(conn, req.tenant, work_root=work_root, artifacts=artifacts)
    except Exception:
        conn.close()
        raise


@activity.defn
async def run_stage(req: BlockRequest, first: bool) -> dict:
    from tools.obs.metrics import observe_workflow_start

    info = activity.info()
    if first and info.attempt == 1:  # a retry's wait is backoff, not start latency
        observe_workflow_start(info.scheduled_time, info.started_time)
    task = asyncio.create_task(asyncio.to_thread(_run_stage, req, first))
    while not task.done():
        activity.heartbeat()
        await asyncio.wait({task}, timeout=30)
    return task.result()


@workflow.defn
class DesignBlockWorkflow:
    def __init__(self) -> None:
        self._decisions: dict[str, ApprovalSignal] = {}
        self._flow: dict | None = (
            None  # the finished flow's result, while a release decision is awaited
        )

    @workflow.signal
    def approval(self, sig: ApprovalSignal) -> None:
        """A human decision, already in the audit log. The first one per gate stands; unknown values are ignored."""
        if sig.gate in GATES and sig.decision in DECISIONS:
            self._decisions.setdefault(sig.gate, sig)

    @workflow.query
    def flow_state(self) -> dict:
        return {
            "finished": self._flow is not None,
            "flow_ok": (self._flow or {}).get("flow_ok"),
            "result": self._flow,
        }

    def _result(self, base: dict, cost: float) -> dict:
        out = {**base, "cost_usd": cost}
        if self._decisions:
            out["approvals"] = {
                g: {
                    "decision": d.decision,
                    "by": d.by,
                    **({"reason": d.reason} if d.reason else {}),
                }
                for g, d in self._decisions.items()
            }
        return out

    def _spec_rejected(self) -> bool:
        spec = self._decisions.get("spec")
        return spec is not None and spec.decision == "rejected"

    @workflow.run
    async def run(self, req: BlockRequest) -> dict:
        first, cost = True, 0.0
        while True:  # one activity per graph node; each call runs the next node
            if self._spec_rejected():  # a human stopped the run
                return self._result(
                    {"name": req.block.get("name"), "flow_ok": False, "rejected": "spec"}, cost
                )
            out = await workflow.execute_activity(
                run_stage,
                args=[req, first],
                start_to_close_timeout=timedelta(hours=4),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    initial_interval=timedelta(seconds=30),
                    backoff_coefficient=2.0,
                    non_retryable_error_types=["PermissionError"],
                ),
            )
            if out["lost"]:  # checkpoint gone with its worker: start over from the first stage
                first = True
                continue
            first, cost = False, cost + out["cost_usd"]
            if out["done"]:
                if self._spec_rejected():  # rejected while the last stage was running
                    continue
                if "release" in req.gates:
                    self._flow = self._result(out["result"], cost)
                    try:
                        await workflow.wait_condition(
                            lambda: "release" in self._decisions, timeout=RELEASE_WAIT
                        )
                    except TimeoutError:
                        pass
                return self._result(out["result"], cost)


async def connect() -> Client:
    return await Client.connect(
        os.environ.get("WL_TEMPORAL_ADDR", "localhost:7233"),
        namespace=os.environ.get("WL_TEMPORAL_NAMESPACE") or NAMESPACE,
    )


async def submit(client: Client, req: BlockRequest) -> dict:
    return await client.execute_workflow(
        DesignBlockWorkflow.run,
        req,
        id=req.run_key,
        task_queue=TASK_QUEUE,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
    )


async def serve(client: Client) -> None:
    from tools.obs.metrics import serve_from_env

    serve_from_env()
    await Worker(
        client, task_queue=TASK_QUEUE, workflows=[DesignBlockWorkflow], activities=[run_stage]
    ).run()


def main(argv: list[str]) -> int:
    if argv[:1] == ["worker"]:
        asyncio.run(_with_client(serve))
        return 0
    if len(argv) == 4 and argv[0] == "submit":
        from pathlib import Path

        from eval.harness import load_suite

        cfg = load_suite(Path(argv[1]))
        block = next((b for b in cfg["blocks"] if b.get("name") == argv[2]), None)
        if block is None:
            print(f"no block {argv[2]!r} in {argv[1]}", file=sys.stderr)
            return 2
        req = BlockRequest(block, argv[3], run_key(cfg["sha256"], argv[2], argv[3]))
        print(asyncio.run(_with_client(lambda c: submit(c, req))))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


async def _with_client(fn):  # type: ignore[no-untyped-def]
    return await fn(await connect())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
