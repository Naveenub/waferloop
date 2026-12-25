import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("temporalio")

import design_wf.workflow as wf  # noqa: E402
from temporalio.exceptions import ApplicationError  # noqa: E402

from eval.harness import BlockResult  # noqa: E402


class FakeRunner:
    def __init__(self, tmp, exc=None):
        self.work_root, self.exc, self.seen = tmp, exc, None
        self.backend = SimpleNamespace(work_root=tmp)

    def run(self, block, pdk):
        self.seen = (block["name"], pdk)
        if self.exc:
            raise self.exc
        return BlockResult(
            name=block["name"], pdk=pdk, flow_ok=True, drc_clean=True, lvs_clean=True
        )

    def step(self, block, pdk, *, first):  # one stage: the whole fake flow
        return {"done": True, "lost": False, "cost_usd": 0.5, "result": self.run(block, pdk)}


def _patch(monkeypatch, runner):
    import eval.cli_runner as cli

    monkeypatch.setattr(cli, "default_runner", lambda: runner)


def test_activity_returns_result_dict_and_keys_workdir_by_run_key(tmp_path, monkeypatch):
    r = FakeRunner(tmp_path)
    _patch(monkeypatch, r)
    out = wf._run_stage(wf.BlockRequest({"name": "alu"}, "sky130", "design-abc-alu-sky130"), True)
    out = out["result"]
    assert out["name"] == "alu" and out["flow_ok"] and out["pdk"] == "sky130"
    assert (tmp_path / "design-abc-alu-sky130").is_dir()
    assert r.backend.work_root == (tmp_path / "design-abc-alu-sky130").resolve()


def test_bad_run_key_and_bad_block_are_not_retried(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path, KeyError("name")))
    with pytest.raises(ApplicationError) as e:
        wf._run_stage(wf.BlockRequest({"name": "x"}, "sky130", "ok-key"), True)
    assert e.value.non_retryable
    with pytest.raises(ApplicationError) as e:
        wf._run_stage(wf.BlockRequest({"name": "x"}, "sky130", "../escape"), True)
    assert e.value.non_retryable


def test_infra_errors_propagate_so_temporal_retries(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path, OSError("docker down")))
    with pytest.raises(OSError):
        wf._run_stage(wf.BlockRequest({"name": "x"}, "sky130", "k"), True)


def test_run_key_is_stable_and_pdk_specific():
    a = wf.run_key("a" * 64, "alu", "sky130")
    assert a == wf.run_key("a" * 64, "alu", "sky130") != wf.run_key("a" * 64, "alu", "gf180")
    assert wf._KEY.match(a)


def test_workflow_end_to_end_with_temporal_test_server(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path))
    first, again = asyncio.run(_e2e())
    assert first["name"] == "alu" and first["cost_usd"] == 0.5 and again == first


async def _e2e():
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    try:
        env = await WorkflowEnvironment.start_time_skipping()
    except Exception as e:  # the test server binary is downloaded on first use
        pytest.skip(f"temporal test server unavailable: {e}")
    async with env:
        async with Worker(
            env.client,
            task_queue=wf.TASK_QUEUE,
            workflows=[wf.DesignBlockWorkflow],
            activities=[wf.run_stage],
        ):
            req = wf.BlockRequest({"name": "alu"}, "sky130", "k1")
            first = await wf.submit(env.client, req)
            again = await wf.submit(env.client, req)  # same key: attaches, does not rerun
    return first, again


def test_flow_runs_counted_per_pdk_and_status(tmp_path, monkeypatch):
    pytest.importorskip("prometheus_client")
    from tools.obs.metrics import FLOW_RUNS

    def n(pdk, status):
        return FLOW_RUNS.labels(pdk, status)._value.get()  # noqa: SLF001

    ok0, bad0 = n("sky130", "success"), n("gf180", "failure")
    _patch(monkeypatch, FakeRunner(tmp_path))
    wf._run_stage(wf.BlockRequest({"name": "alu"}, "sky130", "k1"), True)
    assert n("sky130", "success") == ok0 + 1

    class Failing(FakeRunner):
        def run(self, block, pdk):
            return BlockResult(name=block["name"], pdk=pdk, flow_ok=False)

    _patch(monkeypatch, Failing(tmp_path))
    wf._run_stage(wf.BlockRequest({"name": "alu"}, "gf180", "k2"), True)
    assert n("gf180", "failure") == bad0 + 1


def test_workflow_runs_one_activity_per_stage_and_restarts_when_a_checkpoint_is_lost(tmp_path):
    calls, script = (
        [],
        iter(
            [
                {"done": False, "lost": False, "cost_usd": 0.1, "result": None},
                {"done": False, "lost": True, "cost_usd": 0.0, "result": None},  # worker restarted
                {"done": False, "lost": False, "cost_usd": 0.2, "result": None},
                {"done": True, "lost": False, "cost_usd": 0.3, "result": {"name": "alu"}},
            ]
        ),
    )
    out = asyncio.run(_staged(calls, script))
    assert [c for c in calls] == [True, False, True, False]  # `first` flag per activity call
    assert out == {"name": "alu", "cost_usd": pytest.approx(0.6)}


async def _staged(calls, script):
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    @activity.defn(name="run_stage")
    async def fake(req: wf.BlockRequest, first: bool) -> dict:
        calls.append(first)
        return next(script)

    try:
        env = await WorkflowEnvironment.start_time_skipping()
    except Exception as e:
        pytest.skip(f"temporal test server unavailable: {e}")
    async with (
        env,
        Worker(
            env.client,
            task_queue=wf.TASK_QUEUE,
            workflows=[wf.DesignBlockWorkflow],
            activities=[fake],
        ),
    ):
        return await wf.submit(env.client, wf.BlockRequest({"name": "alu"}, "sky130", "k3"))


def _gated(decisions, gates, script):
    """Run the workflow with a fake stage; send `decisions` (ApprovalSignal) before asking for the result."""

    async def go():
        from temporalio import activity
        from temporalio.testing import WorkflowEnvironment
        from temporalio.worker import Worker

        calls = []

        @activity.defn(name="run_stage")
        async def fake(req: wf.BlockRequest, first: bool) -> dict:
            calls.append(first)
            return next(script)

        try:
            env = await WorkflowEnvironment.start_time_skipping()
        except Exception as e:
            pytest.skip(f"temporal test server unavailable: {e}")
        async with env:
            # Start and signal before any worker polls, so the decisions precede the first stage.
            h = await env.client.start_workflow(
                wf.DesignBlockWorkflow.run,
                wf.BlockRequest({"name": "alu"}, "sky130", "k4", gates=gates),
                id="k4",
                task_queue=wf.TASK_QUEUE,
            )
            for d in decisions:
                await h.signal(wf.DesignBlockWorkflow.approval, d)
            async with Worker(
                env.client,
                task_queue=wf.TASK_QUEUE,
                workflows=[wf.DesignBlockWorkflow],
                activities=[fake],
            ):
                return await h.result(), len(calls)

    return asyncio.run(go())


def _stage(done, ok=True):
    return {
        "done": done,
        "lost": False,
        "cost_usd": 0.1,
        "result": {"name": "alu", "flow_ok": ok} if done else None,
    }


def test_release_decision_ends_the_wait_and_is_returned():
    sig = wf.ApprovalSignal("release", "approved", "boss", "clean")
    again = wf.ApprovalSignal("release", "rejected", "eve", "late")  # the first decision stands
    out, _ = _gated([sig, again], ["release"], iter([_stage(True)]))
    assert out["flow_ok"] is True and out["approvals"] == {
        "release": {"decision": "approved", "by": "boss", "reason": "clean"}
    }


def test_undecided_release_gate_times_out_without_a_decision():
    out, _ = _gated(
        [], ["release"], iter([_stage(True)])
    )  # time-skipping server runs out RELEASE_WAIT
    assert out["name"] == "alu" and "approvals" not in out


def test_spec_rejection_stops_the_run_before_its_next_stage():
    sig = wf.ApprovalSignal("spec", "rejected", "boss", "wrong block")
    out, calls = _gated([sig], [], iter([_stage(True)]))
    assert (
        out["rejected"] == "spec"
        and out["flow_ok"] is False
        and out["approvals"]["spec"]["by"] == "boss"
    )
    assert calls == 0


def test_spec_rejection_during_the_last_stage_still_rejects_the_run():
    out = asyncio.run(_reject_mid_stage())
    assert out["rejected"] == "spec" and out["flow_ok"] is False
    assert out["cost_usd"] == pytest.approx(0.1)  # the stage that ran is still charged


async def _reject_mid_stage():
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    try:
        env = await WorkflowEnvironment.start_time_skipping()
    except Exception as e:
        pytest.skip(f"temporal test server unavailable: {e}")
    async with env:

        @activity.defn(name="run_stage")
        async def fake(req: wf.BlockRequest, first: bool) -> dict:
            sig = wf.ApprovalSignal("spec", "rejected", "boss", "wrong block")
            await env.client.get_workflow_handle("k5").signal(wf.DesignBlockWorkflow.approval, sig)
            return _stage(True)

        async with Worker(
            env.client,
            task_queue=wf.TASK_QUEUE,
            workflows=[wf.DesignBlockWorkflow],
            activities=[fake],
        ):
            return await wf.submit(env.client, wf.BlockRequest({"name": "alu"}, "sky130", "k5"))


def test_unknown_gate_or_decision_signals_are_ignored():
    bad = [wf.ApprovalSignal("deploy", "approved", "x"), wf.ApprovalSignal("spec", "maybe", "x")]
    out, calls = _gated(bad, [], iter([_stage(True)]))
    assert calls == 1 and "approvals" not in out and "rejected" not in out
