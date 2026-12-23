"""P6 pilot: partner CSV export (read-only) -> SPC -> excursion hypotheses -> human confirmation.

    PYTHONPATH=.:data:services/fab-ingest:services/fab-analytics \
        python -m tools.fab_pilot.run_pilot analyze --data DIR --tenant-id UUID [--tz Asia/Kolkata]
    python -m tools.fab_pilot.run_pilot confirm --file excursion.json --user NAME \
        (--rank N | --reject)

`analyze` only reads DIR and writes the report (refuses to overwrite one). The excursion stays `hypotheses_ready` until 
`confirm` is run by a named human. Baseline wafers (the first `--baseline-n` by time) are assumed in control, so a
named partner engineer must vet that window before any limit is trusted: `analyze` always requires `--baseline-vetted-by
NAME` (blank or placeholder names such as TBD are refused). The window is also screened automatically and the findings 
are recorded next to the vetter; a clean screen never replaces the human. `confirm` refuses a report whose baseline was 
not vetted.

`--persist` also stores the excursion in the `excursion` table (connects as wl_app via WL_APP_PG_URL, RLS enforced). 
`analyze` always needs `--agreement-ref`, the id of the signed data agreement (see docs/legal/partner-data-agreement.md); 
placeholders such as TBD are refused. `confirm --persist` needs `--tenant-id`.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid5

from audit_events import approval, audit_from_env
from fab_analytics import excursion, spc
from fab_analytics.tables import build_wafer_table
from fab_ingest import MemorySink
from fab_ingest.partner import PartnerConfig, ingest_partner_dir

from tools.fab_pilot import persist

_PLACEHOLDER_REFS = {"tbd", "todo", "none", "null", "n/a", "na", "pending", "unsigned", "xxx", "-"}


def valid_agreement_ref(ref: str | None) -> bool:
    """True for a real-looking agreement id: non-blank and not a placeholder like TBD."""
    r = (ref or "").strip()
    return bool(r) and r.lower() not in _PLACEHOLDER_REFS


def valid_vetter(name: str | None) -> bool:
    """True for a real-looking person name: non-blank and not a placeholder like TBD."""
    return valid_agreement_ref(name)


def analyze(
    data_dir: Path,
    cfg: PartnerConfig,
    param: str = "CD_nm",
    baseline_n: int = 50,
    sigma_k: float = 2.5,
    max_reject_rate: float = 0.05,
    baseline_vetted_by: str | None = None,
    agreement_ref: str | None = None,
    metro_step: str | None = None,
) -> dict:
    vetter = (baseline_vetted_by or "").strip()
    if not valid_vetter(vetter):
        raise ValueError(
            "the baseline window must be vetted by a named partner engineer before limits are "
            "trusted: pass --baseline-vetted-by NAME (not blank or a placeholder)"
        )
    sink = MemorySink()
    pi = ingest_partner_dir(data_dir, cfg, sink)
    rejected = pi.result.rejected
    total = sum(pi.result.published.values()) + len(rejected)
    if total == 0 or len(rejected) / total > max_reject_rate:
        raise ValueError(f"{len(rejected)}/{total} rows rejected, e.g. {rejected[:3]}")
    t = build_wafer_table(sink.topics, param, metro_step)
    if param not in t:
        raise ValueError(f"no metrology rows for param {param!r}")
    t = t.dropna(subset=[param]).reset_index(drop=True)
    if len(t) <= baseline_n:
        raise ValueError(f"{len(t)} measured wafers, need more than baseline_n={baseline_n}")
    factors = [c for c in t.columns if c.endswith("_tool")]
    if not factors:
        raise ValueError("no <step>_tool columns: track.csv has no equipment/chamber")

    x = t[param].to_numpy()
    findings = spc.vet_baseline(
        x[:baseline_n]
    )  # recorded for the human; never a substitute for one
    lim = spc.limits_from_baseline(x[:baseline_n])
    hits = spc.evaluate(x[baseline_n:], lim)
    report: dict = {
        "provenance": {
            "inputs_sha256": pi.sha256,
            "published": pi.result.published,
            "rejected": len(rejected),
            "reject_samples": rejected[:20],
            "superseded_rework_rows": len(pi.superseded),
            "superseded_samples": pi.superseded[:20],
            "param": param,
            "metro_step": metro_step,
            "baseline_n": baseline_n,
            "sigma_k": sigma_k,
            "agreement_ref": (agreement_ref or "").strip() or None,
        },
        "baseline": {
            "first_wafer": str(t["wafer_id"][0]),
            "last_wafer": str(t["wafer_id"][baseline_n - 1]),
            "first_ts": t["ts"][0].isoformat(),
            "last_ts": t["ts"][baseline_n - 1].isoformat(),
            "screen_findings": findings,
            "vetted_by": vetter,
            "status": "vetted_by_human",
        },
        "spc": {"cl": lim.cl, "ucl": lim.ucl, "lcl": lim.lcl, "n_hits": len(hits)},
        "excursion": None,
    }
    if not hits:
        return report

    first = baseline_n + min(h.index for h in hits)
    report["spc"] |= {
        "first_alarm_wafer": str(t["wafer_id"][first]),
        "rule": min(hits, key=lambda h: h.index).rule,
    }
    t["flag"] = (t[param] - lim.cl).abs() > sigma_k * lim.sigma
    hyps = excursion.rank_commonality(t, "flag", factors)
    detected: datetime = t["ts"][first].to_pydatetime()
    rec = excursion.open_excursion(uuid5(cfg.tenant_id, "fab"), detected)
    rec = excursion.attach_hypotheses(rec, hyps)
    report["excursion"] = json.loads(rec.model_dump_json())
    return report


def closeout(doc: dict) -> dict:
    """The facts P6 asks to be pasted into docs/phase-6-checklist.md: hypothesis, p-adjusted, who confirmed (or rejected),
    who vetted the baseline, which agreement, and the input hashes."""
    e, rc = doc["excursion"], doc["excursion"].get("root_cause") or {}
    h = rc.get("confirmed") or {}
    return {
        "excursion_id": e["id"],
        "status": e["status"],
        "confirmed_by": e["confirmed_by"],
        "confirmed_at": rc.get("confirmed_at"),
        "hypothesis": {
            k: h.get(k) for k in ("factor", "level", "p_value", "p_adjusted", "evidence")
        }
        if h
        else None,
        "baseline_vetted_by": doc["baseline"]["vetted_by"],
        "agreement_ref": doc["provenance"]["agreement_ref"],
        "inputs_sha256": doc["provenance"]["inputs_sha256"],
    }


def confirm_file(
    path: Path,
    user: str,
    rank: int | None,
    db=None,
    tenant_id: UUID | None = None,
    audit=None,
    ensure_row: bool = False,
):
    doc = json.loads(path.read_text())
    b = doc.get("baseline") or {}
    if b.get("status") != "vetted_by_human" or not valid_vetter(b.get("vetted_by")):
        raise PermissionError("baseline window was not vetted by a named human; re-run analyze")
    if not doc.get("excursion"):
        raise ValueError("this report has no excursion (no SPC alarm): nothing to confirm")
    rec = excursion.ExcursionRecord.model_validate(doc["excursion"])
    decided = excursion.confirm(rec, user, rank)
    if db is not None:  # store first: a failed DB write leaves the file undecided and retryable
        if ensure_row:  # analyze may have run without --persist; insert the pending row once
            persist.persist_excursion(db, tenant_id, rec, audit=audit, exist_ok=True)
        persist.persist_decision(db, tenant_id, decided, audit=audit)  # audited in its transaction
    elif audit is not None:  # no database: the human decision is still recorded before the file
        approval(
            audit,
            actor=f"user:{user.strip()}",
            kind="excursion",
            resource=f"excursion:{rec.id}",
            outcome=decided.status,
            tenant_id=str(tenant_id) if tenant_id else None,
        )
    doc["excursion"] = json.loads(decided.model_dump_json())
    path.write_text(json.dumps(doc, indent=2))
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fab_pilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("--data", type=Path, required=True)
    a.add_argument("--tenant-id", type=UUID, required=True)
    a.add_argument("--tz")
    a.add_argument("--columns", type=Path, help="JSON {our_column: partner_header}")
    a.add_argument("--ts-format", help="strptime format if timestamps are not ISO 8601")
    a.add_argument("--wide", type=Path, help="JSON {param: partner_header} for wide metrology")
    a.add_argument("--units", type=Path, help="JSON {param: unit}; required with --wide")
    a.add_argument("--param", default="CD_nm")
    a.add_argument("--metro-step", help="metrology step to use when --param is read at several")
    a.add_argument("--baseline-n", type=int, default=50)
    a.add_argument("--sigma-k", type=float, default=2.5, help="flag wafers beyond k sigma")
    a.add_argument("--max-reject-rate", type=float, default=0.05)
    a.add_argument(
        "--baseline-vetted-by",
        required=True,
        help="name of the partner engineer who vetted the baseline window (required)",
    )
    a.add_argument("--out", type=Path, default=Path("excursion.json"))
    a.add_argument(
        "--agreement-ref",
        required=True,
        help="id of the signed partner data agreement (required; no placeholders)",
    )
    a.add_argument("--persist", action="store_true", help="also write the excursion to Postgres")
    c = sub.add_parser("confirm")
    c.add_argument("--file", type=Path, required=True)
    c.add_argument("--user", required=True)
    c.add_argument("--tenant-id", type=UUID, help="required with --persist")
    c.add_argument("--persist", action="store_true", help="record the decision in Postgres")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--rank", type=int)
    g.add_argument("--reject", action="store_true")
    args = ap.parse_args(argv)
    audit = audit_from_env()  # WL_AUDIT_PATH / WL_AUDIT_HMAC_KEY; WL_AUDIT_REQUIRED=1 insists

    if args.cmd == "analyze" and not valid_agreement_ref(args.agreement_ref):
        ap.error(
            "--agreement-ref must be the id of the signed data agreement, not blank or a "
            "placeholder (no partner data is analyzed without one)"
        )
    if args.cmd == "analyze" and not valid_vetter(args.baseline_vetted_by):
        ap.error(
            "--baseline-vetted-by must name the partner engineer who vetted the baseline "
            "window, not blank or a placeholder"
        )
    if args.persist and args.cmd == "confirm" and args.tenant_id is None:
        ap.error("--persist needs --tenant-id")

    if args.cmd == "analyze":
        cols = json.loads(args.columns.read_text()) if args.columns else {}
        cfg = PartnerConfig(
            tenant_id=args.tenant_id,
            tz=args.tz,
            columns=cols,
            ts_format=args.ts_format,
            wide_params=json.loads(args.wide.read_text()) if args.wide else {},
            units=json.loads(args.units.read_text()) if args.units else {},
        )
        report = analyze(
            args.data,
            cfg,
            args.param,
            args.baseline_n,
            sigma_k=args.sigma_k,
            max_reject_rate=args.max_reject_rate,
            baseline_vetted_by=args.baseline_vetted_by,
            agreement_ref=args.agreement_ref,
            metro_step=args.metro_step,
        )
        with args.out.open("x") as f:  # never overwrite a report that may hold a human decision
            json.dump(report, f, indent=2)
        if args.persist and report["excursion"] is not None:
            conn = persist.connect()
            try:
                rec = excursion.ExcursionRecord.model_validate(report["excursion"])
                persist.persist_excursion(conn, args.tenant_id, rec, audit=audit)
            finally:
                conn.close()
    else:
        conn = persist.connect() if args.persist else None
        try:
            report = confirm_file(
                args.file,
                args.user,
                None if args.reject else args.rank,
                conn,
                args.tenant_id,
                audit,
                ensure_row=True,
            )
        finally:
            if conn is not None:
                conn.close()
    print(json.dumps(report["excursion"], indent=2))
    if args.cmd == "confirm":  # paste this line into docs/phase-6-checklist.md to close P6
        print("PILOT-DECISION " + json.dumps(closeout(report), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
