import pytest

from adapters.contract import StageResult
from mcp_eda.tools import dispatch


class Fake:
    def sta(self, db, cfg):
        return StageResult(status="ok", exit_code=0)


def test_default_policy_denies():
    with pytest.raises(PermissionError):
        dispatch(Fake(), "rtl", "sta", {"db": "x", "cfg": {}})


def test_allowed_call_dispatches():
    r = dispatch(Fake(), "flow_tuner", "sta", {"db": "x", "cfg": {}}, authorize=lambda *_: True)
    assert r.status == "ok"


def test_bad_args_rejected():
    with pytest.raises(ValueError):
        dispatch(Fake(), "a", "sta", {"db": "x"}, authorize=lambda *_: True)


def test_analog_tools_are_dispatchable():
    class A:
        def spice(self, netlist, cfg):
            return StageResult(status="ok", exit_code=0)

    r = dispatch(A(), "analog", "spice", {"netlist": "d.cir", "cfg": {}}, authorize=lambda *_: True)
    assert r.status == "ok"


def test_server_authorizer_pins_agent_and_enforces_policy():
    import inspect

    import pytest

    from mcp_eda import server

    assert "lambda *_: True" not in inspect.getsource(server)
    auth = server.make_authorizer("rtl")
    assert auth("rtl", "lint", {})
    assert not auth("rtl", "synthesize", {})  # not in rtl's list
    assert not auth("rtl_fix", "synthesize", {})  # claimed identity differs from the pinned one
    with pytest.raises(RuntimeError):
        server.make_authorizer("nobody")
