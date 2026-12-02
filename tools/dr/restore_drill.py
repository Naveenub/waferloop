"""DR restore drill: dump production-shaped Postgres, restore into a scratch database, compare.

`python -m tools.dr.restore_drill --source-dsn ... --admin-dsn ... --report out.json [--rto-min N]`
Passes only if every public table has the same exact row count after restore and the elapsed
dump+restore time is within the RTO target. Row counts are read as a superuser, so RLS does not
hide rows. This covers the logical backup path only: PITR (WAL archive) and S3 replication are
separate drills (docs/dr-runbook.md). Not run against a real cluster in this repo yet.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

Run = Callable[[list[str]], None]
Counts = Callable[[str], dict[str, int]]


def compare(src: dict[str, int], dst: dict[str, int]) -> list[str]:
    out = [f"{t}: missing after restore" for t in sorted(src.keys() - dst.keys())]
    out += [f"{t}: unexpected table" for t in sorted(dst.keys() - src.keys())]
    out += [f"{t}: {src[t]} rows -> {dst[t]}" for t in sorted(src.keys() & dst.keys()) if src[t] != dst[t]]
    if not src:
        out.append("source has no tables: nothing was proved")
    return out


def _sh(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def table_counts(dsn: str) -> dict[str, int]:
    import psycopg

    with psycopg.connect(dsn) as c:
        names = [r[0] for r in c.execute("select tablename from pg_tables where schemaname='public'")]
        return {n: c.execute(f'select count(*) from public."{n}"').fetchone()[0] for n in sorted(names)}


def drill(
    source_dsn: str,
    admin_dsn: str,
    scratch_db: str,
    rto_min: float,
    run: Run = _sh,
    counts: Counts = table_counts,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    t0 = clock()
    with tempfile.TemporaryDirectory() as d:
        dump = str(Path(d) / "db.dump")
        run(["pg_dump", "--format=custom", "--file", dump, source_dsn])
        run(["psql", admin_dsn, "-v", "ON_ERROR_STOP=1", "-c", f'drop database if exists "{scratch_db}"'])
        run(["psql", admin_dsn, "-v", "ON_ERROR_STOP=1", "-c", f'create database "{scratch_db}"'])
        scratch_dsn = admin_dsn.rsplit("/", 1)[0] + f"/{scratch_db}"
        run(["pg_restore", "--exit-on-error", "--no-owner", "--dbname", scratch_dsn, dump])
    elapsed_min = (clock() - t0) / 60
    problems = compare(counts(source_dsn), counts(scratch_dsn))
    if elapsed_min > rto_min:
        problems.append(f"elapsed {elapsed_min:.1f} min exceeds RTO target {rto_min} min")
    return {
        "at": datetime.now(UTC).isoformat(),
        "elapsed_min": round(elapsed_min, 2),
        "rto_target_min": rto_min,
        "problems": problems,
        "passed": not problems,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-dsn", required=True)
    ap.add_argument("--admin-dsn", required=True, help="superuser DSN ending in /<db>")
    ap.add_argument("--scratch-db", default="wl_dr_drill")
    ap.add_argument("--rto-min", type=float, required=True, help="no default: the target is a decision")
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
