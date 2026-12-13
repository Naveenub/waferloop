import asyncio

import pytest

pytest.importorskip("temporalio")

from temporalio.exceptions import ApplicationError  # noqa: E402

import design_wf.workflow as wf  # noqa: E402
from eval.harness import BlockResult  # noqa: E402


class FakeRunner:
    def __init__(self, tmp, exc=None):
        self.work_root, self.exc, self.seen = tmp, exc, None

    def run(self, block, pdk):
        self.seen = (block["name"], pdk)
        if self.exc:
            raise self.exc
        return BlockResult(
            name=block["name"], pdk=pdk, flow_ok=True, drc_clean=True, lvs_clean=True
        )


def _patch(monkeypatch, runner):
    import eval.cli_runner as cli

    monkeypatch.setattr(cli, "default_runner", lambda: runner)


def test_activity_returns_result_dict_and_keys_workdir_by_run_key(tmp_path, monkeypatch):
    r = FakeRunner(tmp_path)
    _patch(monkeypatch, r)
    out = wf._run_block(wf.BlockRequest({"name": "alu"}, "sky130", "design-abc-alu-sky130"))
    assert out["name"] == "alu" and out["flow_ok"] and out["pdk"] == "sky130"
    assert (tmp_path / "design-abc-alu-sky130").is_dir()


def test_bad_run_key_and_bad_block_are_not_retried(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path, KeyError("name")))
    with pytest.raises(ApplicationError) as e:
        wf._run_block(wf.BlockRequest({"name": "x"}, "sky130", "ok-key"))
    assert e.value.non_retryable
    with pytest.raises(ApplicationError) as e:
        wf._run_block(wf.BlockRequest({"name": "x"}, "sky130", "../escape"))
    assert e.value.non_retryable


def test_infra_errors_propagate_so_temporal_retries(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path, OSError("docker down")))
    with pytest.raises(OSError):
        wf._run_block(wf.BlockRequest({"name": "x"}, "sky130", "k"))


def test_run_key_is_stable_and_pdk_specific():
    a = wf.run_key("a" * 64, "alu", "sky130")
    assert a == wf.run_key("a" * 64, "alu", "sky130") != wf.run_key("a" * 64, "alu", "gf180")
    assert wf._KEY.match(a)


def test_workflow_end_to_end_with_temporal_test_server(tmp_path, monkeypatch):
    _patch(monkeypatch, FakeRunner(tmp_path))
    first, again = asyncio.run(_e2e())
    assert first["name"] == "alu" and again == first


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
            activities=[wf.run_block],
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
    wf._run_block(wf.BlockRequest({"name": "alu"}, "sky130", "k1"))
    assert n("sky130", "success") == ok0 + 1

    class Failing(FakeRunner):
        def run(self, block, pdk):
            return BlockResult(name=block["name"], pdk=pdk, flow_ok=False)

    _patch(monkeypatch, Failing(tmp_path))
    wf._run_block(wf.BlockRequest({"name": "alu"}, "gf180", "k2"))
    assert n("gf180", "failure") == bad0 + 1
