import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from audit_log import AuditLog, verify

from mcp_fab.opa import build_authorizer, export_data, opa_authorizer
from mcp_fab.policy import POLICY

POLICY_DIR = Path(__file__).resolve().parents[1] / "policy"


def test_committed_opa_data_matches_policy():
    assert json.loads((POLICY_DIR / "data.json").read_text()) == export_data()


def test_opa_authorizer_fails_closed():
    ok = opa_authorizer("http://opa", "sop_copilot", post=lambda *_: {"result": True})
    assert ok("sop_copilot", "sop_search", {"question": "x"})
    for bad in ({}, {"result": "true"}, {"result": 1}, [], None):
        deny = opa_authorizer("http://opa", "sop_copilot", post=lambda *_, b=bad: b)
        assert not deny("sop_copilot", "sop_search", {})

    def boom(*_):
        raise TimeoutError

    assert not opa_authorizer("http://opa", "sop_copilot", post=boom)(
        "sop_copilot", "sop_search", {}
    )


def test_opa_gets_argument_names_not_values():
    seen = {}
    opa_authorizer("http://opa/", "sop_copilot", post=lambda u, b, t: seen.update(u=u, b=b) or {})(
        "sop_copilot", "sop_search", {"question": "secret recipe"}
    )
    assert seen["u"] == "http://opa/v1/data/waferloop/fab/allow"
    assert "secret recipe" not in json.dumps(seen["b"])
    assert seen["b"]["input"]["arg_names"] == ["question"]


def test_both_local_and_opa_must_allow():
    yes = lambda *_: {"result": True}  # noqa: E731
    env = {"WL_OPA_URL": "http://opa"}
    assert build_authorizer("sop_copilot", env, post=yes)("sop_copilot", "sop_search", {})
    # OPA says yes but local pinned policy says no
    assert not build_authorizer("sop_copilot", env, post=yes)("sop_copilot", "spc_evaluate", {})
    assert not build_authorizer("sop_copilot", env, post=yes)("fab_analyst", "sop_search", {})
    # local says yes but OPA says no
    assert not build_authorizer("sop_copilot", env, post=lambda *_: {"result": False})(
        "sop_copilot", "sop_search", {}
    )


def test_opa_required_refuses_to_start_without_url():
    with pytest.raises(RuntimeError):
        build_authorizer("sop_copilot", {"WL_OPA_REQUIRED": "1"})
    assert build_authorizer("sop_copilot", {})("sop_copilot", "sop_search", {})  # dev: local only


def test_decisions_are_audited(tmp_path):
    env = {"WL_AUDIT_PATH": str(tmp_path / "audit.jsonl")}
    auth = build_authorizer("sop_copilot", env)
    auth("sop_copilot", "sop_search", {"question": "x"})
    auth("sop_copilot", "spc_evaluate", {})
    ok, n, _ = verify(tmp_path / "audit.jsonl")
    assert ok and n == 2
    assert AuditLog(tmp_path / "audit.jsonl").head()[0] == 2
    lines = (tmp_path / "audit.jsonl").read_text()
    assert '"outcome": "allow"' in lines and '"outcome": "deny"' in lines


def test_real_http_roundtrip():
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"result": body["input"]["tool"] == "sop_search"}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        a = opa_authorizer(f"http://127.0.0.1:{srv.server_port}", "sop_copilot")
        assert a("sop_copilot", "sop_search", {}) and not a("sop_copilot", "spc_evaluate", {})
    finally:
        srv.shutdown()
    assert not opa_authorizer("http://127.0.0.1:9", "x", timeout=0.2)("x", "sop_search", {})


@pytest.mark.skipif(shutil.which("opa") is None, reason="opa binary not installed")
def test_rego_policy_and_unit_tests_with_real_opa():
    r = subprocess.run(["opa", "test", str(POLICY_DIR)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for agent, tools in POLICY.items():
        for tool in (
            "spc_evaluate",
            "rank_root_causes",
            "yield_attribution",
            "sop_search",
            "classify_wafer_map",
        ):
            inp = json.dumps({"agent": agent, "pinned": agent, "tool": tool})
            out = subprocess.run(
                ["opa", "eval", "-f", "raw", "-d", str(POLICY_DIR), "-I",
                 "data.waferloop.fab.allow"],
                input=inp, capture_output=True, text=True,
            )  # fmt: skip
            assert out.stdout.strip() == str(tool in tools).lower(), (agent, tool)


def test_pentest_opa_required_spellings_fail_closed():
    """PT-06: WL_OPA_REQUIRED=true used to start the server without OPA."""
    import pytest

    for v in ("1", "true", "True", "yes", "on"):
        with pytest.raises(RuntimeError):
            build_authorizer("fab_analyst", env={"WL_OPA_REQUIRED": v})
    with pytest.raises(RuntimeError):
        build_authorizer("fab_analyst", env={"WL_OPA_REQUIRED": "ture"})  # typo is an error
    for v in ("", "0", "false"):
        build_authorizer("fab_analyst", env={"WL_OPA_REQUIRED": v})
