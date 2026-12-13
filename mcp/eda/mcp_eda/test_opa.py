import json
import shutil
import subprocess
from pathlib import Path

import pytest
from agents.policy import ALLOWED_TOOLS, Policy
from audit_log import verify

from mcp_eda.opa import export_data, opa_authorizer, remote_from_env
from mcp_eda.server import make_authorizer

POLICY_DIR = Path(__file__).resolve().parents[1] / "policy"
YES = lambda *_: {"result": True}  # noqa: E731
NO = lambda *_: {"result": False}  # noqa: E731


def test_committed_opa_data_matches_policy():
    assert json.loads((POLICY_DIR / "data.json").read_text()) == export_data()


def test_opa_authorizer_fails_closed():
    assert opa_authorizer("http://opa", "rtl", post=YES)("rtl", "lint", {})
    for bad in ({}, {"result": "true"}, {"result": 1}, [], None):
        assert not opa_authorizer("http://opa", "rtl", post=lambda *_, b=bad: b)("rtl", "lint", {})

    def boom(*_):
        raise TimeoutError

    assert not opa_authorizer("http://opa", "rtl", post=boom)("rtl", "lint", {})


def test_opa_gets_argument_names_not_values():
    seen = {}
    opa_authorizer("http://opa/", "rtl", post=lambda u, b, t: seen.update(u=u, b=b) or {})(
        "rtl", "lint", {"rtl": ["secret.v"], "top": "t"}
    )
    assert seen["u"] == "http://opa/v1/data/waferloop/eda/allow"
    assert "secret.v" not in json.dumps(seen["b"])
    assert seen["b"]["input"]["arg_names"] == ["rtl", "top"]


def test_server_needs_pin_opa_and_local_policy():
    env = {"WL_OPA_URL": "http://opa"}
    assert make_authorizer("rtl", env, YES)("rtl", "lint", {})
    assert not make_authorizer("rtl", env, YES)("rtl", "place_route", {})  # local says no
    assert not make_authorizer("rtl", env, YES)("flow_tuner", "place_route", {})  # not the pin
    assert not make_authorizer("rtl", env, NO)("rtl", "lint", {})  # OPA says no
    assert make_authorizer("rtl", {}, NO)("rtl", "lint", {})  # dev: local only


def test_opa_required_refuses_to_start_without_url():
    for v in ("1", "true", "yes", "on"):
        with pytest.raises(RuntimeError):
            make_authorizer("rtl", {"WL_OPA_REQUIRED": v})
    with pytest.raises(RuntimeError):
        make_authorizer("rtl", {"WL_OPA_REQUIRED": "ture"})
    assert remote_from_env(env={"WL_OPA_REQUIRED": "0"}) is None


def test_opa_denial_does_not_use_up_the_cap():
    pol = Policy(caps={"lint": 1}, remote=lambda *_: False)
    assert not pol.authorize("rtl", "lint", {})
    pol.remote = lambda *_: True
    assert pol.authorize("rtl", "lint", {}) and not pol.authorize("rtl", "lint", {})


def test_graph_policy_from_env_uses_opa():
    seen = []
    pol = Policy.from_env({"WL_OPA_URL": "http://opa"}, post=lambda u, b, t: seen.append(b) or NO())
    assert not pol.authorize("rtl", "lint", {})
    assert seen[0]["input"]["agent"] == seen[0]["input"]["pinned"] == "rtl"
    assert pol.denied == [("rtl", "lint", "opa denied")]
    with pytest.raises(RuntimeError):
        Policy.from_env({"WL_OPA_REQUIRED": "1"})


def test_decisions_are_audited(tmp_path):
    log = tmp_path / "audit.jsonl"
    auth = make_authorizer("rtl", {"WL_AUDIT_PATH": str(log)})
    auth("rtl", "lint", {"top": "t"})
    auth("rtl", "place_route", {})
    ok, n, _ = verify(log)
    assert ok and n == 2
    text = log.read_text()
    assert '"outcome": "allow"' in text and '"outcome": "deny"' in text and "mcp.eda.call" in text


@pytest.mark.skipif(shutil.which("opa") is None, reason="opa binary not installed")
def test_rego_policy_matches_allowed_tools_with_real_opa():
    r = subprocess.run(["opa", "test", str(POLICY_DIR)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    tools = {t for ts in ALLOWED_TOOLS.values() for t in ts} | {"sta", "drc"}
    for agent, allowed in ALLOWED_TOOLS.items():
        for tool in tools:
            inp = json.dumps({"agent": agent, "pinned": agent, "tool": tool})
            out = subprocess.run(
                ["opa", "eval", "-f", "raw", "-d", str(POLICY_DIR), "-I", "data.waferloop.eda.allow"],
                input=inp, capture_output=True, text=True,
            )  # fmt: skip
            assert out.stdout.strip() == str(tool in allowed).lower(), (agent, tool)
