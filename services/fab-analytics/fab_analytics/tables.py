"""Join ingested topic records into one row per wafer for SPC / FDC / commonality analysis."""

import numpy as np
import pandas as pd


def build_wafer_table(topics: dict[str, list[dict]], metro_param: str = "CD_nm") -> pd.DataFrame:
    """Columns: wafer_id, lot_id, ts, <metro_param>, <step>_equipment, <step>_chamber,
    <step>_tool (equipment/chamber), plus mean of each sensor param during its step's visit."""
    track = pd.DataFrame(topics["mes.track"])
    for c in ("ts_in", "ts_out"):
        track[c] = pd.to_datetime(track[c])
    track["tool"] = track["equipment_id"].astype(str).str[-4:] + "/" + track["chamber"]
    wide = track.pivot(index="wafer_id", columns="step", values=["equipment_id", "chamber", "tool"])
    wide.columns = [f"{s}_{k.replace('equipment_id', 'equipment')}" for k, s in wide.columns]
    wafers = track.groupby("wafer_id").agg(lot_id=("lot_id", "first"), ts=("ts_out", "max"))
    out = wafers.join(wide)

    m = pd.DataFrame(topics["metrology.results"])
    m = m[m["param"] == metro_param].groupby("wafer_id")["value"].mean().rename(metro_param)
    out = out.join(m)

    tr = pd.DataFrame(topics["eqp.trace.raw"])
    if not tr.empty:
        tr["ts"] = pd.to_datetime(tr["ts"])
        j = tr.merge(track, on=["equipment_id", "chamber"], suffixes=("", "_trk"))
        j = j[(j["ts"] >= j["ts_in"]) & (j["ts"] <= j["ts_out"])]
        feat = j.groupby(["wafer_id", "param"])["value"].mean().unstack("param")
        out = out.join(feat)
    return out.reset_index().sort_values("ts").reset_index(drop=True).replace({np.nan: np.nan})
