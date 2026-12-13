"""Audit log shipping (P5): object-lock sink, Postgres sink, anchors, approval/data-access events.

The object store is a fake with the boto3 methods the sink uses. The Postgres tests run migration 0005 on a throwaway 
cluster when the Postgres 16 binaries are installed (or WL_PG_URL is set to a superuser URL) and skip otherwise.
"""

import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import audit_ship
import pytest
from audit_events import approval, audit_from_env, data_access
from audit_log import GENESIS, AuditLog, verify_lines
from audit_ship import ObjectLockSink, PostgresSink, ShipError, ship, verify_sink

KEY = b"k" * 32
NOW = datetime(2026, 12, 13, tzinfo=UTC)


class FakeS3:
    def __init__(self, locked=True, page=2):
        self.objs: dict[str, bytes] = {}
        self.puts: list[dict] = []
        self.locked, self.page = locked, page

    def get_object_lock_configuration(self, Bucket):
        if not self.locked:
            raise RuntimeError("ObjectLockConfigurationNotFoundError")
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}

    def put_object(self, Bucket, Key, Body, **kw):
        self.puts.append({"Key": Key, **kw})
        self.objs[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objs[Key])}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, ContinuationToken=None):
        keys = sorted(k for k in self.objs if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        size = min(self.page, MaxKeys)
        chunk = keys[start : start + size]
        more = start + size < len(keys)
        return {
            "Contents": [{"Key": k} for k in chunk],
            "IsTruncated": more,
            **({"NextContinuationToken": str(start + size)} if more else {}),
        }


def _log(tmp_path, n=5, key=KEY):
    log = AuditLog(tmp_path / "a.jsonl", key=key)
    for i in range(n):
        log.append("user:a", "tool.call", f"r{i}", "allow", tenant_id="t1")
    return log


def _sink(s3=None, days=7):
    return ObjectLockSink(s3 or FakeS3(), "b", "audit", days, now=lambda: NOW)


# ------------------------------------------------------------------ object-lock sink


def test_ship_writes_locked_segments_and_is_incremental(tmp_path):
    log, sink = _log(tmp_path, 5), _sink()
    sink.preflight()
    assert ship(log.path, sink, KEY, batch=2) == 5
    names = sorted(p["Key"] for p in sink.s3.puts)
    assert names == [
        "audit/segments/000000000001-000000000002.jsonl",
        "audit/segments/000000000003-000000000004.jsonl",
        "audit/segments/000000000005-000000000005.jsonl",
    ]
    for p in sink.s3.puts:
        assert p["ObjectLockMode"] == "COMPLIANCE"
        assert p["ObjectLockRetainUntilDate"] == NOW + timedelta(days=7)
    assert sink.head() == log.head()
    assert ship(log.path, sink, KEY) == 0  # nothing new
    log.append("user:a", "tool.call", "r5", "deny")
    assert ship(log.path, sink, KEY) == 1 and sink.head() == log.head()
    assert verify_sink(sink, KEY) == (True, 6, "ok")


def test_object_lock_is_required_and_retention_has_no_default():
    with pytest.raises(ShipError, match="Object Lock"):
        _sink(FakeS3(locked=False)).preflight()
    with pytest.raises(ValueError, match="retention_days"):
        ObjectLockSink(FakeS3(), "b")
    with pytest.raises(ValueError, match="retention_days"):
        ObjectLockSink(FakeS3(), "b", retention_days=0)


def test_a_segment_is_never_replaced(tmp_path):
    log, sink = _log(tmp_path, 2), _sink()
    ship(log.path, sink, KEY)
    with pytest.raises(ShipError, match="already exists"):
        sink.put_segment(log.path.read_text().splitlines())


def test_ship_refuses_a_log_that_no_longer_matches_what_was_shipped(tmp_path):
    log, sink = _log(tmp_path, 4), _sink()
    ship(log.path, sink, KEY)
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["outcome"] = "deny"
    rewrites = {
        "edited": [lines[0], json.dumps(rec), *lines[2:]],
        "tail truncated": lines[:2],
        "emptied": [],
    }
    for name, bad in rewrites.items():
        log.path.write_text("".join(ln + "\n" for ln in bad))
        with pytest.raises(ShipError, match="refusing to ship"):
            ship(log.path, sink, KEY)
        assert sink.head()[0] == 4, name  # good history untouched
    # a log rewritten end to end with plain sha256 (attacker has no key) is refused too
    plain = AuditLog(tmp_path / "plain.jsonl")
    for i in range(6):
        plain.append("user:a", "tool.call", f"r{i}", "allow")
    with pytest.raises(ShipError, match="refusing to ship"):
        ship(plain.path, sink, KEY)


def test_a_log_not_written_yet_is_empty_but_one_that_vanished_is_refused(tmp_path):
    sink = _sink()
    assert ship(tmp_path / "none.jsonl", sink, KEY) == 0  # a writer has not started yet
    log = _log(tmp_path, 2)
    ship(log.path, sink, KEY)
    log.path.unlink()
    with pytest.raises(ShipError, match="refusing to ship"):
        ship(log.path, sink, KEY)


def test_ship_refuses_a_symlinked_log(tmp_path):
    _log(tmp_path, 1)
    (tmp_path / "link").symlink_to(tmp_path / "a.jsonl")
    with pytest.raises(ShipError, match="symlink"):
        ship(tmp_path / "link", _sink(), KEY)


def test_anchor_is_written_once_and_catches_tail_truncation(tmp_path):
    log, sink = _log(tmp_path, 4), _sink()
    ship(log.path, sink, KEY)
    seq, h = sink.head()
    assert sink.put_anchor(seq, h) is True
    assert sink.put_anchor(seq, h) is False  # same anchor again: no second object
    with pytest.raises(ShipError, match="different hash"):
        sink.put_anchor(seq, "f" * 64)
    assert sink.anchors() == [(4, h)]
    assert sink.s3.puts[-1]["ObjectLockMode"] == "COMPLIANCE"
    lines = log.path.read_text().splitlines()
    assert verify_lines(lines[:3], key=KEY)[0]  # a truncated log still verifies alone ...
    ok, _, why = verify_lines(lines[:3], key=KEY, anchors=sink.anchors())
    assert not ok and "anchor" in why  # ... but not against the anchor


def test_verify_sink_detects_a_tampered_segment(tmp_path):
    log, sink = _log(tmp_path, 4), _sink()
    ship(log.path, sink, KEY, batch=2)
    key = "audit/segments/000000000001-000000000002.jsonl"
    sink.s3.objs[key] = sink.s3.objs[key].replace(b"allow", b"deny!")
    assert not verify_sink(sink, KEY)[0]


# ------------------------------------------------------------------ CLI


def _env(tmp_path, **extra):
    return {"WL_AUDIT_PATH": str(tmp_path / "a.jsonl"), "WL_AUDIT_HMAC_KEY": KEY.decode(), **extra}


def test_cli_ship_anchor_verify(tmp_path, monkeypatch):
    log, s3 = _log(tmp_path, 3), FakeS3()
    monkeypatch.setattr(audit_ship, "sinks_from_env", lambda env: [_sink(s3)])
    env = _env(tmp_path)
    out = audit_ship.run("anchor", env)
    assert out["shipped"] == {"object-lock": 3}
    assert out["anchor"] == {"seq": 3, "hash": log.head()[1], "written": True}
    assert audit_ship.run("anchor", env)["anchor"]["written"] is False
    assert audit_ship.run("verify", env)["verified"]["local"]["ok"]
    log.append("user:a", "tool.call", "r3", "allow")
    assert audit_ship.run("anchor", env)["anchor"]["seq"] == 4
    lines = (tmp_path / "a.jsonl").read_text().splitlines()
    (tmp_path / "a.jsonl").write_text("\n".join(lines[:3]) + "\n")  # attacker drops the tail
    with pytest.raises(ShipError, match="local log: anchor not found"):
        audit_ship.run("verify", env)
    assert audit_ship.main(["bogus"]) == 2


def test_cli_needs_a_key_a_sink_and_an_object_lock_bucket_for_anchors(tmp_path, monkeypatch):
    _log(tmp_path, 1)
    with pytest.raises(ShipError, match="HMAC_KEY"):
        audit_ship.run("ship", {"WL_AUDIT_PATH": str(tmp_path / "a.jsonl")})
    with pytest.raises(ShipError, match="WL_AUDIT_S3_BUCKET and/or"):
        audit_ship.run("ship", _env(tmp_path))
    with pytest.raises(ShipError, match="WL_AUDIT_RETENTION_DAYS"):
        audit_ship.sinks_from_env({"WL_AUDIT_S3_BUCKET": "b"})

    class Mem:  # a sink that is not an object-lock bucket
        name = "mem"

        def preflight(self):
            pass

        def head(self):
            return 0, GENESIS

        def put_segment(self, lines):
            pass

    monkeypatch.setattr(audit_ship, "sinks_from_env", lambda env: [Mem()])
    with pytest.raises(ShipError, match="anchor needs"):
        audit_ship.run("anchor", _env(tmp_path))


# ------------------------------------------------------------------ events


def test_approval_needs_a_named_human_and_a_known_outcome(tmp_path):
    log = AuditLog(tmp_path / "e.jsonl", key=KEY)
    rec = approval(
        log.append, actor="user:j.doe", kind="spec", resource="spec:counter", outcome="approved"
    )
    assert rec["action"] == "approval.spec" and rec["actor"] == "user:j.doe"
    for bad in ("agent:rtl", "j.doe", "user:", "user:  "):
        with pytest.raises(ValueError, match="named human"):
            approval(log.append, actor=bad, kind="spec", resource="r", outcome="approved")
    with pytest.raises(ValueError, match="outcome"):
        approval(log.append, actor="user:a", kind="spec", resource="r", outcome="allow")
    assert log.head()[0] == 1  # refused events are never written


def test_events_hold_ids_not_payloads(tmp_path):
    log = AuditLog(tmp_path / "e.jsonl")
    ok = data_access(
        log.append,
        actor="user:a",
        operation="insert",
        resource="excursion:1",
        outcome="ok",
        detail={"cols": ["a", "b"], "n": 3, "flag": None},
    )
    assert ok["action"] == "data.insert" and ok["detail"]["cols"] == ["a", "b"]
    for detail in (
        {"payload": "x"},
        {"Token": "x"},
        {"row": {"a": 1}},
        {"rows": [{"a": 1}]},
        {"note": "x" * 257},
    ):
        with pytest.raises(ValueError):
            data_access(
                log.append,
                actor="user:a",
                operation="read",
                resource="r",
                outcome="ok",
                detail=detail,
            )
    with pytest.raises(ValueError, match="outcome"):
        data_access(log.append, actor="a", operation="read", resource="r", outcome="approved")
    assert log.head()[0] == 1


def test_audit_from_env(tmp_path):
    assert audit_from_env({}) is None
    with pytest.raises(RuntimeError, match="WL_AUDIT_REQUIRED"):
        audit_from_env({"WL_AUDIT_REQUIRED": "1"})
    with pytest.raises(RuntimeError, match="HMAC_KEY"):  # required means keyed too
        audit_from_env({"WL_AUDIT_REQUIRED": "yes", "WL_AUDIT_PATH": str(tmp_path / "x")})
    with pytest.raises(RuntimeError, match="must be"):
        audit_from_env({"WL_AUDIT_REQUIRED": "maybe"})
    append = audit_from_env(_env(tmp_path, WL_AUDIT_REQUIRED="1"))
    append("user:a", "x", "r", "ok")
    assert AuditLog(tmp_path / "a.jsonl", key=KEY).head()[0] == 1


# ------------------------------------------------------------------ authz events


def test_authorize_records_allow_and_deny_and_fails_closed_without_the_record(tmp_path):
    from authz import Principal, authorize

    log = AuditLog(tmp_path / "z.jsonl", key=KEY)
    p = Principal("alice", "acme", frozenset({"engineer"}))
    assert authorize(p, "design:read", resource_tenant="acme", audit=log.append)
    assert not authorize(p, "design:read", resource_tenant="other", audit=log.append)
    assert not authorize(p, "release:approve", resource_tenant="acme", audit=log.append)
    recs = [json.loads(ln) for ln in (tmp_path / "z.jsonl").read_text().splitlines()]
    assert [(r["action"], r["outcome"], r["detail"]["reason"]) for r in recs] == [
        ("data.authorize", "allow", "role"),
        ("data.authorize", "deny", "tenant_mismatch"),
        ("data.authorize", "deny", "no_permission"),
    ]
    assert recs[1]["tenant_id"] == "other" and recs[1]["detail"]["principal_tenant"] == "acme"
    assert (
        recs[0]["actor"] == "user:alice"
        and verify_lines((tmp_path / "z.jsonl").read_text().splitlines(), key=KEY)[0]
    )

    def broken(**_):
        raise OSError("disk full")

    assert not authorize(p, "design:read", resource_tenant="acme", audit=broken)
    assert authorize(p, "design:read", resource_tenant="acme")  # no audit asked: unchanged


# ------------------------------------------------------------------ migration 0005 on real Postgres


def _bin(name):
    for d in sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True):
        if (d / name).exists():
            return str(d / name)
    return shutil.which(name)


def _load_migration():
    path = Path(__file__).parent / "migrations" / "versions" / "0005_audit_event.py"
    spec = importlib.util.spec_from_file_location("m0005", path)
    mod = importlib.util.module_from_spec(spec)
    import sys
    import types

    # the migration only needs `alembic.op` to exist; its SQL is applied here through psycopg
    if "alembic" not in sys.modules:
        alembic = types.ModuleType("alembic")
        alembic.op = types.SimpleNamespace(execute=lambda s: None)
        sys.modules["alembic"] = alembic
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def pg():
    psycopg = pytest.importorskip("psycopg")
    url = os.environ.get("WL_PG_URL")
    stop = None
    if not url:
        initdb, pg_ctl = _bin("initdb"), _bin("pg_ctl")
        if not (initdb and pg_ctl):
            pytest.skip("no Postgres server binaries and WL_PG_URL unset")
        d = Path(tempfile.mkdtemp(prefix="wl_audit_pg_"))
        if os.geteuid() == 0:
            shutil.chown(d, "postgres")

        def run(*a):
            cmd = list(map(str, a))
            if os.geteuid() == 0:
                cmd = ["su", "postgres", "-c", shlex.join(cmd)]
            subprocess.run(cmd, check=True, capture_output=True)

        run(initdb, "-D", d / "data", "-A", "trust", "-U", "postgres")
        run(pg_ctl, "-D", d / "data", "-l", d / "pg.log", "-o", f"-p 54330 -k {d}", "-w", "start")
        url = "postgresql://postgres@127.0.0.1:54330/postgres"
        stop = lambda: run(pg_ctl, "-D", d / "data", "-m", "immediate", "stop")  # noqa: E731
    admin = psycopg.connect(url, autocommit=True)
    admin.execute("drop schema public cascade")
    admin.execute("create schema public")
    for stmt in _load_migration().upgrade_sql():
        admin.execute(stmt)
    admin.execute("alter role wl_audit login")  # infra/k3s/migrate.sh does this with a password
    admin.execute("create role stranger login")
    yield psycopg, url, admin
    admin.close()
    if stop:
        stop()


def _as(psycopg, url, role):
    return psycopg.connect(url.replace("postgres@", f"{role}@", 1), autocommit=True)


@pytest.fixture(scope="module")
def plog(tmp_path_factory):
    return _log(tmp_path_factory.mktemp("pglog"), 5)  # the table is append-only: one log for all


def test_postgres_sink_ships_and_reverifies_from_the_table(plog, pg):
    psycopg, url, admin = pg
    log = plog
    sink = PostgresSink(_as(psycopg, url, "wl_audit"))
    sink.preflight()
    assert sink.head() == (0, GENESIS)
    assert ship(log.path, sink, KEY, batch=2) == 5
    assert sink.head() == log.head() and ship(log.path, sink, KEY) == 0
    assert verify_sink(sink, KEY) == (True, 5, "ok")
    row = admin.execute("select tenant_id, action, outcome, ts from audit_event where seq = 3")
    t, action, outcome, ts = row.fetchone()
    assert (t, action, outcome) == ("t1", "tool.call", "allow") and ts.tzinfo is not None


def test_postgres_refuses_change_gap_fork_and_replay(tmp_path, plog, pg):
    psycopg, url, admin = pg
    sink = PostgresSink(_as(psycopg, url, "wl_audit"))
    ship(plog.path, sink, KEY)
    lines = plog.path.read_text().splitlines()
    for sql in (
        "update audit_event set outcome = 'deny' where seq = 1",
        "delete from audit_event where seq = 1",
        "truncate audit_event",
    ):
        for who in ("wl_audit", "postgres"):  # not even the owner/superuser can
            conn = _as(psycopg, url, who)
            with pytest.raises(psycopg.Error):
                conn.execute(sql)
            conn.close()
    n = sink.head()[0]
    assert n == 5
    tail = AuditLog(tmp_path / "t.jsonl", key=KEY)
    for i in range(3):
        tail.append("user:a", "tool.call", f"t{i}", "allow")
    new = tail.path.read_text().splitlines()
    for bad in ([new[1]], [lines[0]], [new[0], new[2]]):  # gap, replay of seq 1, skip a record
        with pytest.raises(psycopg.Error, match="chain break|duplicate"):
            sink.put_segment(bad)
    assert sink.head()[0] == n  # the failed batches left nothing behind


def test_postgres_roles(pg):
    psycopg, url, admin = pg
    with pytest.raises(ShipError, match="connect as wl_audit"):
        PostgresSink(admin).preflight()  # superuser and owner
    stranger = _as(psycopg, url, "stranger")
    with pytest.raises(psycopg.Error):
        stranger.execute("select count(*) from audit_event")  # public has nothing
    with pytest.raises(psycopg.Error):
        stranger.execute(
            "insert into audit_event values (1,null,now(),'a','b','c','d',repeat('0',64),"
            "repeat('1',64),'{}')"
        )
    app = _as(psycopg, url, "wl_audit")
    with pytest.raises(psycopg.Error):
        app.execute("alter table audit_event disable trigger all")  # not the owner


def test_migration_cannot_be_downgraded_and_has_no_bind_hazards():
    m = _load_migration()
    with pytest.raises(RuntimeError, match="refusing to drop the audit trail"):
        m.downgrade()
    for s in m.upgrade_sql():  # alembic sends these through SQLAlchemy text()
        assert "%" not in s
        assert ":" not in s.replace("::", "")
        assert "::" not in s
