"""Ship the audit log off the writer's disk and anchor it (P5).

The writers (`mcp_fab`, `mcp_eda`, `fab_pilot`) append to a hash-chained JSONL file. A writer that is compromised can 
rewrite or truncate that file, so a scheduled job copies it to places the writer cannot reach:

  * Postgres table `audit_event` (migration 0005): append-only by trigger, one writer role (`wl_audit`), the chain is 
    re-checked in the database on every insert.
  * An S3 bucket with Object Lock: each batch of records becomes one immutable segment object and every run writes an 
    anchor object (seq + hash of the shipped head). Retention is COMPLIANCE mode: nobody, root included, can delete or 
    shorten it before it expires.

    python -m audit_ship ship     # copy new records to every configured sink
    python -m audit_ship anchor   # ship, then write an anchor to the object-lock bucket
    python -m audit_ship verify   # re-check the shipped copies against every anchor

`ship` re-verifies the whole local chain (with the HMAC key) and refuses when the log no longer contains what was already 
shipped, so a rewritten or truncated log is never shipped over good history. Configuration is environment only:

    WL_AUDIT_PATH            local log (ship, anchor); the job mounts it read-only
    WL_AUDIT_HMAC_KEY        the writers' chain key; required unless WL_AUDIT_ALLOW_UNKEYED=1
    WL_AUDIT_PG_URL          Postgres sink, connecting as `wl_audit` (never the owner)
    WL_AUDIT_S3_BUCKET       object-lock bucket (WL_AUDIT_S3_ENDPOINT, WL_AUDIT_S3_PREFIX=audit,
                             standard AWS_* credentials)
    WL_AUDIT_RETENTION_DAYS  no default: retention is a policy decision (needs the `audit` extra)

Anchors are only meaningful in the object-lock bucket, so `anchor` needs that sink.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from audit_log import GENESIS, verify_lines

BATCH = 5000


class ShipError(RuntimeError):
    """Refused to ship, anchor or verify; the scheduled job must fail so it alerts."""


class Sink(Protocol):
    name: str

    def head(self) -> tuple[int, str]: ...

    def put_segment(self, lines: list[str]) -> None: ...

    def lines(self) -> Iterator[str]: ...


def read_log(path: str | Path) -> list[str]:
    p = Path(path)
    if p.is_symlink():
        raise ShipError("log path is a symlink")
    # Not written yet is an empty log. A log that vanished after records were shipped still fails:
    # the sink's head is then missing from it.
    return p.read_text().splitlines() if p.exists() else []


def ship(path: str | Path, sink: Sink, key: bytes | None = None, batch: int = BATCH) -> int:
    """Append the records the sink does not have yet; returns how many were shipped."""
    lines = read_log(path)
    shipped = sink.head()
    # (0, GENESIS) means nothing shipped yet: any chain is acceptable, so no anchor to look for
    ok, _, why = verify_lines(lines, anchor=shipped if shipped[0] else None, key=key)
    if not ok:
        raise ShipError(f"{sink.name}: refusing to ship ({why})")
    new = lines[shipped[0] :]  # verified chain: line i is seq i + 1
    for i in range(0, len(new), batch):
        sink.put_segment(new[i : i + batch])
    return len(new)


def verify_sink(
    sink: Sink, key: bytes | None = None, anchors: Iterable[tuple[int, str]] = ()
) -> tuple[bool, int, str]:
    return verify_lines(sink.lines(), key=key, anchors=anchors)


def _seq_hash(line: str) -> tuple[int, str]:
    rec = json.loads(line)
    return rec["seq"], rec["hash"]


# ------------------------------------------------------------------ object store with Object Lock


class ObjectLockSink:
    """Segments `segments/<first>-<last>.jsonl` and anchors `anchors/<seq>.json`, each written once with COMPLIANCE 
    retention. `s3` is a boto3 S3 client (any object with the same methods)."""

    name = "object-lock"

    def __init__(
        self,
        s3: Any,
        bucket: str,
        prefix: str = "audit",
        retention_days: int | None = None,
        now=lambda: datetime.now(UTC),
    ):
        if retention_days is None or retention_days < 1:
            raise ValueError("retention_days must be set (>= 1): it is a policy decision")
        self.s3, self.bucket, self.prefix = s3, bucket, prefix.strip("/")
        self.retention, self._now = timedelta(days=retention_days), now

    def preflight(self) -> None:
        """Refuse a bucket without Object Lock: its objects could be deleted or overwritten."""
        try:
            cfg = self.s3.get_object_lock_configuration(Bucket=self.bucket)
            enabled = cfg["ObjectLockConfiguration"]["ObjectLockEnabled"] == "Enabled"
        except Exception as e:  # noqa: BLE001 - any failure means the lock is not proven
            raise ShipError(f"bucket {self.bucket}: cannot confirm Object Lock ({e})") from e
        if not enabled:
            raise ShipError(f"bucket {self.bucket}: Object Lock is not enabled")

    def _keys(self, sub: str) -> list[str]:
        keys: list[str] = []
        token = None
        while True:
            kw: dict[str, Any] = {"Bucket": self.bucket, "Prefix": f"{self.prefix}/{sub}/"}
            if token:
                kw["ContinuationToken"] = token
            r = self.s3.list_objects_v2(**kw)
            keys += [o["Key"] for o in r.get("Contents", [])]
            token = r.get("NextContinuationToken")
            if not r.get("IsTruncated"):
                return sorted(keys)  # zero-padded names: lexical order is numeric order

    def _get(self, key: str) -> str:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read().decode()

    def _exists(self, key: str) -> bool:
        r = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=key, MaxKeys=1)
        return any(o["Key"] == key for o in r.get("Contents", []))

    def _put(self, key: str, body: str) -> None:
        self.s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body.encode(),
            ContentType="application/x-ndjson" if key.endswith(".jsonl") else "application/json",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=self._now() + self.retention,
        )

    def head(self) -> tuple[int, str]:
        keys = self._keys("segments")
        if not keys:
            return 0, GENESIS
        last = [ln for ln in self._get(keys[-1]).splitlines() if ln.strip()][-1]
        seq, h = _seq_hash(last)
        if not keys[-1].endswith(f"-{seq:012d}.jsonl"):
            raise ShipError(f"{keys[-1]}: name does not match its last record (seq {seq})")
        return seq, h

    def put_segment(self, lines: list[str]) -> None:
        first, last = _seq_hash(lines[0])[0], _seq_hash(lines[-1])[0]
        key = f"{self.prefix}/segments/{first:012d}-{last:012d}.jsonl"
        if self._exists(key):  # a locked object is never replaced, so a clash is a real fault
            raise ShipError(f"{key} already exists")
        self._put(key, "\n".join(lines) + "\n")

    def lines(self) -> Iterator[str]:
        for key in self._keys("segments"):
            yield from (ln for ln in self._get(key).splitlines())

    def put_anchor(self, seq: int, h: str) -> bool:
        """False when this exact anchor is already there; raises if it exists with another hash."""
        key = f"{self.prefix}/anchors/{seq:012d}.json"
        if self._exists(key):
            old = json.loads(self._get(key))
            if old.get("hash") != h:
                raise ShipError(f"{key} holds a different hash: shipped history was rewritten")
            return False
        self._put(key, json.dumps({"seq": seq, "hash": h, "ts": self._now().isoformat()}))
        return True

    def anchors(self) -> list[tuple[int, str]]:
        out = []
        for key in self._keys("anchors"):
            a = json.loads(self._get(key))
            out.append((a["seq"], a["hash"]))
        return out


# ------------------------------------------------------------------ Postgres


_INSERT = (
    "insert into audit_event"
    " (seq, tenant_id, ts, actor, action, resource, outcome, prev, hash, raw)"
    " values (%s, %s, %s::timestamptz, %s, %s, %s, %s, %s, %s, %s)"
)


class PostgresSink:
    """Table `audit_event` (migration 0005) through a psycopg 3 connection in autocommit mode."""

    name = "postgres"

    def __init__(self, conn: Any):
        self.conn = conn

    def preflight(self) -> None:
        """Refuse a superuser or the table owner: they can drop the triggers and rewrite history."""
        cur = self.conn.cursor()
        cur.execute(
            "select rolsuper, pg_has_role(current_user, c.relowner, 'USAGE') from pg_roles r, "
            "pg_class c where r.rolname = current_user and c.relname = 'audit_event' "
            "and c.relnamespace = current_schema()::regnamespace"
        )
        row = cur.fetchone()
        if row is None:
            raise ShipError("table audit_event not found (run migration 0005)")
        if row[0] or row[1]:
            raise ShipError("connect as wl_audit: a superuser or the table owner can rewrite it")

    def head(self) -> tuple[int, str]:
        cur = self.conn.cursor()
        cur.execute("select seq, hash from audit_event order by seq desc limit 1")
        row = cur.fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def put_segment(self, lines: list[str]) -> None:
        rows = []
        for ln in lines:
            r = json.loads(ln)
            rows.append(
                (
                    r["seq"],
                    r["tenant_id"],
                    r["ts"],
                    r["actor"],
                    r["action"],
                    r["resource"],
                    r["outcome"],
                    r["prev"],
                    r["hash"],
                    ln,
                )
            )
        with self.conn.transaction():  # all or nothing; the trigger re-checks the chain
            self.conn.cursor().executemany(_INSERT, rows)

    def lines(self) -> Iterator[str]:
        cur = self.conn.cursor()
        cur.execute("select raw from audit_event order by seq")
        for (raw,) in cur:
            yield raw


# ------------------------------------------------------------------ CLI


def _key(env: Mapping[str, str]) -> bytes | None:
    key = env.get("WL_AUDIT_HMAC_KEY", "").encode() or None
    if key is None and env.get("WL_AUDIT_ALLOW_UNKEYED") != "1":
        raise ShipError("WL_AUDIT_HMAC_KEY is not set (an unkeyed chain can be recomputed)")
    return key


def sinks_from_env(env: Mapping[str, str]) -> list[Any]:
    sinks: list[Any] = []
    if env.get("WL_AUDIT_S3_BUCKET"):
        import boto3  # `pip install waferloop[audit]`

        days = env.get("WL_AUDIT_RETENTION_DAYS", "").strip()
        if not days.isdigit():
            raise ShipError("WL_AUDIT_RETENTION_DAYS must be set to a whole number of days")
        s3 = boto3.client(
            "s3",
            endpoint_url=env.get("WL_AUDIT_S3_ENDPOINT") or None,
            region_name=env.get("AWS_DEFAULT_REGION", "us-east-1"),
        )
        sinks.append(
            ObjectLockSink(
                s3, env["WL_AUDIT_S3_BUCKET"], env.get("WL_AUDIT_S3_PREFIX", "audit"), int(days)
            )
        )
    if env.get("WL_AUDIT_PG_URL"):
        import psycopg

        sinks.append(PostgresSink(psycopg.connect(env["WL_AUDIT_PG_URL"], autocommit=True)))
    if not sinks:
        raise ShipError("set WL_AUDIT_S3_BUCKET and/or WL_AUDIT_PG_URL")
    for s in sinks:
        s.preflight()
    return sinks


def run(cmd: str, env: Mapping[str, str]) -> dict:
    key = _key(env)
    sinks = sinks_from_env(env)
    lock = next((s for s in sinks if isinstance(s, ObjectLockSink)), None)
    out: dict[str, Any] = {"cmd": cmd}
    if cmd in ("ship", "anchor"):
        path = env.get("WL_AUDIT_PATH", "").strip()
        if not path:
            raise ShipError("WL_AUDIT_PATH is not set")
        out["shipped"] = {s.name: ship(path, s, key) for s in sinks}
        if cmd == "anchor":
            if lock is None:
                raise ShipError("anchor needs WL_AUDIT_S3_BUCKET (the object-lock sink)")
            seq, h = lock.head()
            out["anchor"] = {"seq": seq, "hash": h}
            if seq:
                out["anchor"]["written"] = lock.put_anchor(seq, h)
    else:
        if lock is None:
            raise ShipError("verify needs the anchors in the object-lock bucket")
        anchors = lock.anchors()
        out["anchors"] = len(anchors)
        out["verified"] = {}
        for s in sinks:
            ok, n, why = verify_sink(s, key, anchors)
            out["verified"][s.name] = {"ok": ok, "records": n, "reason": why}
            if not ok:
                raise ShipError(f"{s.name}: {why}")
        path = env.get("WL_AUDIT_PATH", "").strip()
        if path:  # the writer's copy must still contain every anchor
            ok, n, why = verify_lines(read_log(path), key=key, anchors=anchors)
            out["verified"]["local"] = {"ok": ok, "records": n, "reason": why}
            if not ok:
                raise ShipError(f"local log: {why}")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in ("ship", "anchor", "verify"):
        print("usage: python -m audit_ship ship|anchor|verify", file=sys.stderr)
        return 2
    try:
        print(json.dumps(run(argv[0], os.environ), sort_keys=True))
    except ShipError as e:
        print(f"audit_ship: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
