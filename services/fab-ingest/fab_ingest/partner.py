"""Read-only partner data intake (P6): CSV exports -> the same typed records as P3.

Nothing here opens a file for writing or talks to equipment. Bad rows are returned, never dropped,
and every input is hashed before and after the run so results tie to the exact files read.
Expected files in the data dir: track.csv (TRACK_COLS) and metrology.csv (METRO_COLS);
`PartnerConfig.columns` maps our names to the partner's headers.
"""

import csv
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from fab_ingest.events import Measurement, TrackEvent
from fab_ingest.pipeline import IngestResult, Sink, _emit

TRACK_COLS = ("equipment", "chamber", "lot_id", "wafer_id", "step", "recipe_id", "ts_in", "ts_out")
METRO_COLS = ("lot_id", "wafer_id", "step", "param", "site", "value", "unit", "ts")


class PartnerConfig(BaseModel):
    tenant_id: UUID
    tz: str | None = None  # applied to naive timestamps; None means naive timestamps are rejected
    columns: dict[str, str] = {}  # our column name -> partner header


def equipment_id(cfg: PartnerConfig, name: str) -> UUID:
    return uuid5(cfg.tenant_id, name)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(path: Path, cols: tuple[str, ...], cfg: PartnerConfig) -> Iterator[tuple[int, dict]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        head = {c: cfg.columns.get(c, c) for c in cols}
        missing = [h for h in head.values() if h not in (rd.fieldnames or [])]
        if missing:
            raise ValueError(f"{path.name}: missing columns {missing}")
        for n, row in enumerate(rd, start=2):
            yield n, {c: (row[h] or "").strip() for c, h in head.items()}


def _ts(v: str, cfg: PartnerConfig) -> datetime:
    d = datetime.fromisoformat(v)
    return d.replace(tzinfo=ZoneInfo(cfg.tz)) if d.tzinfo is None and cfg.tz else d


def _need(r: dict) -> None:
    empty = [c for c, v in r.items() if not v]
    if empty:
        raise ValueError(f"empty {empty}")


def load_track(path: Path, cfg: PartnerConfig) -> tuple[list[TrackEvent], list[tuple[str, str]]]:
    recs: list[TrackEvent] = []
    rej: list[tuple[str, str]] = []
    names: set[str] = set()
    for n, r in _rows(path, TRACK_COLS, cfg):
        try:
            _need(r)
            recs.append(
                TrackEvent(
                    tenant_id=cfg.tenant_id,
                    equipment_id=equipment_id(cfg, r["equipment"]),
                    chamber=r["chamber"],
                    lot_id=r["lot_id"],
                    wafer_id=r["wafer_id"],
                    step=r["step"],
                    recipe_id=r["recipe_id"],
                    ts_in=_ts(r["ts_in"], cfg),
                    ts_out=_ts(r["ts_out"], cfg),
                )
            )
            names.add(r["equipment"])
        except ValueError as e:
            rej.append((f"{path.name}:{n}", str(e)[:200]))
    labels: dict[str, list[str]] = {}
    for nm in sorted(names):  # build_wafer_table labels a tool by the last 4 chars of its id
        labels.setdefault(str(equipment_id(cfg, nm))[-4:], []).append(nm)
    clash = [v for v in labels.values() if len(v) > 1]
    if clash:
        raise ValueError(f"equipment share a 4-char tool label, analysis would merge them: {clash}")
    return recs, rej


def load_metrology(
    path: Path, cfg: PartnerConfig
) -> tuple[list[Measurement], list[tuple[str, str]]]:
    recs: list[Measurement] = []
    rej: list[tuple[str, str]] = []
    for n, r in _rows(path, METRO_COLS, cfg):
        try:
            _need(r)
            recs.append(
                Measurement(
                    tenant_id=cfg.tenant_id,
                    lot_id=r["lot_id"],
                    wafer_id=r["wafer_id"],
                    step=r["step"],
                    param=r["param"],
                    site=int(r["site"]),
                    value=float(r["value"]),
                    unit=r["unit"],
                    ts=_ts(r["ts"], cfg),
                )
            )
        except ValueError as e:
            rej.append((f"{path.name}:{n}", str(e)[:200]))
    return recs, rej


@dataclass
class PartnerIngest:
    result: IngestResult
    sha256: dict[str, str]


def ingest_partner_dir(data_dir: Path, cfg: PartnerConfig, sink: Sink) -> PartnerIngest:
    files = {n: data_dir / n for n in ("track.csv", "metrology.csv")}
    before = {n: sha256(p) for n, p in files.items()}  # FileNotFoundError if a file is absent
    track, rej_t = load_track(files["track.csv"], cfg)
    meas, rej_m = load_metrology(files["metrology.csv"], cfg)
    res = IngestResult()
    res.rejected = [*rej_t, *rej_m]
    for rec in (*track, *meas):
        _emit(rec, sink, res)
    if {n: sha256(p) for n, p in files.items()} != before:
        raise RuntimeError("partner input changed while it was being read")
    return PartnerIngest(res, before)
