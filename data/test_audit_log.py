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
