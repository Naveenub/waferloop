"""Excursion lifecycle and equipment-commonality root-cause ranking (Fab-analyst, read-only).

The ranking only proposes. `confirm` is the single place that sets `confirmed_by`, and it needs a
named human; nothing here writes to equipment or recipes.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pandas as pd
from pydantic import BaseModel, Field
from scipy.stats import fisher_exact


class Hypothesis(BaseModel):
    factor: str
    level: str
    flagged_in_level: int
    n_level: int
    flag_rate_level: float
    flag_rate_rest: float
    p_value: float
    p_adjusted: float
    evidence: str  # reproducible filter an engineer can re-run


class ExcursionRecord(BaseModel):
    """Mirrors the `excursion` table."""

    id: UUID = Field(default_factory=uuid4)
    fab_id: UUID
    chart_id: UUID | None = None
    detected_at: datetime
    status: str = "open"  # open -> hypotheses_ready -> confirmed | rejected
    root_cause: dict | None = None
    confirmed_by: str | None = None


def rank_commonality(
    df: pd.DataFrame, flag_col: str, factors: list[str], min_n: int = 5, top: int = 5
) -> list[Hypothesis]:
    """One-sided Fisher exact test per factor level: is this level over-represented in flagged
    wafers? Bonferroni-adjusted over all tests run. Levels with < min_n wafers are skipped."""
    flag = df[flag_col].astype(bool)
    if not flag.any() or flag.all():
        return []
    rows = []
    for f in factors:
        for lvl, sub in df.groupby(f, dropna=True):
            n = len(sub)
            if n < min_n:
                continue
            a = int(flag[sub.index].sum())
            b = n - a
            c = int(flag.sum()) - a
            d = int((~flag).sum()) - b
            _, p = fisher_exact([[a, b], [c, d]], alternative="greater")
            rest = c + d
            rows.append((f, str(lvl), a, n, a / n, c / rest if rest else 0.0, float(p)))
    m = len(rows)
    out = [
        Hypothesis(
            factor=f,
            level=lvl,
            flagged_in_level=a,
            n_level=n,
            flag_rate_level=r1,
            flag_rate_rest=r0,
            p_value=p,
            p_adjusted=min(1.0, p * m),
            evidence=f"wafer_table WHERE {f} = '{lvl}' -> {a}/{n} flagged vs {r0:.1%} elsewhere",
        )
        for f, lvl, a, n, r1, r0, p in rows
    ]
    out.sort(key=lambda h: (h.p_value, -h.flag_rate_level))
    return out[:top]


def open_excursion(fab_id: UUID, detected_at: datetime, chart_id: UUID | None = None):
    return ExcursionRecord(fab_id=fab_id, detected_at=detected_at, chart_id=chart_id)


def attach_hypotheses(rec: ExcursionRecord, hyps: list[Hypothesis]) -> ExcursionRecord:
    return rec.model_copy(
        update={
            "status": "hypotheses_ready",
            "root_cause": {"hypotheses": [h.model_dump() for h in hyps], "confirmed": None},
        }
    )


def confirm(rec: ExcursionRecord, user: str, accepted_rank: int | None) -> ExcursionRecord:
    """Human decision. accepted_rank = index into hypotheses, or None to reject them all."""
    if not user.strip():
        raise PermissionError("confirmation needs a named human")
    if rec.status != "hypotheses_ready" or not rec.root_cause:
        raise ValueError(f"excursion is {rec.status}; nothing to confirm")
    hyps = rec.root_cause["hypotheses"]
    if accepted_rank is None:
        return rec.model_copy(update={"status": "rejected", "confirmed_by": user})
    if not 0 <= accepted_rank < len(hyps):
        raise IndexError("no such hypothesis")
    rc = {
        **rec.root_cause,
        "confirmed": hyps[accepted_rank],
        "confirmed_at": datetime.now(UTC).isoformat(),
    }
    return rec.model_copy(update={"status": "confirmed", "confirmed_by": user, "root_cause": rc})
