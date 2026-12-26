"""The excursion and SPC-chart routes against a real Postgres: migrations 0001-0004, 0006 and 0007, the non-owner `wl_app`
role, forced RLS, and the startup guard. test_fab.py runs the same routes on a fake connection; this is what the fake 
cannot show: that the tenant is bound before the first query, that RLS (not the handler) hides the other tenant's rows, that
the row lock and the single-decision rule hold, and that a failed audit write rolls the decision back.

Uses the throwaway-cluster fixture of tools/fab_pilot/test_persist_live.py (or WL_PG_URL); skipped without Postgres server
binaries or psycopg.
"""

import json
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest

jwt = pytest.importorskip("jwt")
pytest.importorskip("numpy")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fab_analytics import excursion  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from apps.api import auth, fab  # noqa: E402
from apps.api.main import app  # noqa: E402
from apps.api.test_fab import _hyp  # noqa: E402
from tools.fab_pilot import persist  # noqa: E402
from tools.fab_pilot.test_persist_live import pg  # noqa: E402, F401 - the module-scoped Postgres fixture

ISS, AUD = "https://kc.test/realms/waferloop", "waferloop-api"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)


def hdr(role, tenant, sub="u1"):
    c = {"sub": sub, "iss": ISS, "aud": AUD, "exp": time.time() + 60, "tenant_id": tenant,
         "realm_access": {"roles": [role]}}  # fmt: skip
    return {"Authorization": "Bearer " + jwt.encode(c, KEY, algorithm="RS256")}


@pytest.fixture
def env(pg, monkeypatch, tmp_path):  # noqa: F811
    """Two tenants with a fab each, an excursion and a chart each; the API on a `wl_app` conn."""
    _, _, app_url, admin = pg
    names = {t: f"{t}-{uuid4().hex[:8]}" for t in ("a", "b")}
    ids = {}
    for t, name in names.items():
        tid, fab_id = uuid4(), uuid4()
        admin.execute("insert into tenant(id, name) values (%s, %s)", (tid, name))
        admin.execute("insert into fab(id, tenant_id, name) values (%s, %s, %s)", (fab_id, tid, t))
        chart = uuid4()
        admin.execute(
            "insert into spc_chart(id, fab_id, param, ucl, lcl, cl, rules) "
            "values (%s, %s, %s, 3, -3, 0, %s::jsonb)",
            (chart, fab_id, f"param-{t}", json.dumps({"enabled": ["WE1"]})),
        )
        rec = excursion.attach_hypotheses(
            excursion.open_excursion(fab_id, datetime(2026, 1, 1, tzinfo=UTC), chart),
            [_hyp(0), _hyp(1)],
        )
        admin.execute(
            "insert into excursion(id, fab_id, chart_id, detected_at, status, root_cause) "
            "values (%s, %s, %s, %s, %s, %s::jsonb)",
            (rec.id, fab_id, chart, rec.detected_at, rec.status, json.dumps(rec.root_cause)),
        )
        ids[t] = {"tenant": tid, "excursion": rec.id}
    monkeypatch.setenv("WL_OIDC_ISSUER", ISS)
    monkeypatch.delenv("WL_AUDIT_REQUIRED", raising=False)
    monkeypatch.setenv("WL_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(auth, "signing_key", lambda token, cfg: PUB)
    monkeypatch.setattr(auth, "openfga", lambda: None)
    conn = persist.connect(app_url)  # runs assert_rls_enforced on the live connection
    monkeypatch.setattr(app.state, "db", conn, raising=False)
    yield names, ids, admin, tmp_path
    conn.close()


def test_each_tenant_sees_only_its_own_rows(env):
    names, ids, _, _ = env
    c = TestClient(app)
    a = c.get(f"/v1/tenants/{names['a']}/excursions", headers=hdr("viewer", names["a"])).json()
    assert [e["id"] for e in a] == [str(ids["a"]["excursion"])]
    mine = c.get(
        f"/v1/tenants/{names['a']}/excursions/{ids['a']['excursion']}",
        headers=hdr("viewer", names["a"]),
    )
    assert mine.status_code == 200 and len(mine.json()["root_cause"]["hypotheses"]) == 2
    theirs = c.get(
        f"/v1/tenants/{names['a']}/excursions/{ids['b']['excursion']}",
        headers=hdr("viewer", names["a"]),
    )
    assert (
        theirs.status_code == 404
    )  # row-level security: tenant b's id does not exist for tenant a
    charts = c.get(f"/v1/tenants/{names['b']}/spc/charts", headers=hdr("viewer", names["b"])).json()
    assert [x["param"] for x in charts] == ["param-b"] and charts[0]["rules"] == {
        "enabled": ["WE1"]
    }
    assert charts[0]["ucl"] == 3.0 and charts[0]["step_id"] is None
    ghost = c.get("/v1/tenants/ghost/excursions", headers=hdr("viewer", "ghost"))
    assert (ghost.status_code, ghost.json()) == (404, {"detail": "no such tenant"})  # no tenant row


def test_decision_is_stored_audited_and_final(env):
    names, ids, admin, tmp_path = env
    c = TestClient(app)
    t, ex = names["a"], ids["a"]["excursion"]
    url = f"/v1/tenants/{t}/excursions/{ex}/decision"
    assert c.post(url, json={"accepted_rank": 0}, headers=hdr("engineer", t)).status_code == 403
    assert c.post(url, json={"accepted_rank": 5}, headers=hdr("approver", t)).status_code == 422
    r = c.post(url, json={"accepted_rank": 1}, headers=hdr("approver", t, sub="pat"))
    assert r.status_code == 200 and r.json()["confirmed_by"] == "pat"
    status, confirmed_by, rc = admin.execute(
        "select status, confirmed_by, root_cause from excursion where id = %s", (ex,)
    ).fetchone()
    assert (status, confirmed_by, rc["confirmed"]["level"]) == ("confirmed", "pat", "E1/A")
    assert c.post(url, json={"accepted_rank": 0}, headers=hdr("approver", t)).status_code == 409
    other = c.post(
        f"/v1/tenants/{names['b']}/excursions/{ex}/decision",
        json={"accepted_rank": 0},
        headers=hdr("approver", names["b"]),
    )
    assert other.status_code == 404  # tenant a's excursion, asked for through tenant b
    recs = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    done = [x for x in recs if x["action"] == "approval.excursion"]
    assert [(x["actor"], x["outcome"], x["tenant_id"]) for x in done] == [
        ("user:pat", "confirmed", t)
    ]
    untouched = admin.execute(
        "select status from excursion where id = %s", (ids["b"]["excursion"],)
    ).fetchone()
    assert untouched[0] == "hypotheses_ready"


def test_a_failed_audit_write_rolls_the_decision_back(env, monkeypatch):
    names, ids, admin, _ = env
    t, ex = names["a"], ids["a"]["excursion"]

    def broken(**kw):
        raise OSError("disk full")

    monkeypatch.setattr(fab, "audit_from_env", lambda: broken)
    r = TestClient(app).post(
        f"/v1/tenants/{t}/excursions/{ex}/decision",
        json={"accepted_rank": 0},
        headers=hdr("approver", t),
    )
    assert (r.status_code, r.json()) == (503, {"detail": "decision could not be recorded"})
    row = admin.execute(
        "select status, confirmed_by from excursion where id = %s", (ex,)
    ).fetchone()
    assert tuple(row) == ("hypotheses_ready", None)


def test_the_shared_connection_survives_a_refused_request(env):
    """A request that raised inside its transaction must not leave the connection stuck or bound."""
    names, ids, _, _ = env
    c = TestClient(app)
    t = names["a"]
    assert (
        c.post(
            f"/v1/tenants/{t}/excursions/{uuid4()}/decision",
            json={"accepted_rank": 0},
            headers=hdr("approver", t),
        ).status_code
        == 404
    )
    assert c.get(f"/v1/tenants/{t}/excursions", headers=hdr("viewer", t)).status_code == 200
    assert c.get(f"/v1/tenants/{names['b']}/excursions", headers=hdr("viewer", names["b"])).json()[
        0
    ]["id"] == str(ids["b"]["excursion"])
