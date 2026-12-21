from contextlib import nullcontext

import pytest

from tools.dr.restore_drill import compare, drill, main, with_database


def test_compare():
    assert compare({"a": 2, "b": 1}, {"a": 2, "b": 1}) == []
    assert compare({"a": 2}, {"a": 1}) == ["a: 2 rows -> 1"]
    assert compare({"a": 1}, {}) == ["a: missing after restore"]
    assert compare({"a": 1}, {"a": 1, "z": 0}) == ["z: unexpected table"]
    assert compare({}, {}) != []  # an empty source proves nothing


def _drill(src, dst, ticks, rto=60.0):
    cmds, t = [], iter(ticks)
    rep = drill(
        "postgresql://s/db", "postgresql://u@h/postgres", "scratch", rto,
        run=cmds.append,
        counts=lambda dsn: dst,
        snapshot=lambda dsn: nullcontext(("snap-1", src)),
        clock=lambda: next(t),
    )  # fmt: skip
    return rep, cmds


def test_drill_pass_and_command_order():
    rep, cmds = _drill({"a": 3}, {"a": 3}, [0, 600])
    assert rep["passed"] and rep["elapsed_min"] == 10
    assert [c[0] for c in cmds] == ["pg_dump", "psql", "psql", "pg_restore", "psql"]
    assert cmds[3][-2] == "postgresql://u@h/scratch"
    assert cmds[0][-1] == "postgresql://s/db" and "--snapshot=snap-1" in cmds[0]
    assert cmds[-1][-1].startswith("drop database")


def test_scratch_dsn_keeps_query_parameters():
    dsn = "postgresql://u@h:5432/postgres?sslmode=verify-full&sslrootcert=/ca.crt"
    assert with_database(dsn, "s") == dsn.replace("/postgres?", "/s?")


def test_scratch_database_is_never_the_source():
    with pytest.raises(SystemExit):
        drill("postgresql://h/db", "postgresql://h/postgres", "db", 60, run=pytest.fail)


def test_scratch_database_is_dropped_when_restore_fails():
    cmds = []

    def run(cmd):
        cmds.append(cmd)
        if cmd[0] == "pg_restore":
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        drill("postgresql://s/db", "postgresql://h/postgres", "scratch", 60,
              run=run, snapshot=lambda dsn: nullcontext(("x", {"a": 1})))  # fmt: skip
    assert cmds[-1][-1].startswith("drop database")


def test_drill_fails_on_row_loss_and_slow_restore():
    assert not _drill({"a": 3}, {"a": 2}, [0, 60])[0]["passed"]
    rep, _ = _drill({"a": 3}, {"a": 3}, [0, 7200], rto=60)
    assert not rep["passed"] and "RTO" in rep["problems"][0]


def test_report_is_never_overwritten(tmp_path):
    r = tmp_path / "r.json"
    r.write_text("{}")
    with pytest.raises(SystemExit):
        main(["--source-dsn", "x", "--admin-dsn", "y/z", "--rto-min", "1", "--report", str(r)])
