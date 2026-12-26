"""Fab-plane row-level security (migration 0003).

Static test always runs. The live test runs the real SQL against Postgres: set WL_PG_URL to a superuser URL (e.g.
postgresql://postgres@localhost:5432/postgres), or leave it unset and the test starts a throwaway cluster if the Postgres
16 server binaries are installed.
"""

import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SQL = (HERE / "schema_v0.sql").read_text()


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / "migrations" / "versions" / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M3 = _load("0003_fab_child_rls.py")
M4 = _load("0004_force_rls_app_role.py")
M6 = _load("0006_design_plane_rls.py")
M7 = _load("0007_agent_persist_rls.py")
M8 = _load("0008_flow_result_rls.py")

HERE_DATA = str(HERE)
FAB_TABLES = ("equipment", "process_step", "lot", "wafer", "track_event", "measurement")
ALL_FAB = {
    "fab",
    "equipment",
    "process_step",
    "lot",
    "wafer",
    "track_event",
    "measurement",
    "spc_chart",
    "excursion",
    "wafer_map",
}


def test_every_fab_table_is_covered():
    # fab itself is covered by 0001; 0003 must cover all the rest.
    assert set(M3.CHILDREN) | {"fab"} == ALL_FAB


def test_fk_columns_exist_in_schema():
    for table, (fk, parent) in M3.CHILDREN.items():
        m = re.search(rf"create table {table}\((.*?)\);", SQL, re.S)
        assert m, table
        assert re.search(rf"\b{fk} uuid references {parent}\b", m.group(1)), (table, fk, parent)


def test_policies_have_using_and_check():
    for table, (fk, parent) in M3.CHILDREN.items():
        s = M3.policy_sql(table, fk, parent)
        assert " using (" in s and " with check (" in s


# ---------------------------------------------------------------- live Postgres


def _bin(name: str) -> str | None:
    for d in (*sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True),):
        if (d / name).exists():
            return str(d / name)
    return shutil.which(name)


@pytest.fixture(scope="module")
def pg():
    url = os.environ.get("WL_PG_URL")
    proc_dir = None
    if not url:
        initdb, pg_ctl, psql = _bin("initdb"), _bin("pg_ctl"), _bin("psql")
        if not (initdb and pg_ctl and psql):
            pytest.skip("no Postgres server binaries and WL_PG_URL unset")
        proc_dir = Path(tempfile.mkdtemp(prefix="wl_pg_"))
        if os.geteuid() == 0:
            shutil.chown(proc_dir, "postgres")

        def run(*a: str) -> None:
            cmd = list(a)
            if os.geteuid() == 0:
                cmd = ["su", "postgres", "-c", shlex.join(map(str, cmd))]
            subprocess.run(cmd, check=True, capture_output=True)

        data = proc_dir / "data"
        run(initdb, "-D", str(data), "-A", "trust", "-U", "postgres")
        run(
            pg_ctl,
            "-D",
            str(data),
            "-l",
            str(proc_dir / "pg.log"),
            "-o",
            f"-p 54329 -k {proc_dir}",
            "-w",
            "start",
        )
        url = "postgresql://postgres@127.0.0.1:54329/postgres"
        stop = lambda: run(pg_ctl, "-D", str(data), "-m", "immediate", "stop")  # noqa: E731
    else:
        stop = None
    psql = _bin("psql") or "psql"

    def sql(q: str, user: str = "postgres", tenant: str | None = None) -> str:
        base = url.replace("postgres@", f"{user}@", 1)
        pre = f"set app.tenant_id = '{tenant}';" if tenant else ""
        r = subprocess.run(
            [psql, base, "-v", "ON_ERROR_STOP=1", "-At", "-c", pre + q],
            capture_output=True,
            text=True,
        )
        if r.returncode:
            return "ERR:" + r.stderr.strip()
        lines = r.stdout.strip().splitlines()
        return lines[-1] if lines else ""

    sql("drop schema public cascade; create schema public;")
    assert not sql(SQL).startswith("ERR"), sql(SQL)[:300]
    sql("alter table track_event add column chamber text")  # 0002
    for t in ("project", "agent_run", "fab"):  # 0001
        sql(f"alter table {t} enable row level security")
        sql(
            f"create policy tenant_isolation on {t} "
            f"using (tenant_id = current_setting('app.tenant_id')::uuid)"
        )
    for t, (fk, parent) in M3.CHILDREN.items():  # 0003
        sql(f"alter table {t} enable row level security")
        assert not sql(M3.policy_sql(t, fk, parent)).startswith("ERR")
    for stmt in M4.upgrade_sql():  # 0004: FORCE RLS + the non-owner wl_app role and its grants
        assert not sql(stmt).startswith("ERR"), stmt
    for stmt in M6.upgrade_sql():  # 0006: design plane + approval
        assert not sql(stmt).startswith("ERR"), stmt
    for stmt in M7.upgrade_sql():  # 0007: agent step log + checkpoints
        assert not sql(stmt).startswith("ERR"), stmt
    for stmt in M8.upgrade_sql():  # 0008: flow result tables
        assert not sql(stmt).startswith("ERR"), stmt
    sql("alter role wl_app login")  # the deployment does this out of band
    sql.url = url
    yield sql
    if stop:
        stop()
        shutil.rmtree(proc_dir, ignore_errors=True)


def _seed(sql) -> tuple[str, str]:
    ta, tb = str(uuid.uuid4()), str(uuid.uuid4())
    for tid, name in ((ta, "a"), (tb, "b")):
        fab, step, eqp, lot, wafer = (str(uuid.uuid4()) for _ in range(5))
        out = sql(
            f"insert into tenant(id,name) values('{tid}','{name}{tid}');"
            f"insert into fab values('{fab}','{tid}','{name}');"
            f"insert into equipment(id,fab_id,name) values('{eqp}','{fab}','e');"
            f"insert into process_step(id,fab_id,seq) values('{step}','{fab}',1);"
            f"insert into lot(id,fab_id) values('{lot}','{fab}');"
            f"insert into wafer(id,lot_id) values('{wafer}','{lot}');"
            f"insert into track_event(wafer_id,step_id,equipment_id) "
            f"values('{wafer}','{step}','{eqp}');"
            f"insert into measurement(wafer_id,step_id,param,value) "
            f"values('{wafer}','{step}','cd',1.0);"
        )
        assert not out.startswith("ERR"), out
    return ta, tb


def test_tenant_sees_only_own_rows(pg):
    ta, tb = _seed(pg)
    for t in FAB_TABLES:
        mine = pg(f"select count(*) from {t}", "wl_app", ta)
        assert mine == "1", (t, mine)  # exactly this tenant's one seeded row
    # exactly one tenant-a lot visible, and none of tenant b's
    a_lots = pg("select count(*) from lot", "wl_app", ta)
    all_lots = pg("select count(*) from lot")
    assert int(a_lots) < int(all_lots)
    leak = pg(
        f"select count(*) from lot l join fab f on f.id=l.fab_id where f.tenant_id='{tb}'",
        "wl_app",
        ta,
    )
    assert leak == "0"


def test_cross_tenant_insert_is_rejected(pg):
    ta, tb = _seed(pg)
    b_fab = pg(f"select id from fab where tenant_id='{tb}'")
    out = pg(f"insert into lot(id,fab_id) values(gen_random_uuid(),'{b_fab}')", "wl_app", ta)
    assert out.startswith("ERR") and "row-level security" in out
    b_wafer = pg(f"select w.id from wafer w join lot l on l.id=w.lot_id where l.fab_id='{b_fab}'")
    out = pg(
        f"insert into measurement(wafer_id,param,value) values('{b_wafer}','cd',2)", "wl_app", ta
    )
    assert out.startswith("ERR") and "row-level security" in out


def test_no_tenant_set_fails_closed(pg):
    _seed(pg)
    out = pg("select count(*) from measurement", "wl_app")
    assert out.startswith("ERR")  # current_setting('app.tenant_id') unset -> error, not rows


# ---------------------------------------------------------------- 0006: design plane + approval


def test_0006_fk_columns_exist_in_schema():
    for table, (fk, parent) in M6.CHILDREN.items():
        m = re.search(rf"create table {table}\((.*?)\);", SQL, re.S)
        assert m, table
        assert re.search(rf"\b{fk} uuid references {parent}\b", m.group(1)), (table, fk, parent)
        s = M6.policy_sql(table, fk, parent)
        assert " using (" in s and " with check (" in s


def test_design_plane_and_approval_are_tenant_isolated(pg):
    ta, tb = _seed(pg)
    ids = {}
    for tid in (ta, tb):
        proj, des, ver, run, agent, appr = (str(uuid.uuid4()) for _ in range(6))
        ids[tid] = (proj, des, ver, run, agent, appr)
        out = pg(
            f"insert into project(id,tenant_id,name,pdk) values('{proj}','{tid}','p{proj}','x');"
            f"insert into design(id,project_id) values('{des}','{proj}');"
            f"insert into design_version(id,design_id) values('{ver}','{des}');"
            f"insert into flow_run(id,design_version_id) values('{run}','{ver}');"
            f"insert into agent_run(id,tenant_id) values('{agent}','{tid}');"
            f"insert into approval(id,agent_run_id) values('{appr}','{agent}')"
        )
        assert not out.startswith("ERR"), out
    for t in M6.CHILDREN:
        assert pg(f"select count(*) from {t}", "wl_app", ta) == "1", t
    # cross-tenant writes are refused at each level of the chain
    b_proj, b_des, b_ver, _, b_agent, _ = ids[tb]
    for q in (
        f"insert into design(id,project_id) values(gen_random_uuid(),'{b_proj}')",
        f"insert into design_version(id,design_id) values(gen_random_uuid(),'{b_des}')",
        f"insert into flow_run(id,design_version_id) values(gen_random_uuid(),'{b_ver}')",
        f"insert into approval(id,agent_run_id) values(gen_random_uuid(),'{b_agent}')",
    ):
        out = pg(q, "wl_app", ta)
        assert out.startswith("ERR") and "row-level security" in out, q
    # an orphan row (NULL parent) is invisible and cannot be created by the app role
    assert pg("insert into approval(id) values(gen_random_uuid())", "wl_app", ta).startswith("ERR")
    assert pg("select count(*) from approval", "wl_app").startswith("ERR")  # no tenant: closed


# ---------------------------------------------------------------- 0007: step log + checkpoints


def test_0007_matches_the_installed_checkpoint_schema():
    saver = pytest.importorskip("langgraph.checkpoint.postgres").PostgresSaver
    assert len(saver.MIGRATIONS) == M7.SAVER_VERSIONS


def test_app_role_persists_a_run_and_other_tenants_cannot_read_it(pg):
    pytest.importorskip("psycopg")
    pytest.importorskip("langgraph.checkpoint.postgres")
    from typing import TypedDict

    from langgraph.graph import END, START, StateGraph

    from agents.graphs.persist import pg_persist

    class State(TypedDict):
        rtl: str

    ta, tb = _seed(pg)
    url = pg.url.replace("postgres@", "wl_app@", 1)
    key, cfg = f"{ta}/blk-sky130", {"configurable": {"thread_id": f"{ta}/blk-sky130"}}
    builder = StateGraph(State)
    builder.add_node("rtl", lambda s: {"rtl": s["rtl"] + " endmodule"})
    builder.add_edge(START, "rtl")
    builder.add_edge("rtl", END)

    persist, close = pg_persist(url, ta)
    try:
        sink, saver = persist(key)
        graph = builder.compile(checkpointer=saver)
        graph.invoke({"rtl": "module a;"}, cfg)
        sink.step("rtl", {"ok": True})
        sink.finish("done")
        assert graph.get_state(cfg).values["rtl"] == "module a; endmodule"
    finally:
        close()

    persist, close = pg_persist(url, tb)
    try:
        _, other = persist(f"{tb}/blk-sky130")
        assert other.get_tuple(cfg) is None
    finally:
        close()
    for t in ("agent_step", *M7.CHECKPOINT_TABLES):
        assert int(pg(f"select count(*) from {t}", "wl_app", ta)) > 0, t
        assert pg(f"select count(*) from {t}", "wl_app", tb) == "0", t
        assert pg(f"select count(*) from {t}", "wl_app").startswith("ERR"), t


# ---------------------------------------------------------------- 0004: owner bypass closed


def test_migration_covers_exactly_the_rls_tables_and_guard_agrees():
    import sys

    sys.path.insert(0, HERE_DATA)
    import rls_guard

    assert set(M4.RLS_TABLES) == (set(M3.CHILDREN) | {"fab", "project", "agent_run"})
    assert set(rls_guard.RLS_TABLES) == set(M4.RLS_TABLES) | set(M6.CHILDREN) | {
        "agent_step",
        *M7.CHECKPOINT_TABLES,
        *M8.CHILDREN,
    }
    assert "password" not in " ".join(M4.upgrade_sql()).lower()  # no credential in a migration


def _conn(pg, user):
    psycopg = pytest.importorskip("psycopg")
    return psycopg.connect(pg.url.replace("postgres@", f"{user}@", 1), autocommit=True)


def test_guard_accepts_the_app_role_and_rejects_superuser(pg):
    import sys

    sys.path.insert(0, HERE_DATA)
    import rls_guard

    with _conn(pg, "wl_app") as c:
        rls_guard.assert_rls_enforced(c)
        rls_guard.bind_tenant(c, uuid.uuid4())
    with _conn(pg, "postgres") as c, pytest.raises(rls_guard.RlsNotEnforced, match="superuser"):
        rls_guard.assert_rls_enforced(c)
    with pytest.raises(ValueError):
        rls_guard.bind_tenant(object(), "x'; drop table fab; --")


def test_owner_is_subject_to_rls_once_forced_and_guard_flags_unforced_owner(pg):
    import sys

    sys.path.insert(0, HERE_DATA)
    import rls_guard

    ta, _ = _seed(pg)
    pg("create role mig login")
    pg("grant usage on schema public to mig")
    tables = rls_guard.RLS_TABLES
    try:
        for t in tables:
            assert not pg(f"alter table {t} owner to mig").startswith("ERR")
        # owner, FORCE on: policies apply, a tenant sees its own row and no tenant fails closed
        assert pg("select count(*) from lot", "mig", ta) == "1"
        assert pg("select count(*) from lot", "mig").startswith("ERR")
        with _conn(pg, "mig") as c:
            rls_guard.assert_rls_enforced(c)
        # owner with FORCE removed is exactly the bypass the migration closes: guard must object
        pg("alter table lot no force row level security")
        assert int(pg("select count(*) from lot", "mig")) > 1  # sees every tenant
        with _conn(pg, "mig") as c, pytest.raises(rls_guard.RlsNotEnforced, match="lot"):
            rls_guard.assert_rls_enforced(c)
    finally:
        pg("alter table lot force row level security")
        for t in tables:
            pg(f"alter table {t} owner to postgres")
        pg("revoke usage on schema public from mig")
        pg("drop role mig")


def test_0004_runs_as_a_non_superuser_owner():
    """CloudNativePG migrates as a CREATEROLE owner, which may not name SUPERUSER in ALTER ROLE."""
    alters = [s for s in M4.upgrade_sql() if "alter role" in s]
    assert alters and all(s.startswith("do $$ begin if exists") for s in alters)


# ---------------------------------------------------------------- 0008: flow results


class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def upload_file(self, path: str, bucket: str, key: str) -> None:
        self.objects[(bucket, key)] = Path(path).read_bytes()


class _Backend:
    def __init__(self, result) -> None:
        self.result = result

    def place_route(self, netlist: str, cfg: dict):
        return self.result


def test_flow_results_are_stored_uploaded_and_tenant_isolated(pg, tmp_path):
    pytest.importorskip("psycopg")
    from adapters.contract import StageResult
    from adapters.manifest import config_hash
    from adapters.open.artifact_store import S3ArtifactStore
    from data.flow_store import FlowStore, RecordError, RecordingBackend, UnknownTenant

    ta, tb = _seed(pg)
    root = tmp_path.resolve()
    (root / "top.gds").write_bytes(b"gds")
    outside = tmp_path.parent / f"{ta}.log"
    outside.write_text("not ours")
    result = StageResult(
        status="ok",
        exit_code=0,
        artifacts={"gds": (root / "top.gds").as_uri(), "log": outside.as_uri()},
        metrics={"wns_ns": 0.5, "area_um2": 100.0, "drc_count": 0.0, "lvs_clean": 1.0},
        violations=[{"kind": "drc", "severity": "warning", "message": "m\0", "bbox": [0, 0, 1, 1]}],
        tool_version="librelane",
    )
    knobs = {"core_util": 40, "target_density_pct": 50, "clock_period_ns": 10.0}
    s3 = _FakeS3()
    block = {"name": "alu", "top": "alu", "source": "git:o/r", "rev": "0" * 40}
    with _conn(pg, "wl_app") as c:
        with pytest.raises(UnknownTenant):
            FlowStore(c, "nobody", work_root=root)
        store = FlowStore(c, f"a{ta}", work_root=root, artifacts=S3ArtifactStore(s3, "b"))
        run_id = store.start("p", "run-1", block, "sky130")
        assert store.start("p", "run-1", block, "sky130") == run_id  # idempotent
        backend = RecordingBackend(_Backend(result), store)
        assert backend.place_route("n", {"pdk": "sky130", **knobs}) is result
        store.finish(ok=True, best_config_hash=config_hash(knobs))

        assert list(s3.objects.values()) == [b"gds"]  # the file outside the work dir stays put
        assert pg("select uri from artifact where kind='gds'", "wl_app", ta).startswith("s3://b/")
        assert pg("select bytes from artifact where kind='gds'", "wl_app", ta) == "3"
        assert pg("select count(*) from artifact where sha256 is null", "wl_app", ta) == "1"
        assert pg("select status from flow_run", "wl_app", ta) == "done"
        row = pg("select area_um2, drc_count, lvs_clean from ppa_metric", "wl_app", ta)
        assert row == "100|0|t"
        for t in M8.CHILDREN:
            assert int(pg(f"select count(*) from {t}", "wl_app", ta)) > 0, t
            assert pg(f"select count(*) from {t}", "wl_app", tb) == "0", t
            assert pg(f"select count(*) from {t}", "wl_app").startswith("ERR"), t

        store.flow_run_id = uuid.uuid4()  # no such run: the write fails and must surface
        with pytest.raises(RecordError):
            backend.place_route("n", knobs)
