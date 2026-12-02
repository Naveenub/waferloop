"""Tamper-evident audit log (README: immutable log of agent steps, tool calls, approvals).

Append-only JSONL, one record per line, hash-chained: `hash = sha256(prev_hash + canonical body)`.
`verify` detects an edited, deleted, inserted or reordered record. It cannot detect dropped tail
records, so periodically copy `head()` (seq, hash) somewhere the log writer cannot write (object
store with object lock, a ticket) and pass it back as `anchor` to `verify`.
Records hold names and ids, never payloads or secrets.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

GENESIS = "0" * 64


def _digest(prev: str, body: dict) -> str:
    return hashlib.sha256(
        (prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()
    ).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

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
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "r+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # serialize writers so the chain stays linear
            seq, prev = self.head()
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
            rec = {**body, "hash": _digest(prev, body)}
            f.write((json.dumps(rec, sort_keys=True) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
            return rec


def verify(path: str | Path, anchor: tuple[int, str] | None = None) -> tuple[bool, int, str]:
    """(ok, records_checked, reason). `anchor` is a saved head(); the log must contain it."""
    prev, n, anchored = GENESIS, 0, anchor is None
    for line in Path(path).read_text().splitlines():
        try:
            rec = json.loads(line)
            h = rec.pop("hash")
        except (ValueError, KeyError):
            return False, n, f"record {n + 1}: unreadable"
        if rec.get("seq") != n + 1 or rec.get("prev") != prev or _digest(prev, rec) != h:
            return False, n, f"record {n + 1}: chain broken"
        prev, n = h, n + 1
        if anchor and (n, h) == tuple(anchor):
            anchored = True
    if not anchored:
        return False, n, "anchor not found: log truncated or rewritten"
    return True, n, "ok"
