"""Fab-plane row-level security (migration 0003).

Static test always runs. The live test runs the real SQL against Postgres: set WL_PG_URL to a
superuser URL (e.g. postgresql://postgres@localhost:5432/postgres), or leave it unset and the
test starts a throwaway cluster if the Postgres 16 server binaries are installed.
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
    sql("create role app login")
    sql("grant usage on schema public to app")
    sql("grant select, insert, update, delete on all tables in schema public to app")
    sql("grant usage on all sequences in schema public to app")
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
        mine = pg(f"select count(*) from {t}", "app", ta)
        assert mine == "1", (t, mine)  # exactly this tenant's one seeded row
    # exactly one tenant-a lot visible, and none of tenant b's
    a_lots = pg("select count(*) from lot", "app", ta)
    all_lots = pg("select count(*) from lot")
    assert int(a_lots) < int(all_lots)
    leak = pg(
        f"select count(*) from lot l join fab f on f.id=l.fab_id where f.tenant_id='{tb}'",
        "app",
        ta,
    )
    assert leak == "0"


def test_cross_tenant_insert_is_rejected(pg):
    ta, tb = _seed(pg)
    b_fab = pg(f"select id from fab where tenant_id='{tb}'")
    out = pg(f"insert into lot(id,fab_id) values(gen_random_uuid(),'{b_fab}')", "app", ta)
    assert out.startswith("ERR") and "row-level security" in out
    b_wafer = pg(f"select w.id from wafer w join lot l on l.id=w.lot_id where l.fab_id='{b_fab}'")
    out = pg(f"insert into measurement(wafer_id,param,value) values('{b_wafer}','cd',2)", "app", ta)
    assert out.startswith("ERR") and "row-level security" in out


def test_no_tenant_set_fails_closed(pg):
    _seed(pg)
    out = pg("select count(*) from measurement", "app")
    assert out.startswith("ERR")  # current_setting('app.tenant_id') unset -> error, not rows
