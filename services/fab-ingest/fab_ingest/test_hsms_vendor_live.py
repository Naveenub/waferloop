"""HSMS against a REAL tool or its vendor simulator (not the in-repo `HsmsEquipment`).

Skipped unless WL_HSMS_LIVE_ENDPOINT and WL_HSMS_LIVE_DICT are set:

    WL_HSMS_LIVE_ENDPOINT=host:port          the tool, or its TLS tunnel (stunnel) in front of it
    WL_HSMS_LIVE_DICT=etch01.toml            that tool's dictionary TOML (from its data dictionary)
    WL_HSMS_LIVE_TLS_DIR=dir                 optional: ca.pem, host.pem, host.key for mutual TLS
    WL_HSMS_LIVE_TLS_NAME=name               optional: hostname on the tool's certificate
    WL_HSMS_LIVE_PLAINTEXT=1                 a non-loopback tool with no TLS (lab only)
    WL_HSMS_LIVE_U4=1                        the tool demands U4-width DATAID/RPTID/VID/CEID
    WL_HSMS_LIVE_ONLINE=1                    send S1F17 (the tool boots host-offline)
    WL_HSMS_LIVE_EVENTS=2                    event reports to wait for (default 2)
    WL_HSMS_LIVE_TIMEOUT=120                 seconds to wait for them (default 120)

    make hsms-live        (or: pytest services/fab-ingest -k vendor_live -s)

The tool or simulator has to process a wafer, or replay a scenario, while the test waits. The test
passes only if the session reaches COMMUNICATING, the tool accepts S2F33/S2F35/S2F37 with a zero
ACK, at least WL_HSMS_LIVE_EVENTS reports arrive, and the collector rejects none of them. The
`HSMS-LIVE {...}` line it prints is the record to paste into docs/phase-3-checklist.md when ticking
the real-tool item.
"""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

ENDPOINT = os.environ.get("WL_HSMS_LIVE_ENDPOINT")
DICT = os.environ.get("WL_HSMS_LIVE_DICT")
pytestmark = pytest.mark.skipif(
    not (ENDPOINT and DICT), reason="set WL_HSMS_LIVE_ENDPOINT and WL_HSMS_LIVE_DICT"
)
pytest.importorskip("secsgem")

from fab_ingest import MemorySink  # noqa: E402
from fab_ingest.dictionary import DataDictionary  # noqa: E402
from fab_ingest.hsms import HsmsCollector  # noqa: E402
from fab_ingest.tls import TlsConfig  # noqa: E402

TOOL = "TOOL-LIVE"


def _tls() -> TlsConfig | None:
    d = os.environ.get("WL_HSMS_LIVE_TLS_DIR")
    if not d:
        return None
    root = Path(d)
    return TlsConfig(
        ca_file=str(root / "ca.pem"),
        cert_file=str(root / "host.pem"),
        key_file=str(root / "host.key"),
        server_hostname=os.environ.get("WL_HSMS_LIVE_TLS_NAME"),
    )


def test_real_tool_accepts_host_report_setup_and_every_event_decodes():
    assert ENDPOINT and DICT
    host, _, port = ENDPOINT.rpartition(":")
    want = int(os.environ.get("WL_HSMS_LIVE_EVENTS", "2"))
    wait = float(os.environ.get("WL_HSMS_LIVE_TIMEOUT", "120"))
    sink = MemorySink()
    col = HsmsCollector(
        {TOOL: (host, int(port))},
        uuid4(),
        {TOOL: uuid4()},
        sink,
        default_dictionary=DataDictionary.from_toml(DICT),
        tls=_tls(),
        allow_insecure=os.environ.get("WL_HSMS_LIVE_PLAINTEXT") == "1",
        setup_reports=True,
        u4_ids=os.environ.get("WL_HSMS_LIVE_U4") == "1",
        request_online=os.environ.get("WL_HSMS_LIVE_ONLINE") == "1",
    )
    try:
        col.start()  # raises ConnectionError on TLS failure, no COMMUNICATING, or a non-zero ACK
        got = col.wait_for(want, timeout=wait)
        rejected = list(col.ingestor.result.rejected)
        print(
            "\nHSMS-LIVE "
            + json.dumps(
                {
                    "endpoint": ENDPOINT,
                    "tls": _tls() is not None,
                    "u4_ids": os.environ.get("WL_HSMS_LIVE_U4") == "1",
                    "received": col.received,
                    "events": len(sink.topics["eqp.events"]),
                    "rejected": rejected[:5],
                }
            )
        )
        assert got, f"only {col.received}/{want} reports within {wait:.0f}s: did the tool run?"
        assert not rejected, rejected[:5]
        assert sink.topics["eqp.events"], "reports arrived but none became an eqp.events record"
    finally:
        col.stop()
