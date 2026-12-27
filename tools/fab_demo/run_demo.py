"""P3 demo: simulated SECS/GEM line -> ingest -> SPC -> FDC -> root-cause hypotheses -> human gate.

    make fab-demo
Prints a JSON report. The excursion stays `hypotheses_ready` until a named human confirms it.
"""

import json
from datetime import UTC, datetime
from uuid import UUID

import numpy as np
from fab_analytics import excursion, fdc, spc
from fab_analytics.tables import build_wafer_table
from fab_ingest import MemorySink, ingest
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

FAB_ID = UUID("00000000-0000-0000-0000-00000000fab2")
BASELINE_N = 50


HSMS_ATTEMPTS = 3


def _start_line(sink, ids):
    """Start the simulated tools and a host connected to all of them.

    secsgem 0.3.0's passive side (only the simulator here) can read Select.req before it has marked itself connected,
    and may then never recover. A failed start therefore replaces the tools and the host, on new ports.
    """
    import socket

    from fab_ingest.hsms import HsmsCollector, HsmsEquipment
    from fab_ingest.sim import EQUIPMENT

    for attempt in range(1, HSMS_ATTEMPTS + 1):
        ports = {}
        for n in EQUIPMENT:
            with socket.socket() as sk:
                sk.bind(("127.0.0.1", 0))
                ports[n] = sk.getsockname()[1]
        eqs = {n: HsmsEquipment(n, port=p) for n, p in ports.items()}
        for e in eqs.values():
            e.start()
        col = HsmsCollector({n: ("127.0.0.1", p) for n, p in ports.items()}, TENANT_ID, ids, sink)
        try:
            col.start()
            return eqs, col
        except ConnectionError:
            _stop_line(eqs, col)
            if attempt == HSMS_ATTEMPTS:
                raise


def _stop_line(eqs, col) -> None:
    for e in eqs.values():  # equipment before host (secsgem 0.3.0 passive-side quirk)
        e.stop()
    col.stop()


def _ingest_over_hsms(out, sink, ids) -> dict:
    """Each simulated tool is a real HSMS endpoint on localhost; the host connects to every one."""
    from fab_ingest.hsms import replay

    eqs, col = _start_line(sink, ids)
    try:
        sent = replay(out.messages, eqs)
        if not col.wait_for(sent, timeout=120):
            raise TimeoutError(f"host received {col.received}/{sent} messages")
        for m in out.measurements:  # metrology arrives from the MES feed, not from the tools
            col.ingestor.feed_measurement(m)
        return col.ingestor.result
    finally:
        _stop_line(eqs, col)
        

def run(confirm_as: str | None = None, seed: int = 11, hsms: bool = False) -> dict:
    ids = equipment_ids()
    fault = Fault("ETCH-02", "B", start_wafer=60)
    out = simulate_line(n_lots=40, wafers_per_lot=5, fault=fault, seed=seed)
    sink = MemorySink()
    if hsms:
        res = _ingest_over_hsms(out, sink, ids)
    else:
        res = ingest(out.messages, out.measurements, sink, TENANT_ID, ids)

    t = build_wafer_table(sink.topics)
    x = t["CD_nm"].to_numpy()
    lim = spc.limits_from_baseline(x[:BASELINE_N])
    hits = spc.evaluate(x[BASELINE_N:], lim)
    report: dict = {
        "ingest": {"published": res.published, "rejected": len(res.rejected)},
        "spc": {"cl": lim.cl, "ucl": lim.ucl, "lcl": lim.lcl, "n_hits": len(hits)},
    }
    if not hits:
        return report | {"excursion": None}

    first = BASELINE_N + min(h.index for h in hits)
    cs = spc.cusum_alarm(x[BASELINE_N:], lim)
    report["spc"] |= {
        "first_alarm_wafer": first,
        "rule": min(hits, key=lambda h: h.index).rule,
        "cusum_shift_start_wafer": BASELINE_N + cs[1] if cs else None,
        "true_fault_start_wafer": fault.start_wafer,
    }

    cols = ["rf_power_W", "pressure_mTorr"]
    model = fdc.FdcModel(var_explained=0.9).fit(t[cols].iloc[:BASELINE_N])
    sc = model.score(t[cols])
    alarmed = sc.alarm & (np.arange(len(t)) >= BASELINE_N)
    bad = (
        int(np.argmax(np.where(alarmed, sc.t2, -np.inf))) if alarmed.any() else None
    )  # worst wafer
    report["fdc"] = {
        "alarms_after_baseline": int(sc.alarm[BASELINE_N:].sum()),
        "top_contributor": model.contributions(t[cols], bad, top=1)[0][0]
        if bad is not None
        else None,
    }

    t["flag"] = (t["CD_nm"] - lim.cl).abs() > 2.5 * lim.sigma
    hyps = excursion.rank_commonality(t, "flag", ["etch_tool", "litho_tool", "dep_tool"])
    rec = excursion.open_excursion(FAB_ID, datetime.now(UTC))
    rec = excursion.attach_hypotheses(rec, hyps)
    if confirm_as:  # in production this is the approval gate in the UI, not the agent
        rec = excursion.confirm(rec, confirm_as, 0)
    report["excursion"] = json.loads(rec.model_dump_json())
    report["expected_tool"] = f"{str(ids[fault.equipment])[-4:]}/{fault.chamber}"
    return report


if __name__ == "__main__":
    import sys

    print(json.dumps(run(hsms="--hsms" in sys.argv), indent=2))
