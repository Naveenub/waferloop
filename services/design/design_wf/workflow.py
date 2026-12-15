"""Temporal wrapper for one (block, pdk) design run (blueprint section 10).

One workflow = one run of the design graph through `eval.runner.PipelineRunner`, executed as a single activity with a 
timeout, a heartbeat, and bounded retries. The LangGraph loops keep their own attempt caps inside the activity; Temporal 
retries only cover infrastructure failures (worker crash, sandbox or gateway outage), so a design that is simply 
rejected is a result, never a retry. Per-stage activities (separate synth / P&R / signoff steps) are not split out yet.

Idempotency: the workflow id is the run key. Submitting the same key twice attaches to the existing run instead of starting 
a second  one, and the work directory is keyed by it, so a retry rewrites its own files only.

  python -m design_wf.workflow worker    # server: WL_TEMPORAL_ADDR, default localhost:7233
  python -m design_wf.workflow submit <suite.yaml> <block> <pdk>
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

TASK_QUEUE = "wl-design"
NAMESPACE = "default"
_KEY = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")


@dataclass
class BlockRequest:
    block: dict  # a suite block (eval/suites/*.yaml)
    pdk: str
    run_key: str  # idempotency key; also the work-dir name
    tenant_id: str | None = None  # with WL_APP_PG_URL: log agent_step rows and checkpoint graph state


def run_key(suite_sha256: str, block: str, pdk: str) -> str:
    """Same suite bytes + block + pdk -> same key, so a resubmit finds the existing run."""
    return f"design-{suite_sha256[:12]}-{block}-{pdk}"


def _run_block(req: BlockRequest) -> dict:
    from pathlib import Path

    from eval.cli_runner import default_runner

    if not _KEY.match(req.run_key):
        raise ApplicationError("bad run_key", non_retryable=True)
    from tools.obs.metrics import FLOW_RUNS
  
    runner = default_runner()
    runner.work_root = Path(runner.work_root) / req.run_key
    runner.work_root.mkdir(parents=True, exist_ok=True)
    close = None
    if req.tenant_id and os.environ.get("WL_APP_PG_URL"):
        from agents.graphs.persist import pg_persist

        runner.persist, close = pg_persist(os.environ["WL_APP_PG_URL"], req.tenant_id)
    try:
        res = runner.run(req.block, req.pdk)
        # Completed runs only: an infra error is retried by Temporal and counted once it finishes.
        FLOW_RUNS.labels(res.pdk, "success" if res.flow_ok else "failure").inc()
        return asdict(res)
    except (KeyError, ValueError) as e:  # malformed block or unknown pdk: retrying cannot help
        raise ApplicationError(f"bad request: {e}", non_retryable=True) from e
    finally:
        if close:
            close()


@activity.defn
async def run_block(req: BlockRequest) -> dict:
    from tools.obs.metrics import observe_workflow_start

    info = activity.info()
    if info.attempt == 1:  # a retry's wait is backoff, not start latency
        observe_workflow_start(info.scheduled_time, info.started_time)  
    task = asyncio.create_task(asyncio.to_thread(_run_block, req))
    while not task.done():
        activity.heartbeat()
        await asyncio.wait({task}, timeout=30)
    return task.result()


@workflow.defn
class DesignBlockWorkflow:
    @workflow.run
    async def run(self, req: BlockRequest) -> dict:
        return await workflow.execute_activity(
            run_block,
            req,
            start_to_close_timeout=timedelta(hours=4),
            heartbeat_timeout=timedelta(minutes=2),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=30),
                backoff_coefficient=2.0,
                non_retryable_error_types=["PermissionError"],
            ),
        )


async def connect() -> Client:
    return await Client.connect(
        os.environ.get("WL_TEMPORAL_ADDR", "localhost:7233"), namespace=NAMESPACE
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
        client, task_queue=TASK_QUEUE, workflows=[DesignBlockWorkflow], activities=[run_block]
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
