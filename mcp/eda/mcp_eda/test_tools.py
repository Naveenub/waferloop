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


# ---- pen test PT-10: host paths named in a request must stay inside the approved roots -------------
import os  # noqa: E402

from mcp_eda.tools import guard_from_env, make_path_guard  # noqa: E402


class _Spy:
    def __init__(self):
        self.called = False

    def lint(self, rtl, top, cfg):
        self.called = True
        return StageResult(status="ok", exit_code=0)

    def lvs(self, gds, netlist, cfg):
        self.called = True
        return StageResult(status="ok", exit_code=0)


def _roots(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    (root / "a.v").write_text("module a; endmodule\n")
    return root


def _lint(spy, guard, rtl, cfg=None):
    return dispatch(
        spy, "rtl", "lint", {"rtl": rtl, "top": "a", "cfg": cfg or {}},
        authorize=lambda *_: True, guard=guard,
    )  # fmt: skip


def test_pentest_paths_outside_roots_are_refused(tmp_path):
    root = _roots(tmp_path)
    (tmp_path / "secret.v").write_text("secret")
    (root / "link.v").symlink_to(tmp_path / "secret.v")
    (root / "dirlink").symlink_to(tmp_path, target_is_directory=True)
    guard = make_path_guard([root])
    spy = _Spy()
    evil = [
        ["/etc/passwd"], [str(tmp_path / "secret.v")], [f"file://{tmp_path}/secret.v"],
        [f"{root}/../secret.v"], [str(root / "link.v")], [str(root / "dirlink" / "secret.v")],
        [str(root) + "-sibling/a.v"], [str(root / "a.v"), "/etc/shadow"], ["a\0.v"],
    ]  # fmt: skip
    for rtl in evil:
        with pytest.raises(PermissionError):
            _lint(spy, guard, rtl)
    for inc in ("/", str(tmp_path), str(os.path.expanduser("~")), f"{root}/.."):
        with pytest.raises(PermissionError):
            _lint(spy, guard, [str(root / "a.v")], {"include_dirs": [inc]})
    assert not spy.called
    assert _lint(spy, guard, [str(root / "a.v")], {"include_dirs": [str(root)]}).status == "ok"
    assert _lint(spy, guard, [f"file://{root}/a.v"]).status == "ok"


def test_pentest_no_roots_means_no_paths(tmp_path):
    with pytest.raises(PermissionError):
        _lint(_Spy(), make_path_guard([]), [str(_roots(tmp_path) / "a.v")])
    with pytest.raises(RuntimeError):
        guard_from_env({})
    with pytest.raises(RuntimeError):
        guard_from_env({"WL_MCP_PATH_ROOTS": "  "})


def test_pentest_every_path_argument_is_guarded(tmp_path):
    """A tool added to TOOL_SCHEMAS with a path-like argument but no PATH_ARGS entry is a bypass."""
    from mcp_eda.tools import PATH_ARGS, TOOL_SCHEMAS

    for tool, schema in TOOL_SCHEMAS.items():
        pathish = {k for k in schema if k not in ("cfg", "top")}
        assert pathish == set(PATH_ARGS[tool]), tool
    root = _roots(tmp_path)
    with pytest.raises(PermissionError):
        dispatch(
            _Spy(), "x", "lvs", {"gds": str(root / "a.v"), "netlist": "/etc/passwd", "cfg": {}},
            authorize=lambda *_: True, guard=make_path_guard([root]),
        )  # fmt: skip


def test_pentest_hostile_argument_types_are_value_errors():
    ok = lambda *_: True  # noqa: E731
    bad = [
        {"rtl": "a.v", "top": "a", "cfg": {}}, {"rtl": [], "top": "a", "cfg": {}},
        {"rtl": [1], "top": "a", "cfg": {}}, {"rtl": ["a.v"], "top": ["a"], "cfg": {}},
        {"rtl": ["a.v"], "top": "a", "cfg": []}, {"rtl": ["a.v"] * 2000, "top": "a", "cfg": {}},
        {"rtl": ["a.v"], "top": "a" * 5000, "cfg": {}},
        {"rtl": ["a.v"], "top": "a", "cfg": {"include_dirs": "/"}},
    ]  # fmt: skip
    for args in bad:
        with pytest.raises(ValueError):
            dispatch(_Spy(), "rtl", "lint", args, authorize=ok)
    for args in (["rtl"], "rtl", None):
        with pytest.raises(ValueError):
            dispatch(_Spy(), "rtl", "lint", args, authorize=ok)


def test_pentest_unpermitted_caller_learns_nothing_about_the_schema():
    with pytest.raises(PermissionError):
        dispatch(_Spy(), "rtl", "lint", {"junk": 1})  # default deny, schema not checked first
