"""Join ingested topic records into one row per wafer for SPC / FDC / commonality analysis."""

import numpy as np
import pandas as pd


def _wafer_metrology(m: pd.DataFrame, metro_param: str, metro_step: str | None) -> pd.Series:
    """One value per wafer: the mean over that wafer's sites at ONE metrology step.

    Rows are per site. A site re-read (re-measure, or a re-exported row) keeps only the latest reading, so it is not 
    counted twice. A param measured at several steps is ambiguous, so the caller must name the step instead of getting an 
    average across steps.
    """
    m = m[m["param"] == metro_param].copy()
    if metro_step is not None:
        m = m[m["step"] == metro_step]
    steps = sorted(m["step"].unique())
    if len(steps) > 1:
        raise ValueError(
            f"{metro_param!r} is measured at several steps {steps}; pass metro_step to pick one"
        )
    m["ts"] = pd.to_datetime(m["ts"], utc=True)
    m = m.sort_values("ts").drop_duplicates(["wafer_id", "step", "site"], keep="last")
    return m.groupby("wafer_id")["value"].mean().rename(metro_param)


def build_wafer_table(
    topics: dict[str, list[dict]], metro_param: str = "CD_nm", metro_step: str | None = None
) -> pd.DataFrame:
    """Columns: wafer_id, lot_id, ts, <metro_param>, <step>_equipment, <step>_chamber, <step>_tool (equipment/chamber), 
    plus mean of each sensor param during its step's visit.

    Timestamps are normalised to UTC (a local-time export that crosses a DST change carries mixed offsets). `metro_step` 
    selects the metrology step when the param is read at several."""
    track = pd.DataFrame(topics["mes.track"])
    for c in ("ts_in", "ts_out"):
        track[c] = pd.to_datetime(track[c], utc=True)
    track["tool"] = track["equipment_id"].astype(str).str[-4:] + "/" + track["chamber"]
    wide = track.pivot(index="wafer_id", columns="step", values=["equipment_id", "chamber", "tool"])
    wide.columns = [f"{s}_{k.replace('equipment_id', 'equipment')}" for k, s in wide.columns]
    wafers = track.groupby("wafer_id").agg(lot_id=("lot_id", "first"), ts=("ts_out", "max"))
    out = wafers.join(wide)

    m = pd.DataFrame(topics["metrology.results"])
    out = out.join(_wafer_metrology(m, metro_param, metro_step))

    tr = pd.DataFrame(topics["eqp.trace.raw"])
    if not tr.empty:
        tr["ts"] = pd.to_datetime(tr["ts"], utc=True)
        j = tr.merge(track, on=["equipment_id", "chamber"], suffixes=("", "_trk"))
        j = j[(j["ts"] >= j["ts_in"]) & (j["ts"] <= j["ts_out"])]
        feat = j.groupby(["wafer_id", "param"])["value"].mean().unstack("param")
        out = out.join(feat)
    return out.reset_index().sort_values("ts").reset_index(drop=True).replace({np.nan: np.nan})
