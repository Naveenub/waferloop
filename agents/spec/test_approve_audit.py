"""The spec approval gate writes an audit record first (P5)."""

import json

import pytest
from audit_log import AuditLog, verify

from agents.spec.agent import DesignSpec, approve

SPEC = DesignSpec(
    name="counter",
    top="counter",
    summary="4-bit counter",
    ports=[{"name": "clk", "dir": "input", "width": 1}],
)


def test_approval_is_recorded_with_the_human_and_the_spec(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", key=b"k" * 32)
    done = approve(SPEC, " j.doe ", audit=log.append, tenant_id="acme")
    assert done.approved_by == "j.doe"
    rec = json.loads((tmp_path / "a.jsonl").read_text())
    assert (rec["actor"], rec["action"], rec["resource"], rec["outcome"], rec["tenant_id"]) == (
        "user:j.doe",
        "approval.spec",
        "spec:counter",
        "approved",
        "acme",
    )
    assert verify(tmp_path / "a.jsonl", key=b"k" * 32)[0]


def test_agent_names_cannot_approve_and_a_failed_audit_approves_nothing(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    with pytest.raises(ValueError, match="named human"):
        approve(SPEC, "agent", audit=log.append)
    assert log.head()[0] == 0

    def broken(**_):
        raise OSError("audit log unavailable")

    with pytest.raises(OSError):
        approve(SPEC, "j.doe", audit=broken)
    assert SPEC.approved_by is None
    assert approve(SPEC, "j.doe").approved_by == "j.doe"  # unchanged without audit
