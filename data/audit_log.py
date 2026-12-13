"""Tamper-evident audit log (README: immutable log of agent steps, tool calls, approvals).

Append-only JSONL, one record per line, hash-chained: `hash = sha256(prev_hash + canonical body)`. `verify` detects an 
edited, deleted, inserted or reordered record. It cannot detect dropped tail records, so periodically copy `head()` 
(seq, hash) somewhere the log writer cannot write and pass it back as `anchor` to `verify`. `audit_ship` does both: it 
ships the log to Postgres and to an object-lock bucket and writes the anchors there. Records hold names and ids, never 
payloads or secrets.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

GENESIS = "0" * 64


def _digest(prev: str, body: dict, key: bytes | None = None) -> str:
    msg = (prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()
    # With a key the chain is an HMAC: someone who can write the file but does not hold the key
    # cannot recompute a consistent chain. Without it, only a saved anchor catches a full rewrite.
    return (
        hmac.new(key, msg, hashlib.sha256).hexdigest() if key else hashlib.sha256(msg).hexdigest()
    )


class AuditLog:
    def __init__(self, path: str | Path, key: bytes | None = None):
        self.path, self.key = Path(path), key
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _head_from(self, f) -> tuple[int, str]:
        """Last record read through the already-locked descriptor (no second open by path)."""
        f.seek(0)
        last = None
        for line in f:
            if line.strip():
                last = line
        if not last:
            return 0, GENESIS
        rec = json.loads(last)
        return rec["seq"], rec["hash"]

    def head(self) -> tuple[int, str]:
        """(seq, hash) of the last record, (0, GENESIS) when empty."""
        last = None
        with self.path.open("rb") if self.path.exists() else open(os.devnull, "rb") as f:
            for last in f:  # noqa: B007 - keep the final line
                pass
        if not last:
            return 0, GENESIS
        rec = json.loads(last)
        return rec["seq"], rec["hash"]

    def append(
        self,
        actor: str,
        action: str,
        resource: str,
        outcome: str,
        tenant_id: str | None = None,
        detail: dict | None = None,
    ) -> dict:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # serialize writers so the chain stays linear
            seq, prev = self._head_from(f)
            body = {
                "seq": seq + 1,
                "ts": datetime.now(UTC).isoformat(),
                "tenant_id": tenant_id,
                "actor": actor,
                "action": action,
                "resource": resource,
                "outcome": outcome,
                "detail": detail or {},
                "prev": prev,
            }
            rec = {**body, "hash": _digest(prev, body, self.key)}
            f.write((json.dumps(rec, sort_keys=True) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
            return rec


def verify_lines(
    lines: Iterable[str],
    anchor: tuple[int, str] | None = None,
    key: bytes | None = None,
    anchors: Iterable[tuple[int, str]] = (),
) -> tuple[bool, int, str]:
    """`verify` over any source of JSONL lines (a file, shipped segments, Postgres rows).

    Every (seq, hash) in `anchor` and `anchors` must appear in the chain."""
    want = {tuple(a) for a in anchors}
    if anchor is not None:
        want.add(tuple(anchor))
    prev, n = GENESIS, 0
    for line in lines:
        try:
            rec = json.loads(line)
            h = rec.pop("hash")
        except (ValueError, KeyError, AttributeError):
            return False, n, f"record {n + 1}: unreadable"
        if rec.get("seq") != n + 1 or rec.get("prev") != prev or _digest(prev, rec, key) != h:
            return False, n, f"record {n + 1}: chain broken"
        prev, n = h, n + 1
        want.discard((n, h))
    if n == 0:
        want.discard((0, GENESIS))
    if want:
        return False, n, "anchor not found: log truncated or rewritten"
    return True, n, "ok"


def verify(
    path: str | Path, anchor: tuple[int, str] | None = None, key: bytes | None = None
) -> tuple[bool, int, str]:
    """(ok, records_checked, reason). `anchor` is a saved head(); the log must contain it."""
    p = Path(path)
    if p.is_symlink():
        return False, 0, "log path is a symlink"
    return verify_lines(p.read_text().splitlines(), anchor, key)
