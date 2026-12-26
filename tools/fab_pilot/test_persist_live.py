"""P6 pilot persistence against a real Postgres (migrations 0001-0004 and 0006-0008, role `wl_app`).

test_pilot.py covers the SQL with a fake connection. These tests run the same code on live Postgres: forced RLS, the
non-owner role, the startup guard, the per-transaction tenant binding, rollback when the audit write fails, and the
`analyze --persist` / `confirm --persist` CLI path. Set WL_PG_URL to a superuser URL (for example
postgresql://postgres@localhost:5432/postgres), or leave it unset and a throwaway cluster is started when the Postgres
server binaries are installed. Skipped when neither is available, or when psycopg is missing.
"""

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from fab_analytics import excursion
from fab_analytics.excursion import ExcursionRecord
from rls_guard import RlsNotEnforced

from tools.fab_pilot import persist
from tools.fab_pilot.run_pilot import main
from tools.fab_pilot.test_pilot import CFG, _audit, _broken_audit, _partner, analyze

DATA = Path(__file__).resolve().parents[2] / "data"
VERSIONS = DATA / "migrations" / "versions"
PORT = 54331


def _migration(name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bin(name: str) -> str | None:
    for d in sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True):
        if (d / name).exists():
            return str(d / name)
    return shutil.which(name)


@pytest.fixture(scope="module")
def pg():
    psycopg = pytest.importorskip("psycopg")
    url = os.environ.get("WL_PG_URL")
    stop = None
    if not url:
        initdb, pg_ctl = _bin("initdb"), _bin("pg_ctl")
        if not (initdb and pg_ctl):
            pytest.skip("no Postgres server binaries and WL_PG_URL unset")
        d = Path(tempfile.mkdtemp(prefix="wl_pilot_pg_"))
        if os.geteuid() == 0:
            shutil.chown(d, "postgres")

        def run(*a):
            cmd = list(map(str, a))
            if os.geteuid() == 0:
                cmd = ["su", "postgres", "-c", shlex.join(cmd)]
            subprocess.run(cmd, check=True, capture_output=True)

        run(initdb, "-D", d / "data", "-A", "trust", "-U", "postgres")
        run(pg_ctl, "-D", d / "data", "-l", d / "pg.log", "-o", f"-p {PORT} -k {d}", "-w", "start")
        url = f"postgresql://postgres@127.0.0.1:{PORT}/postgres"
        stop = lambda: run(pg_ctl, "-D", d / "data", "-m", "immediate", "stop")  # noqa: E731

    admin = psycopg.connect(url, autocommit=True)
    admin.execute("drop schema public cascade")
    admin.execute("create schema public")
    admin.execute((DATA / "schema_v0.sql").read_text())
    admin.execute("alter table track_event add column chamber text")  # 0002
    m3, m4 = _migration("0003_fab_child_rls.py"), _migration("0004_force_rls_app_role.py")
    for t in ("project", "agent_run", "fab"):  # 0001
        admin.execute(f"alter table {t} enable row level security")
        admin.execute(
            f"create policy tenant_isolation on {t} "
            f"using (tenant_id = current_setting('app.tenant_id')::uuid)"
        )
    for t, (fk, parent) in m3.CHILDREN.items():  # 0003
        admin.execute(f"alter table {t} enable row level security")
        admin.execute(m3.policy_sql(t, fk, parent))
    for stmt in m4.upgrade_sql():  # 0004: FORCE RLS, wl_app role and grants
        admin.execute(stmt)
    # 0006-0008: the other RLS tables, which the startup guard (rls_guard.RLS_TABLES) also requires
    for stmt in [
        *_migration("0006_design_plane_rls.py").upgrade_sql(),
        *_migration("0007_agent_persist_rls.py").upgrade_sql(),
        *_migration("0008_flow_result_rls.py").upgrade_sql(),
    ]:
        admin.execute(stmt)
    admin.execute("alter role wl_app login")  # the deployment does this out of band
    app_url = url.replace("postgres@", "wl_app@", 1)
    yield psycopg, url, app_url, admin
    admin.close()
    if stop:
        stop()


@pytest.fixture
def tenant(pg):
    """A fresh tenant row, inserted as owner: wl_app can only read `tenant`."""
    _, _, app_url, admin = pg
    tid = uuid4()
    admin.execute("insert into tenant(id, name) values (%s, %s)", (tid, f"pilot-{tid}"))
    return tid


@pytest.fixture
def conn(pg):
    _, _, app_url, _ = pg
    c = persist.connect(app_url)  # runs assert_rls_enforced on the live connection
    yield c
    c.close()


def _rec(tmp_path, tid: UUID) -> ExcursionRecord:
    d = _partner(tmp_path)
    rec = ExcursionRecord.model_validate(analyze(d, CFG)["excursion"])
    # the simulator's records carry the fixed TENANT_ID; re-home the fab on this test's tenant
    return rec.model_copy(update={"fab_id": uuid5(tid, "fab"), "id": uuid4()})


def _rows(admin, rec) -> list[tuple]:
    return admin.execute(
        "select status, root_cause, confirmed_by from excursion where id = %s", (rec.id,)
    ).fetchall()


def test_guard_accepts_wl_app_and_refuses_the_owner(pg):
    _, url, app_url, _ = pg
    persist.connect(app_url).close()
    with pytest.raises(RlsNotEnforced, match="superuser"):
        persist.connect(url)


def test_insert_is_stored_once_with_root_cause_round_tripped(pg, tenant, conn, tmp_path):
    _, _, _, admin = pg
    rec = _rec(tmp_path, tenant)
    persist.persist_excursion(conn, tenant, rec)
    ((status, root_cause, by),) = _rows(admin, rec)
    assert status == "hypotheses_ready" and by is None
    assert root_cause == json.loads(json.dumps(rec.root_cause))
    with pytest.raises(ValueError, match="already stored"):
        persist.persist_excursion(conn, tenant, rec)
    persist.persist_excursion(conn, tenant, rec, exist_ok=True)  # no-op, never an overwrite
    assert _rows(admin, rec) == [(status, root_cause, by)]
    fabs = admin.execute("select count(*) from fab where tenant_id = %s", (tenant,))
    assert fabs.fetchone() == (1,)


def test_rows_are_invisible_and_immutable_to_another_tenant(pg, tenant, conn, tmp_path):
    _, _, app_url, admin = pg
    rec = _rec(tmp_path, tenant)
    persist.persist_excursion(conn, tenant, rec)
    other = uuid4()
    admin.execute("insert into tenant(id, name) values (%s, %s)", (other, f"pilot-{other}"))
    with conn.transaction():
        persist.bind_tenant(conn, other)
        assert conn.execute("select count(*) from excursion").fetchone() == (0,)
    done = excursion.confirm(rec, "j.doe", 0)
    with pytest.raises(ValueError, match="not found for this tenant"):
        persist.persist_decision(conn, other, done)
    assert _rows(admin, rec)[0][0] == "hypotheses_ready"
    # writing under the wrong tenant is refused by the WITH CHECK policy, not silently dropped
    import psycopg

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        persist.persist_excursion(conn, other, rec.model_copy(update={"id": uuid4()}))


def test_tenant_binding_does_not_leak_past_the_transaction(pg, tenant, conn, tmp_path):
    persist.persist_excursion(conn, tenant, _rec(tmp_path, tenant))
    left = conn.execute("select current_setting('app.tenant_id', true)").fetchone()
    assert left in {(None,), ("",)}


def test_decision_is_applied_once_and_only_to_a_pending_row(pg, tenant, conn, tmp_path):
    _, _, _, admin = pg
    rec = _rec(tmp_path, tenant)
    with pytest.raises(ValueError, match="not found"):  # nothing stored yet
        persist.persist_decision(conn, tenant, excursion.confirm(rec, "j.doe", 0))
    persist.persist_excursion(conn, tenant, rec)
    done = excursion.confirm(rec, "j.doe", 0)
    persist.persist_decision(conn, tenant, done)
    ((status, root_cause, by),) = _rows(admin, rec)
    assert (status, by) == ("confirmed", "j.doe")
    assert root_cause["confirmed"] == done.root_cause["confirmed"]
    with pytest.raises(ValueError, match="already decided"):
        persist.persist_decision(conn, tenant, excursion.confirm(rec, "someone.else", None))
    assert _rows(admin, rec)[0][2] == "j.doe"


def test_audit_failure_rolls_the_row_back(pg, tenant, conn, tmp_path):
    _, _, _, admin = pg
    rec = _rec(tmp_path, tenant)
    with pytest.raises(OSError):
        persist.persist_excursion(conn, tenant, rec, audit=_broken_audit)
    assert _rows(admin, rec) == []  # no stored excursion without its record
    audit = _audit()
    persist.persist_excursion(conn, tenant, rec, audit=audit)
    assert [c["action"] for c in audit.calls] == ["data.insert"]
    with pytest.raises(OSError):
        persist.persist_decision(
            conn, tenant, excursion.confirm(rec, "j.doe", 0), audit=_broken_audit
        )
    assert _rows(admin, rec)[0][0] == "hypotheses_ready"  # decision rolled back, still retryable


def test_cli_analyze_then_confirm_with_persist(pg, tenant, tmp_path, monkeypatch):
    _, _, app_url, admin = pg
    monkeypatch.setenv(persist.URL_ENV, app_url)
    d, out = _partner(tmp_path), tmp_path / "exc.json"
    common = ["--tenant-id", str(tenant)]
    main(
        [
            "analyze",
            "--data",
            str(d),
            *common,
            "--out",
            str(out),
            "--persist",
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "j.doe",
        ]
    )
    rec = ExcursionRecord.model_validate(json.loads(out.read_text())["excursion"])
    assert _rows(admin, rec)[0][0] == "hypotheses_ready"
    main(["confirm", "--file", str(out), "--user", "j.doe", "--rank", "0", *common, "--persist"])
    ((status, _, by),) = _rows(admin, rec)
    assert (status, by) == ("confirmed", "j.doe")
    again = ["confirm", "--file", str(out), "--user", "j.doe", "--rank", "0", *common, "--persist"]
    with pytest.raises((ValueError, SystemExit)):  # a decided excursion cannot be re-confirmed
        main(again)


def test_cli_confirm_inserts_the_missing_row_when_analyze_ran_without_persist(
    pg, tenant, tmp_path, monkeypatch
):
    _, _, app_url, admin = pg
    monkeypatch.setenv(persist.URL_ENV, app_url)
    d, out = _partner(tmp_path), tmp_path / "exc.json"
    common = ["--tenant-id", str(tenant)]
    main(
        [
            "analyze",
            "--data",
            str(d),
            *common,
            "--out",
            str(out),
            "--agreement-ref",
            "DA-001",
            "--baseline-vetted-by",
            "j.doe",
        ]
    )  # no --persist
    rec = ExcursionRecord.model_validate(json.loads(out.read_text())["excursion"])
    assert _rows(admin, rec) == []
    main(["confirm", "--file", str(out), "--user", "j.doe", "--rank", "0", *common, "--persist"])
    assert _rows(admin, rec)[0][0] == "confirmed"
