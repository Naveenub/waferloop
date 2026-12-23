"""Design endpoints with a fake Temporal client and the same stubbed auth as test_auth.py (no live Temporal/Keycloak)."""

import time
from types import SimpleNamespace

import pytest

jwt = pytest.importorskip("jwt")
pytest.importorskip("temporalio")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from temporalio.client import WorkflowExecutionStatus as S  # noqa: E402
from temporalio.service import RPCError, RPCStatusCode  # noqa: E402

from apps.api import auth, designs  # noqa: E402
from apps.api.main import app  # noqa: E402

ISS, AUD = "https://kc.test/realms/waferloop", "waferloop-api"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)
BASE = "/v1/tenants/acme/projects/demo/designs"
SPEC = {
    "block": {
        "name": "alu", "top": "alu", "source": "git:acme/alu", "rev": "a" * 40,
        "files": ["rtl/alu.v"], "clock_port": "clk", "clock_period_ns": 10.0,
    },
    "pdk": "sky130",
}  # fmt: skip


def hdr(roles=("engineer",), tenant="acme"):
    c = {"sub": "u1", "iss": ISS, "aud": AUD, "exp": time.time() + 60, "tenant_id": tenant,
         "realm_access": {"roles": list(roles)}}  # fmt: skip
    return {"Authorization": "Bearer " + jwt.encode(c, KEY, algorithm="RS256")}


class FakeHandle:
    def __init__(self, store, rid):
        self.store, self.rid = store, rid

    async def describe(self):
        if self.rid not in self.store.runs:
            raise RPCError("not found", RPCStatusCode.NOT_FOUND, b"")
        memo, status = self.store.runs[self.rid]

        async def get_memo():
            return memo

        return SimpleNamespace(memo=get_memo, status=status)

    result_ok = True

    async def signal(self, fn, arg=None):
        if self.store.signal_err is not None:
            raise self.store.signal_err
        self.store.signals.append((self.rid, arg))

    async def query(self, fn):
        if self.store.flow is None:
            raise RPCError("no handler", RPCStatusCode.INVALID_ARGUMENT, b"")
        return self.store.flow

    async def result(self):
        return {"name": "alu", "flow_ok": FakeHandle.result_ok, "pdk": "sky130"}


class FakeTemporal:
    def __init__(self):
        self.runs, self.started = {}, []
        self.signals, self.signal_err, self.flow = (
            [],
            None,
            None,
        )  # approval signals; a failure to raise; flow_state

    async def start_workflow(self, fn, req, *, id, memo, **kw):
        self.started.append((req, id, kw))
        self.runs.setdefault(id, (memo, S.RUNNING))

    def get_workflow_handle(self, rid):
        return FakeHandle(self, rid)


@pytest.fixture
def tc(monkeypatch, tmp_path):
    monkeypatch.setenv("WL_OIDC_ISSUER", ISS)
    monkeypatch.delenv("WL_OIDC_AUDIENCE", raising=False)
    monkeypatch.setenv("WL_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("WL_AUDIT_REQUIRED", raising=False)
    monkeypatch.setenv("WAFERLOOP_WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setattr(auth, "signing_key", lambda token, cfg: PUB)
    fga = SimpleNamespace(check=lambda user, rel, obj: True)
    monkeypatch.setattr(auth, "openfga", lambda: fga)
    fake = FakeTemporal()
    app.dependency_overrides[designs.temporal_client] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


client = TestClient(app)


def test_submit_starts_workflow_and_is_idempotent(tc):
    r = client.post(BASE, json=SPEC, headers=hdr())
    assert r.status_code == 202 and r.json()["status"] == "RUNNING"
    rid = r.json()["run_id"]
    req, wf_id, kw = tc.started[0]
    assert wf_id == rid == req.run_key and req.pdk == "sky130" and req.block["top"] == "alu"
    assert "clock_port" in req.block and "frontend" not in req.block
    assert client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"] == rid
    other = {**SPEC, "pdk": "gf180"}
    assert client.post(BASE, json=other, headers=hdr()).json()["run_id"] != rid


def test_submit_needs_run_permission(tc):
    assert client.post(BASE, json=SPEC, headers=hdr(roles=("viewer",))).status_code == 403
    assert client.post(BASE, json=SPEC).status_code == 401
    assert tc.started == []


@pytest.mark.parametrize(
    "mut",
    [
        lambda s: s["block"].update(extra_files=["data/secret"]),
        lambda s: s["block"].update(source_edits=[]),
        lambda s: s["block"].update(files=["../../etc/passwd"]),
        lambda s: s["block"].update(files=["/etc/passwd"]),
        lambda s: s["block"].update(rev="main"),
        lambda s: s["block"].update(source="https://evil/x"),
        lambda s: s["block"].update(clock_period_ns=0),
        lambda s: s.update(pdk="nope"),
    ],
)
def test_submit_rejects_bad_spec(tc, mut):
    import copy

    spec = copy.deepcopy(SPEC)
    mut(spec)
    assert client.post(BASE, json=spec, headers=hdr()).status_code == 422
    assert tc.started == []


def test_status_running_then_completed_with_result(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    assert client.get(f"{BASE}/{rid}", headers=hdr()).json() == {
        "run_id": rid, "status": "RUNNING", "result": None,
    }  # fmt: skip
    tc.runs[rid] = (tc.runs[rid][0], S.COMPLETED)
    j = client.get(f"{BASE}/{rid}", headers=hdr(roles=("viewer",))).json()
    assert j["status"] == "COMPLETED" and j["result"]["flow_ok"] is True


def test_run_of_another_project_or_unknown_is_404(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    assert (
        client.get("/v1/tenants/acme/projects/other/designs/" + rid, headers=hdr()).status_code
        == 404
    )
    assert client.get(f"{BASE}/design-{'0' * 32}", headers=hdr()).status_code == 404
    assert client.get(f"{BASE}/not-a-run-id", headers=hdr()).status_code == 422
    assert client.get(f"{BASE}/{rid}", headers=hdr(tenant="evil")).status_code == 403


def test_artifacts_listed_and_served_allowlisted_only(tc, tmp_path):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    d = tmp_path / "work" / rid / "alu-sky130"
    d.mkdir(parents=True)
    (d / "alu.gds").write_bytes(b"GDS")
    (d / "run.log").write_text("host paths")
    (tmp_path / "secret.gds").write_bytes(b"SECRET")
    (d / "link.gds").symlink_to(tmp_path / "secret.gds")
    assert client.get(f"{BASE}/{rid}/artifacts", headers=hdr()).json() == [
        {"path": "alu-sky130/alu.gds", "size": 3}
    ]
    ok = client.get(f"{BASE}/{rid}/artifacts/alu-sky130/alu.gds", headers=hdr())
    assert ok.status_code == 200 and ok.content == b"GDS"
    for bad in (
        "alu-sky130/run.log",
        "alu-sky130/link.gds",
        "alu-sky130/missing.gds",
        "../secret.gds",
    ):
        assert client.get(f"{BASE}/{rid}/artifacts/{bad}", headers=hdr()).status_code in (
            404,
            422,
        ), bad


def test_api_root_matches_where_openbackend_writes_gds(tc, tmp_path, monkeypatch):
    """The worker's real OpenBackend (fake tool runner) writes its GDS where the API looks for artifacts."""
    import design_wf.workflow as wf

    from adapters.open.backend import OpenBackend
    from adapters.open.runner import RunOutcome
    from eval.cli_runner import default_runner
    from eval.harness import BlockResult

    class FakeTools:
        def run(self, argv, workdir, timeout_s, log_name):
            gds = workdir / "runs" / "pnr" / "final" / "gds"
            gds.mkdir(parents=True)
            (gds / "alu.gds").write_bytes(b"GDS")
            (workdir / log_name).write_text("")
            return RunOutcome(exit_code=0)

    def fresh_runner():  # the worker builds its runner per activity from the same env as the API
        r = default_runner()
        r.backend = OpenBackend(FakeTools())

        def step(block, pdk, first):
            r.backend.place_route(str(nl), {"design_name": "alu", "clock_period_ns": 10.0})
            return {
                "done": True,
                "lost": False,
                "cost_usd": 0.0,
                "result": BlockResult(name="alu", pdk=pdk),
            }

        r.step = step
        return r

    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    nl = tmp_path / "alu.nl.v"
    nl.write_text("module alu; endmodule")
    monkeypatch.chdir(tmp_path)  # worker and API share the env var, not necessarily a cwd
    import eval.cli_runner as cli

    monkeypatch.setattr(cli, "default_runner", fresh_runner)
    wf._run_stage(wf.BlockRequest(SPEC["block"], "sky130", rid), True)
    listed = client.get(f"{BASE}/{rid}/artifacts", headers=hdr()).json()
    gds = [a for a in listed if a["path"].endswith("/runs/pnr/final/gds/alu.gds")]
    assert gds, listed
    assert client.get(f"{BASE}/{rid}/artifacts/{gds[0]['path']}", headers=hdr()).content == b"GDS"


def test_engine_down_is_503(tc, monkeypatch):
    async def boom(*a, **k):
        raise OSError("connection refused: 10.0.0.5")

    tc.start_workflow = boom
    r = client.post(BASE, json=SPEC, headers=hdr())
    assert r.status_code == 503 and "10.0.0.5" not in r.text


# ---- human gates


def _done(tc, rid, ok=True):
    tc.runs[rid] = (tc.runs[rid][0], S.COMPLETED)
    FakeHandle.result_ok = ok


@pytest.fixture(autouse=True)
def _green():
    FakeHandle.result_ok = True


def _approver(sub="boss"):
    h = hdr(roles=("approver",))
    c = jwt.decode(h["Authorization"][7:], PUB, algorithms=["RS256"], audience=AUD, issuer=ISS)
    c["sub"] = sub
    return {"Authorization": "Bearer " + jwt.encode(c, KEY, algorithm="RS256")}


def test_release_approval_is_audited_once_and_listed(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    _done(tc, rid)
    url = f"{BASE}/{rid}/approvals"
    assert client.get(url, headers=hdr()).json() == []
    r = client.post(
        f"{url}/release",
        json={"decision": "approved", "reason": "signoff clean"},
        headers=_approver(),
    )
    assert r.status_code == 201
    assert (
        r.json()["decided_by"] == "boss"
        and r.json()["decision"] == "approved"
        and r.json()["gate"] == "release"
    )
    listed = client.get(url, headers=hdr(roles=("viewer",))).json()
    assert [(a["gate"], a["decision"], a["decided_by"], a["reason"]) for a in listed] == [
        ("release", "approved", "boss", "signoff clean")
    ]
    assert (
        client.post(
            f"{url}/release", json={"decision": "rejected", "reason": "x"}, headers=_approver()
        ).status_code
        == 409
    )
    # the other gate is independent
    assert (
        client.post(f"{url}/spec", json={"decision": "approved"}, headers=_approver()).status_code
        == 201
    )


def test_only_an_approver_may_decide(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    _done(tc, rid)
    url = f"{BASE}/{rid}/approvals/release"
    body = {"decision": "approved"}
    assert (
        client.post(url, json=body, headers=hdr()).status_code == 403
    )  # engineer, even the submitter
    assert client.post(url, json=body, headers=hdr(roles=("viewer",))).status_code == 403
    assert client.post(url, json=body).status_code == 401
    assert (
        client.post(url, json=body, headers=hdr(roles=("approver",), tenant="evil")).status_code
        == 403
    )


def test_no_release_without_a_completed_green_run(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    url = f"{BASE}/{rid}/approvals/release"
    assert (
        client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 409
    )  # still running
    _done(tc, rid, ok=False)
    assert (
        client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 409
    )  # red result
    assert client.get(f"{BASE}/{rid}/approvals", headers=hdr()).json() == []
    # a rejection is always possible, and needs a reason
    assert client.post(url, json={"decision": "rejected"}, headers=_approver()).status_code == 422
    assert (
        client.post(
            url, json={"decision": "rejected", "reason": "red"}, headers=_approver()
        ).status_code
        == 201
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"decision": "maybe"},
        {},
        {"decision": "approved", "by": "root"},
        {"decision": "approved", "reason": "x" * 257},
    ],
)
def test_bad_decision_body_is_422(tc, bad):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    assert (
        client.post(f"{BASE}/{rid}/approvals/spec", json=bad, headers=_approver()).status_code
        == 422
    )
    assert (
        client.post(
            f"{BASE}/{rid}/approvals/other", json={"decision": "approved"}, headers=_approver()
        ).status_code
        == 422
    )


def test_other_project_or_unknown_run_is_404(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    body = {"decision": "approved"}
    other = "/v1/tenants/acme/projects/other/designs/"
    assert (
        client.post(f"{other}{rid}/approvals/spec", json=body, headers=_approver()).status_code
        == 404
    )
    assert client.get(f"{other}{rid}/approvals", headers=hdr()).status_code == 404
    assert (
        client.post(
            f"{BASE}/design-{'0' * 32}/approvals/spec", json=body, headers=_approver()
        ).status_code
        == 404
    )


def test_decision_needs_a_writable_audit_log_and_leaves_no_decision(tc, monkeypatch, tmp_path):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    url = f"{BASE}/{rid}/approvals/spec"
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setattr(
        designs, "approval", lambda *a, **k: (_ for _ in ()).throw(OSError("/secret/path"))
    )
    r = client.post(url, json={"decision": "approved"}, headers=_approver())
    assert r.status_code == 503 and "/secret" not in r.text
    assert client.get(f"{BASE}/{rid}/approvals", headers=hdr()).json() == []
    assert audit.exists()  # the authorize decisions were still audited


def test_approvals_do_not_leak_across_tenants(tc, tmp_path):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    _done(tc, rid)
    assert (
        client.post(
            f"{BASE}/{rid}/approvals/spec", json={"decision": "approved"}, headers=_approver()
        ).status_code
        == 201
    )
    # another tenant's record for the same resource name is never listed
    from audit_events import approval
    from audit_log import AuditLog

    approval(AuditLog(tmp_path / "audit.jsonl").append, actor="user:x", kind="release",
             resource=f"design:{rid}", outcome="approved", tenant_id="evil")  # fmt: skip
    assert [a["gate"] for a in client.get(f"{BASE}/{rid}/approvals", headers=hdr()).json()] == [
        "spec"
    ]


# ---- the decision reaches the workflow


def _sigs(tc):
    return [(a.gate, a.decision, a.by, a.reason) for _, a in tc.signals]


def test_submit_makes_the_run_wait_for_its_release_decision(tc):
    client.post(BASE, json=SPEC, headers=hdr())
    assert tc.started[0][0].gates == ["release"]


def test_decision_is_signalled_to_the_workflow_after_it_is_recorded(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    _done(tc, rid)
    url = f"{BASE}/{rid}/approvals"
    assert (
        client.post(
            f"{url}/release", json={"decision": "approved", "reason": "ok"}, headers=_approver()
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"{url}/spec",
            json={"decision": "rejected", "reason": "wrong"},
            headers=_approver("amy"),
        ).status_code
        == 201
    )
    assert _sigs(tc) == [
        ("release", "approved", "boss", "ok"),
        ("spec", "rejected", "amy", "wrong"),
    ]
    assert {r for r, _ in tc.signals} == {rid}


def test_refused_decisions_send_no_signal(tc, monkeypatch):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    url = f"{BASE}/{rid}/approvals/release"
    client.post(url, json={"decision": "approved"}, headers=_approver())  # 409: still running
    client.post(url, json={"decision": "approved"}, headers=hdr())  # 403
    monkeypatch.setattr(designs, "approval", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    client.post(
        f"{BASE}/{rid}/approvals/spec", json={"decision": "approved"}, headers=_approver()
    )  # 503
    assert tc.signals == []


def test_release_may_be_approved_while_the_run_waits_for_it(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]  # RUNNING
    url = f"{BASE}/{rid}/approvals/release"
    tc.flow = {"finished": False, "flow_ok": None, "result": None}
    assert client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 409
    tc.flow = {"finished": True, "flow_ok": False, "result": {"flow_ok": False}}
    assert client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 409
    tc.flow = {"finished": True, "flow_ok": True, "result": {"name": "alu", "flow_ok": True}}
    assert client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 201
    assert _sigs(tc) == [("release", "approved", "boss", None)]


def test_status_shows_the_result_while_the_release_decision_is_pending(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    assert client.get(f"{BASE}/{rid}", headers=hdr()).json()["result"] is None
    tc.flow = {"finished": True, "flow_ok": True, "result": {"name": "alu", "flow_ok": True}}
    j = client.get(f"{BASE}/{rid}", headers=hdr()).json()
    assert j["status"] == "RUNNING" and j["result"]["name"] == "alu"


def test_a_closed_run_has_nothing_to_signal_and_the_record_stands(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    _done(tc, rid)
    tc.signal_err = RPCError("workflow execution already completed", RPCStatusCode.NOT_FOUND, b"")
    r = client.post(
        f"{BASE}/{rid}/approvals/release", json={"decision": "approved"}, headers=_approver()
    )
    assert r.status_code == 201
    assert [a["gate"] for a in client.get(f"{BASE}/{rid}/approvals", headers=hdr()).json()] == [
        "release"
    ]


def test_lost_signal_is_503_keeps_the_record_and_is_re_sent_by_a_repeat(tc):
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    url = f"{BASE}/{rid}/approvals/spec"
    tc.signal_err = OSError("10.0.0.5 unreachable")
    r = client.post(url, json={"decision": "rejected", "reason": "no"}, headers=_approver())
    assert r.status_code == 503 and "10.0.0.5" not in r.text
    assert [a["decision"] for a in client.get(f"{BASE}/{rid}/approvals", headers=hdr()).json()] == [
        "rejected"
    ]
    tc.signal_err = None
    assert client.post(url, json={"decision": "approved"}, headers=_approver()).status_code == 409
    assert _sigs(tc) == [
        ("spec", "rejected", "boss", "no")
    ]  # the recorded decision, not the repeat's
