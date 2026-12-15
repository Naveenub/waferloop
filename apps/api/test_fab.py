"""Fab endpoints with the same stubbed auth as test_auth.py, a fake Postgres connection, and (for the SOP copilot) a real 
`QdrantSopIndex` on in-memory Qdrant with the hash embedder. No live Keycloak, OpenFGA, Postgres or bge-m3: the 
excursion and chart routes run against a real Postgres in test_fab_live.py."""

import copy
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

jwt = pytest.importorskip("jwt")
np = pytest.importorskip("numpy")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fab_analytics import excursion, spc  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from apps.api import auth, fab  # noqa: E402
from apps.api.main import app  # noqa: E402

ISS, AUD = "https://kc.test/realms/waferloop", "waferloop-api"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)
T = "/v1/tenants/acme"
client = TestClient(app)


def hdr(roles=("approver",), tenant="acme"):
    c = {"sub": "u1", "iss": ISS, "aud": AUD, "exp": time.time() + 60, "tenant_id": tenant,
         "realm_access": {"roles": list(roles)}}  # fmt: skip
    return {"Authorization": "Bearer " + jwt.encode(c, KEY, algorithm="RS256")}


ENG, VIEW, APPR, AUDITOR = (hdr((r,)) for r in ("engineer", "viewer", "approver", "auditor"))


# ---- a fake psycopg connection: tenant table, RLS by the bound tenant, excursion/spc_chart rows


class FakeDb:
    """Enough SQL for apps/api/fab.py and tools/fab_pilot/persist.py. A query before `set_config('app.tenant_id')` 
    fails, as Postgres does; rows of another tenant are invisible; an exception inside a transaction rolls it back."""

    def __init__(self):
        self.tenants = {"acme": uuid4(), "other": uuid4()}
        self.excursions: list[dict] = []
        self.charts: list[dict] = []
        self.bound: UUID | None = None
        self.depth = self.active = self.max_active = 0
        self.lock = threading.Lock()
        self.sqls: list[str] = []
        self.delay = 0.0
        self.fail = False

    def transaction(self):
        return _Tx(self)

    def cursor(self):
        return _Cur(self)

    def add(self, tenant: str, status="hypotheses_ready", minutes=0, hyps=2) -> dict:
        rec = excursion.open_excursion(
            uuid4(), datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes)
        )
        if status != "open":
            rec = excursion.attach_hypotheses(rec, [_hyp(i) for i in range(hyps)])
        row = rec.model_dump(mode="json") | {"tenant": self.tenants[tenant], "status": status}
        row["id"], row["fab_id"] = rec.id, rec.fab_id
        row["detected_at"] = rec.detected_at
        self.excursions.append(row)
        return row


def _hyp(i: int) -> excursion.Hypothesis:
    return excursion.Hypothesis(
        factor="etch_tool", level=f"E{i}/A", flagged_in_level=9 - i, n_level=10,
        flag_rate_level=0.9 - i / 10, flag_rate_rest=0.1, p_value=1e-6 * (i + 1),
        p_adjusted=1e-5 * (i + 1), evidence=f"wafer_table WHERE E{i}",
    )  # fmt: skip


class _Tx:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        db = self.db
        with db.lock:
            db.active += 1
            db.max_active = max(db.max_active, db.active)
        db.depth += 1
        self.snap = [(r, copy.deepcopy(r)) for r in db.excursions]
        if db.fail:
            raise OSError("connection refused: secret-host")
        return self

    def __exit__(self, exc_type, exc, tb):
        db = self.db
        if exc_type is not None:  # roll back in place: callers keep their references to the rows
            for r, before in self.snap:
                r.clear()
                r.update(before)
        db.depth -= 1
        if db.depth == 0:
            db.bound = None  # set_config(..., is_local => true)
        with db.lock:
            db.active -= 1
        return False


class _Cur:
    def __init__(self, db):
        self.db, self.rows, self.rowcount = db, [], 0

    def execute(self, sql, params=()):
        db, s = self.db, " ".join(sql.split()).lower()
        db.sqls.append(s)
        time.sleep(db.delay)
        if s.startswith("select id from tenant"):
            tid = db.tenants.get(params[0])
            self.rows = [(tid,)] if tid else []
            return
        if "set_config('app.tenant_id'" in s:
            db.bound, self.rows = UUID(params[0]), []
            return
        if db.bound is None:
            raise RuntimeError("unrecognized configuration parameter app.tenant_id")
        mine = [r for r in db.excursions if r["tenant"] == db.bound]
        if s.startswith("select") and "from spc_chart" in s:
            cs = sorted(
                (c for c in db.charts if c["tenant"] == db.bound),
                key=lambda c: (c["param"], str(c["id"])),
            )
            keys = ("id", "fab_id", "param", "step_id", "ucl", "lcl", "cl", "rules")
            self.rows = [tuple(c[k] for k in keys)[: len(keys)] for c in cs][: params[-1]]
        elif s.startswith("select") and "from excursion" in s:
            if "where id" in s:
                mine = [r for r in mine if str(r["id"]) == params[0]]
            elif "where status" in s:
                mine = [r for r in mine if r["status"] == params[0]]
            mine = sorted(mine, key=lambda r: (-r["detected_at"].timestamp(), str(r["id"])))
            keys = ["id", "fab_id", "chart_id", "detected_at", "status", "confirmed_by"]
            keys += ["root_cause"] if "root_cause" in s else []
            self.rows = [tuple(r[k] for k in keys) for r in mine]
            if "limit" in s:
                self.rows = self.rows[: params[-1]]
        elif s.startswith("update excursion set"):
            status, root_cause, by, rid = params
            hit = [r for r in mine if str(r["id"]) == rid and r["status"] == "hypotheses_ready"]
            for r in hit:
                r.update(status=status, root_cause=json.loads(root_cause), confirmed_by=by)
            self.rowcount = len(hit)
        else:
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


@pytest.fixture(autouse=True)
def authn(monkeypatch, tmp_path):
    monkeypatch.setenv("WL_OIDC_ISSUER", ISS)
    monkeypatch.delenv("WL_OIDC_AUDIENCE", raising=False)
    monkeypatch.setenv("WL_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("WL_AUDIT_REQUIRED", raising=False)
    monkeypatch.setattr(auth, "signing_key", lambda token, cfg: PUB)
    monkeypatch.setattr(
        auth, "openfga", lambda: None
    )  # fab routes carry no resource check: must not be asked


@pytest.fixture
def db(monkeypatch):
    fake = FakeDb()
    monkeypatch.setattr(app.state, "db", fake, raising=False)
    return fake


def _audit(tmp_path) -> list[dict]:
    p = tmp_path / "audit.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


# ---- routing and authorization


def test_every_fab_route_is_guarded():
    """Read from the router itself: newer FastAPI keeps included routers out of `app.routes`."""
    routes = [r for r in fab.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 6
    for r in routes:
        calls = [d.call for d in r.dependant.dependencies]
        assert any(getattr(c, "__qualname__", "").startswith("require.") for c in calls), r.path


CALLS = [
    ("get", "/excursions", None),
    ("get", f"/excursions/{uuid4()}", None),
    ("post", f"/excursions/{uuid4()}/decision", {"accepted_rank": 0}),
    ("get", "/spc/charts", None),
    ("post", "/spc/evaluate", {"values": list(range(10)), "baseline_n": 8}),
    ("post", "/sop/ask", {"question": "how do I clean the chamber?"}),
]


@pytest.mark.parametrize(("method", "path", "body"), CALLS)
def test_no_token_wrong_tenant_and_unpermitted_roles_never_reach_data(db, method, path, body):
    call = getattr(client, method)
    kw = {"json": body} if body is not None else {}
    assert call(T + path, **kw).status_code == 401
    assert (
        call(T + path, headers=hdr(tenant="other"), **kw).status_code == 403
    )  # token tenant is not the path's
    assert call(T + path, headers=AUDITOR, **kw).status_code == 403
    assert db.sqls == []


def test_roles_map_to_the_permissions_they_grant(db):
    ev = {"values": [float(i % 3) for i in range(30)], "baseline_n": 20}
    assert client.get(T + "/excursions", headers=VIEW).status_code == 200
    assert client.get(T + "/spc/charts", headers=VIEW).status_code == 200
    assert client.post(T + "/spc/evaluate", json=ev, headers=VIEW).status_code == 403  # fab:analyze
    assert client.post(T + "/spc/evaluate", json=ev, headers=ENG).status_code == 200
    assert client.post(T + "/spc/evaluate", json=ev, headers=APPR).status_code == 403
    rid = db.add("acme")["id"]
    assert (
        client.post(
            f"{T}/excursions/{rid}/decision", json={"accepted_rank": 0}, headers=ENG
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{T}/excursions/{rid}/decision", json={"accepted_rank": 0}, headers=VIEW
        ).status_code
        == 403
    )


# ---- excursions


def test_list_is_newest_first_filterable_limited_and_tenant_scoped(db):
    old, new = db.add("acme", minutes=1), db.add("acme", minutes=5)
    done = db.add("acme", status="confirmed", minutes=3)
    theirs = db.add("other", minutes=9)
    r = client.get(T + "/excursions", headers=VIEW)
    assert r.status_code == 200
    got = [e["id"] for e in r.json()]
    assert got == [str(new["id"]), str(done["id"]), str(old["id"])] and str(theirs["id"]) not in got
    assert all("root_cause" not in e for e in r.json())
    only = client.get(T + "/excursions?status=confirmed", headers=VIEW).json()
    assert [e["id"] for e in only] == [str(done["id"])]
    assert len(client.get(T + "/excursions?limit=2", headers=VIEW).json()) == 2
    for bad in ("limit=0", "limit=201", "status=bogus"):
        assert client.get(f"{T}/excursions?{bad}", headers=VIEW).status_code == 422, bad


def test_tenant_is_bound_before_any_query_and_every_query_is_parametrised(db):
    db.add("acme")
    client.get(
        T + "/excursions?status=open';drop table excursion;--", headers=VIEW
    )  # refused by the Literal
    client.get(T + "/excursions?status=open", headers=VIEW)
    sqls = db.sqls
    assert sqls[0].startswith("select id from tenant") and "set_config" in sqls[1]
    assert not any("drop" in s for s in sqls) and all("open" not in s for s in sqls)


def test_detail_has_the_hypotheses_and_hides_other_tenants(db):
    mine, theirs = db.add("acme"), db.add("other")
    r = client.get(f"{T}/excursions/{mine['id']}", headers=VIEW)
    assert r.status_code == 200 and len(r.json()["root_cause"]["hypotheses"]) == 2
    assert r.json()["status"] == "hypotheses_ready" and r.json()["confirmed_by"] is None
    assert (
        client.get(f"{T}/excursions/{theirs['id']}", headers=VIEW).status_code == 404
    )  # RLS: not visible
    assert client.get(f"{T}/excursions/{uuid4()}", headers=VIEW).status_code == 404
    assert client.get(f"{T}/excursions/not-a-uuid", headers=VIEW).status_code == 422


def test_database_states_are_fixed_texts(db, monkeypatch):
    assert client.get(T + "/excursions", headers=hdr(("viewer",), "ghost")).status_code == 403
    db.tenants.pop("acme")  # a token for a tenant that has no row yet
    r = client.get(T + "/excursions", headers=VIEW)
    assert (r.status_code, r.json()) == (404, {"detail": "no such tenant"})
    db.tenants["acme"] = uuid4()
    db.fail = True
    r = client.get(T + "/excursions", headers=VIEW)
    assert (r.status_code, r.json()) == (
        503,
        {"detail": "database unavailable"},
    )  # no host name, no driver text
    monkeypatch.delattr(app.state, "db")
    r = client.get(T + "/spc/charts", headers=VIEW)
    assert (r.status_code, r.json()) == (503, {"detail": "database is not configured"})


def test_decision_confirms_once_and_is_audited_with_the_named_human(db, tmp_path):
    row = db.add("acme")
    r = client.post(f"{T}/excursions/{row['id']}/decision", json={"accepted_rank": 1}, headers=APPR)
    assert r.status_code == 200
    j = r.json()
    assert (j["status"], j["confirmed_by"]) == ("confirmed", "u1")
    assert j["root_cause"]["confirmed"]["level"] == "E1/A" and "confirmed_at" in j["root_cause"]
    assert (row["status"], row["confirmed_by"]) == ("confirmed", "u1")  # stored, not only returned
    ev = [a for a in _audit(tmp_path) if a["action"] == "approval.excursion"]
    assert [(a["actor"], a["outcome"], a["tenant_id"], a["resource"]) for a in ev] == [
        ("user:u1", "confirmed", "acme", f"excursion:{row['id']}")
    ]
    again = client.post(
        f"{T}/excursions/{row['id']}/decision", json={"accepted_rank": 0}, headers=APPR
    )
    assert (again.status_code, again.json()) == (
        409,
        {"detail": "excursion is not awaiting a decision"},
    )
    assert row["root_cause"]["confirmed"]["level"] == "E1/A"  # the first decision stands
    assert len([a for a in _audit(tmp_path) if a["action"] == "approval.excursion"]) == 1
    # the decision is in this tenant's own audit read, named as the token names the tenant
    seen = client.get(T + "/audit", headers=hdr(("auditor",))).json()
    assert [a["resource"] for a in seen if a["action"] == "approval.excursion"] == [
        f"excursion:{row['id']}"
    ]


def test_decision_can_reject_all_hypotheses(db):
    row = db.add("acme")
    r = client.post(
        f"{T}/excursions/{row['id']}/decision", json={"accepted_rank": None}, headers=APPR
    )
    assert (r.status_code, r.json()["status"], r.json()["confirmed_by"]) == (200, "rejected", "u1")
    assert row["status"] == "rejected"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"accepted_rank": -1},
        {"accepted_rank": 1000},
        {"accepted_rank": "0"},
        {"accepted_rank": 0, "by": "x"},
        {"accepted_rank": True},
    ],
)
def test_decision_body_is_strict(db, body):
    row = db.add("acme")
    assert (
        client.post(f"{T}/excursions/{row['id']}/decision", json=body, headers=APPR).status_code
        == 422
    )
    assert row["status"] == "hypotheses_ready"


def test_decision_refusals_leave_the_row_alone(db):
    row, other, undecidable = db.add("acme"), db.add("other"), db.add("acme", status="open")

    def post(i, rank=0):
        return client.post(
            f"{T}/excursions/{i}/decision", json={"accepted_rank": rank}, headers=APPR
        )

    assert post(row["id"], 2).status_code == 422  # only ranks 0 and 1 exist
    assert row["status"] == "hypotheses_ready"
    assert post(other["id"]).status_code == 404  # another tenant's row
    assert other["status"] == "hypotheses_ready"
    assert post(undecidable["id"]).status_code == 409  # no hypotheses yet
    assert undecidable["status"] == "open"
    assert post(uuid4()).status_code == 404


def test_no_audit_record_means_no_decision(db, monkeypatch, tmp_path):
    row = db.add("acme")
    url = f"{T}/excursions/{row['id']}/decision"
    monkeypatch.setattr(fab, "audit_from_env", lambda: None)
    r = client.post(url, json={"accepted_rank": 0}, headers=APPR)
    assert (r.status_code, r.json()) == (503, {"detail": "audit log is not configured"})

    def broken(**kw):
        raise OSError("disk full: /secret/path")

    monkeypatch.setattr(fab, "audit_from_env", lambda: broken)
    r = client.post(url, json={"accepted_rank": 0}, headers=APPR)
    assert (r.status_code, r.json()) == (503, {"detail": "decision could not be recorded"})
    assert (row["status"], row["confirmed_by"]) == (
        "hypotheses_ready",
        None,
    )  # the update was rolled back
    assert not [a for a in _audit(tmp_path) if a["action"].startswith("approval.")]


def test_one_connection_means_one_transaction_at_a_time(db):
    """Two requests interleaved on the shared connection would run under each other's tenant."""
    mine, theirs = db.add("acme"), db.add("other")
    db.delay = 0.01

    def read(i):
        t = "acme" if i % 2 == 0 else "other"
        r = client.get(f"/v1/tenants/{t}/excursions", headers=hdr(("viewer",), t))
        return t, [e["id"] for e in r.json()]

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(read, range(24)))
    assert db.max_active == 1
    assert all(ids == [str((mine if t == "acme" else theirs)["id"])] for t, ids in results)


# ---- SPC


def _series(shift_at=40, n=70, shift=2.0):
    rng = np.random.default_rng(3)
    x = rng.normal(0, 1, n)
    x[shift_at:] += shift
    return [round(float(v), 6) for v in x]


def test_evaluate_matches_the_spc_module_and_finds_the_shift():
    xs = _series()
    r = client.post(T + "/spc/evaluate", json={"values": xs, "baseline_n": 30}, headers=ENG)
    assert r.status_code == 200
    j = r.json()
    x = np.asarray(xs)
    lim = spc.limits_from_baseline(x[:30])
    assert (j["cl"], j["ucl"], j["lcl"], j["sigma"]) == (lim.cl, lim.ucl, lim.lcl, lim.sigma)
    want = [
        {"rule": h.rule, "index": h.index} for h in spc.evaluate(x, lim)
    ]  # default rules WE1-WE4
    assert j["hits"] == want and want and min(h["index"] for h in want) >= 30
    alarm = spc.cusum_alarm(x, lim)
    assert alarm is not None and j["cusum"] == {"alarm_index": alarm[0], "shift_start": alarm[1]}
    assert 38 <= j["cusum"]["shift_start"] <= 42 and j["baseline_findings"] == []


def test_evaluate_rules_cusum_and_baseline_screen():
    flat = [float(i % 5) for i in range(40)]
    r = client.post(
        T + "/spc/evaluate", json={"values": flat, "baseline_n": 20, "rules": ["N5"]}, headers=ENG
    ).json()
    assert r["cusum"] is None and all(h["rule"] == "N5" for h in r["hits"])
    bad = _series(shift_at=15, n=40)  # the "baseline" window already contains the shift
    r = client.post(T + "/spc/evaluate", json={"values": bad, "baseline_n": 40}, headers=ENG).json()
    assert any("drifts" in f for f in r["baseline_findings"])


@pytest.mark.parametrize(
    "body",
    [
        {"values": [1.0] * 40, "baseline_n": 20},  # flat baseline: no sigma
        {"values": _series(), "baseline_n": 7},
        {"values": _series(n=20), "baseline_n": 21},
        {"values": [1.0, 2.0, 3.0], "baseline_n": 8},
        {"values": _series(), "baseline_n": 30, "rules": ["WE9"]},
        {"values": _series(), "baseline_n": 30, "rules": []},
        {"values": _series(), "baseline_n": 30, "extra": 1},
        {"values": _series(), "baseline_n": 30.5},
        {"values": [*_series(), 1e16], "baseline_n": 30},
        {"values": list(range(fab.MAX_POINTS + 1)), "baseline_n": 30},
    ],
)
def test_evaluate_refuses_unusable_input(body):
    assert client.post(T + "/spc/evaluate", json=body, headers=ENG).status_code == 422


def test_evaluate_refuses_nan_and_infinity_with_a_422_not_a_crash():
    """Python's JSON parser accepts these; echoing one back in the 422 used to raise (a 500)."""
    raw = '{"values": [NaN, 1, 2, 3, 4, 5, 6, 7, 8], "baseline_n": 8}'
    for bad in ("NaN", "Infinity", "-Infinity"):
        r = client.post(
            T + "/spc/evaluate",
            content=raw.replace("NaN", bad),
            headers={**ENG, "Content-Type": "application/json"},
        )
        assert r.status_code == 422, bad
        assert (
            r.json()["detail"][0]["loc"] == ["body", "values", 0]
            and r.json()["detail"][0]["input"] is None
        )


def test_evaluate_on_the_largest_input_is_fast_enough():
    xs = _series(shift_at=5000, n=fab.MAX_POINTS)
    t0 = time.perf_counter()
    r = client.post(
        T + "/spc/evaluate",
        json={"values": xs, "baseline_n": 200, "rules": ["WE1", "WE2", "WE3", "WE4", "N5", "N6"]},
        headers=ENG,
    )
    assert (
        r.status_code == 200 and time.perf_counter() - t0 < 2.0
    )  # infra/slo/slos.yaml: p95 500 ms is a deployed target


def test_charts_are_listed_for_this_tenant_only(db):
    def chart(t, param):
        return {
            "tenant": db.tenants[t], "id": uuid4(), "fab_id": uuid4(), "param": param,
            "step_id": None, "ucl": 3.0, "lcl": -3.0, "cl": 0.0, "rules": {"enabled": ["WE1"]},
        }  # fmt: skip

    db.charts += [chart("acme", "CD_nm"), chart("acme", "Ar_flow"), chart("other", "secret_param")]
    r = client.get(T + "/spc/charts", headers=VIEW)
    assert r.status_code == 200
    assert [c["param"] for c in r.json()] == ["Ar_flow", "CD_nm"]
    assert r.json()[0]["rules"] == {"enabled": ["WE1"]} and r.json()[0]["step_id"] is None
    assert client.get(T + "/spc/charts?limit=1", headers=VIEW).json()[0]["param"] == "Ar_flow"
    assert client.get(T + "/spc/charts?limit=0", headers=VIEW).status_code == 422


# ---- SOP copilot


@pytest.fixture
def sop(monkeypatch):
    pytest.importorskip("qdrant_client")
    from fab_analytics import sop_qdrant as q
    from fab_analytics.copilots import chunk_markdown

    monkeypatch.setenv("WL_SOP_EMBEDDER", "hash")
    monkeypatch.setenv("WL_QDRANT_URL", ":memory:")
    fab._sop_backend.cache_clear()
    qclient, emb, _ = fab._sop_backend()

    def ingest(tenant, doc, md):
        return q.QdrantSopIndex(qclient, emb, tenant).upsert(chunk_markdown(doc, md))

    ingest(
        "acme",
        "etch-clean.md",
        "# Chamber clean\nRun the waferless auto clean with O2 plasma every 500 RF hours.\n"
        "# Leak check\nPump the chamber to base pressure and verify the leak-up rate stays below "
        "5 mTorr per minute.\n",
    )
    ingest(
        "other",
        "litho.md",
        "# Resist bake\nSoft bake the resist at 110 C for 60 seconds on the hot plate.\n",
    )
    yield ingest
    fab._sop_backend.cache_clear()


def ask(q, headers=ENG, tenant="acme"):
    return client.post(f"/v1/tenants/{tenant}/sop/ask", json={"question": q}, headers=headers)


def test_sop_answers_with_citations_from_this_tenants_collection_only(sop):
    r = ask("How often do I run the waferless auto clean with O2 plasma?")
    assert r.status_code == 200
    j = r.json()
    assert j["refused"] is False and "500 RF hours" in j["text"]
    assert (
        j["citations"][0]["doc_id"] == "etch-clean.md"
        and j["citations"][0]["section"] == "Chamber clean"
    )
    assert {c["doc_id"] for c in j["citations"]} == {"etch-clean.md"}
    # the other tenant asking the same question, through its own path, sees only its own collection
    theirs = ask(
        "How often do I run the waferless auto clean with O2 plasma?",
        hdr(("engineer",), "other"),
        "other",
    )
    assert theirs.status_code == 200 and "500 RF hours" not in json.dumps(theirs.json())
    assert all(c["doc_id"] == "litho.md" for c in theirs.json()["citations"])


def test_sop_refuses_without_a_source(sop):
    j = ask("Who won the football match last night?").json()
    assert j == {"refused": True, "text": "No SOP source found for this question.", "citations": []}
    assert (
        ask("What is the leak-up rate limit?", headers=VIEW).json()["refused"] is False
    )  # fab:read is enough


def test_sop_question_is_validated_and_authorised_before_the_index_is_touched(sop, monkeypatch):
    touched = []
    monkeypatch.setattr(fab, "sop_index", lambda t: touched.append(t))
    for q in ("", "   ", "x" * 4097):
        assert ask(q).status_code == 422
    assert (
        client.post(T + "/sop/ask", json={"question": "a", "k": 9}, headers=ENG).status_code == 422
    )
    assert ask("leak check?", headers=AUDITOR).status_code == 403
    assert ask("leak check?", hdr(("engineer",), "other")).status_code == 403
    assert touched == []


def test_sop_not_configured_or_broken_is_503_with_fixed_text(monkeypatch):
    fab._sop_backend.cache_clear()
    monkeypatch.delenv("WL_SOP_EMBEDDER", raising=False)
    r = ask("leak check?")
    assert (r.status_code, r.json()) == (503, {"detail": "sop copilot is not configured"})
    monkeypatch.setenv("WL_SOP_EMBEDDER", "nonsense")
    r = ask("leak check?")
    assert (r.status_code, r.json()) == (503, {"detail": "sop index unavailable"})

    class Down:
        def answer(self, q):
            raise ConnectionError("qdrant.wl-data:6333 refused")

    monkeypatch.setattr(fab, "sop_index", lambda t: Down())
    r = ask("leak check?")
    assert (r.status_code, r.json()) == (503, {"detail": "sop index unavailable"})


def test_sop_bge_m3_needs_a_calibration_that_matches_its_model(monkeypatch, tmp_path):
    pytest.importorskip("qdrant_client")
    seen = {}

    class Fake:
        dim = 1024

        def __init__(self, model):
            seen["model"] = model

    monkeypatch.setattr("fab_analytics.sop_qdrant.Bgem3Embedder", Fake)
    monkeypatch.setattr("fab_analytics.sop_qdrant.connect", lambda: object())
    monkeypatch.setenv("WL_SOP_EMBEDDER", "bge-m3")
    monkeypatch.setenv("WL_SOP_EMBEDDER_MODEL", "/models/bge-m3")
    fab._sop_backend.cache_clear()
    assert (
        fab._sop_backend()[2] == 0.35 and seen["model"] == "/models/bge-m3"
    )  # uncalibrated default, logged
    rec = tmp_path / "cal.json"
    rec.write_text(json.dumps({"enough_data": True, "model": "/models/bge-m3", "min_score": 0.61}))
    monkeypatch.setenv("WL_SOP_CALIBRATION_FILE", str(rec))
    fab._sop_backend.cache_clear()
    assert fab._sop_backend()[2] == 0.61
    rec.write_text(json.dumps({"enough_data": True, "model": "other-model", "min_score": 0.61}))
    fab._sop_backend.cache_clear()
    with pytest.raises(ValueError, match="other-model"):
        fab._sop_backend()
    fab._sop_backend.cache_clear()
