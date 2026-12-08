import json
import threading

from audit_log import GENESIS, AuditLog, verify


def _log(tmp_path, n=3):
    log = AuditLog(tmp_path / "a.jsonl")
    for i in range(n):
        log.append("user:a", "tool.call", f"r{i}", "allow", tenant_id="t1")
    return log


def test_empty_and_chain(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    assert log.head() == (0, GENESIS)
    _log(tmp_path)
    assert verify(tmp_path / "a.jsonl")[:2] == (True, 3)


def test_edit_delete_reorder_detected(tmp_path):
    _log(tmp_path)
    p = tmp_path / "a.jsonl"
    lines = p.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["outcome"] = "deny"
    for bad in (
        [lines[0], json.dumps(rec), lines[2]],  # edited
        [lines[0], lines[2]],  # middle deleted
        [lines[0], lines[2], lines[1]],  # reordered
        [lines[0], "not json", lines[2]],  # garbage
    ):
        p.write_text("\n".join(bad) + "\n")
        assert not verify(p)[0]
    p.write_text("\n".join(lines) + "\n")
    assert verify(p)[0]


def test_tail_truncation_needs_anchor(tmp_path):
    log = _log(tmp_path)
    anchor = log.head()
    p = tmp_path / "a.jsonl"
    p.write_text("\n".join(p.read_text().splitlines()[:2]) + "\n")
    assert verify(p)[0]  # undetectable without an anchor
    ok, _, why = verify(p, anchor)
    assert not ok and "anchor" in why


def test_concurrent_writers_keep_one_chain(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    ts = [
        threading.Thread(target=lambda: [log.append("u", "a", "r", "allow") for _ in range(10)])
        for _ in range(4)
    ]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert verify(tmp_path / "a.jsonl")[:2] == (True, 40)


def test_pentest_keyed_chain_cannot_be_rewritten_without_the_key(tmp_path):
    """PT-04: an unkeyed chain can be recomputed end to end by whoever can write the file."""
    from audit_log import _digest

    path = tmp_path / "k.jsonl"
    log = AuditLog(path, key=b"secret-key")
    for i in range(3):
        log.append("agent:x", "call", f"r{i}", "deny")
    assert verify(path, key=b"secret-key")[0] and not verify(path)[0]
    prev, out = GENESIS, []
    for ln in path.read_text().splitlines():  # attacker recomputes with plain sha256
        r = json.loads(ln)
        r.pop("hash")
        r["outcome"], r["prev"] = "allow", prev
        prev = _digest(prev, r)
        out.append(json.dumps({**r, "hash": prev}, sort_keys=True))
    path.write_text("\n".join(out) + "\n")
    assert not verify(path, key=b"secret-key")[0]


def test_pentest_append_refuses_symlink_and_survives_blank_tail(tmp_path):
    import pytest

    (tmp_path / "link.jsonl").symlink_to(tmp_path / "victim")
    with pytest.raises(OSError):
        AuditLog(tmp_path / "link.jsonl").append("a", "b", "c", "d")
    assert not (tmp_path / "victim").exists()
    log = _log(tmp_path)
    with (tmp_path / "a.jsonl").open("a") as f:
        f.write("\n")  # trailing blank line must not wedge the logger
    assert log.append("a", "b", "c", "d")["seq"] == 4
    assert verify(tmp_path / "a.jsonl", anchor=(0, GENESIS))[0] is False
