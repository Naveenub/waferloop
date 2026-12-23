"""DR restore drill: dump production-shaped Postgres, restore into a scratch database, compare.

`python -m tools.dr.restore_drill --source-dsn ... --admin-dsn ... --report out.json [--rto-min N]` Passes only if every
public table has the same exact row count after restore and the elapsed dump+restore time is within the RTO target. Source
counts and the dump share one exported snapshot, so writes during the drill cannot cause a false failure. Both DSNs must be
a superuser (or BYPASSRLS): forced RLS stops pg_dump otherwise. The scratch database is dropped afterwards.
This covers the logical backup path only: PITR (WAL archive) and S3 replication are separate drills (docs/dr-runbook.md).
Not run against a cluster yet.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

Run = Callable[[list[str]], None]
Counts = Callable[[str], dict[str, int]]
Snapshot = Callable[[str], AbstractContextManager[tuple[str, dict[str, int]]]]


def compare(src: dict[str, int], dst: dict[str, int]) -> list[str]:
    out = [f"{t}: missing after restore" for t in sorted(src.keys() - dst.keys())]
    out += [f"{t}: unexpected table" for t in sorted(dst.keys() - src.keys())]
    out += [
        f"{t}: {src[t]} rows -> {dst[t]}"
        for t in sorted(src.keys() & dst.keys())
        if src[t] != dst[t]
    ]
    if not src:
        out.append("source has no tables: nothing was proved")
    return out


def _sh(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def _counts(c) -> dict[str, int]:
    names = [r[0] for r in c.execute("select tablename from pg_tables where schemaname='public'")]
    return {n: c.execute(f'select count(*) from public."{n}"').fetchone()[0] for n in sorted(names)}


def table_counts(dsn: str) -> dict[str, int]:
    import psycopg

    with psycopg.connect(dsn) as c:
        return _counts(c)


@contextmanager
def source_snapshot(dsn: str) -> Iterator[tuple[str, dict[str, int]]]:
    """Yield (snapshot id, row counts). The snapshot stays valid while the block is open."""
    import psycopg

    with psycopg.connect(dsn) as c:
        c.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        c.read_only = True
        q = "select rolsuper or rolbypassrls from pg_roles where rolname = current_user"
        if not c.execute(q).fetchone()[0]:
            raise SystemExit("source DSN must be a superuser or BYPASSRLS role (tables force RLS)")
        snapshot = c.execute("select pg_export_snapshot()").fetchone()[0]
        yield snapshot, _counts(c)


def with_database(dsn: str, name: str) -> str:
    """Same server and query parameters (sslmode etc.), another database."""
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{name}"))


def drill(
    source_dsn: str,
    admin_dsn: str,
    scratch_db: str,
    rto_min: float,
    run: Run = _sh,
    counts: Counts = table_counts,
    clock: Callable[[], float] = time.monotonic,
    snapshot: Snapshot = source_snapshot,
) -> dict:
    if scratch_db in (urlsplit(source_dsn).path.lstrip("/"), urlsplit(admin_dsn).path.lstrip("/")):
        raise SystemExit("scratch database is dropped: it cannot be the source or admin database")
    psql = ["psql", admin_dsn, "-v", "ON_ERROR_STOP=1", "-c"]
    drop = [*psql, f'drop database if exists "{scratch_db}"']
    scratch_dsn = with_database(admin_dsn, scratch_db)
    with snapshot(source_dsn) as (snapshot_id, src), tempfile.TemporaryDirectory() as d:
        dump = str(Path(d) / "db.dump")
        t0 = clock()
        run(["pg_dump", "--format=custom", f"--snapshot={snapshot_id}", "--file", dump, source_dsn])
        run(drop)
        try:
            run([*psql, f'create database "{scratch_db}"'])
            run(["pg_restore", "--exit-on-error", "--no-owner", "--dbname", scratch_dsn, dump])
            elapsed_min = (clock() - t0) / 60
            problems = compare(src, counts(scratch_dsn))
        finally:
            run(drop)  # a full copy of the data must not outlive the drill
    if elapsed_min > rto_min:
        problems.append(f"elapsed {elapsed_min:.1f} min exceeds RTO target {rto_min} min")
    return {
        "at": datetime.now(UTC).isoformat(),
        "elapsed_min": round(elapsed_min, 2),
        "rto_target_min": rto_min,
        "tables": len(src),
        "rows": sum(src.values()),
        "problems": problems,
        "passed": not problems,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-dsn", required=True)
    ap.add_argument("--admin-dsn", required=True, help="superuser DSN ending in /<db>")
    ap.add_argument("--scratch-db", default="wl_dr_drill")
    ap.add_argument(
        "--rto-min", type=float, required=True, help="no default: the target is a decision"
    )
    ap.add_argument("--report", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.report.exists():
        ap.error(f"{a.report} exists; reports are never overwritten")
    rep = drill(a.source_dsn, a.admin_dsn, a.scratch_db, a.rto_min)
    a.report.write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
