"""Read-only partner data intake (P6): CSV exports -> the same typed records as P3.

Nothing here opens a file for writing or talks to equipment. Bad rows are returned, never dropped,
and every input is hashed before and after the run so results tie to the exact files read.
Expected files in the data dir: track.csv (TRACK_COLS) and metrology.csv (METRO_COLS);
`PartnerConfig.columns` maps our names to the partner's headers. A wide metrology.csv (one column
per parameter) is read when `wide_params` is set. Earlier visits of a reworked wafer/step are kept
out of the analysis but returned in `PartnerIngest.superseded`.
"""

import csv
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, field_validator

from fab_ingest.events import Measurement, TrackEvent
from fab_ingest.pipeline import IngestResult, Sink, _emit

TRACK_COLS = ("equipment", "chamber", "lot_id", "wafer_id", "step", "recipe_id", "ts_in", "ts_out")
METRO_COLS = ("lot_id", "wafer_id", "step", "param", "site", "value", "unit", "ts")


class PartnerConfig(BaseModel):
    tenant_id: UUID
    tz: str | None = None  # applied to naive timestamps; None means naive timestamps are rejected
    columns: dict[str, str] = {}  # our column name -> partner header
    ts_format: str | None = None  # strptime format when partner timestamps are not ISO 8601
    wide_params: dict[str, str] = {}  # wide metrology: param name -> partner header; {} = long form
    units: dict[str, str] = {}  # wide metrology: param name -> unit (the file has no unit column)

    @field_validator("tz")
    @classmethod
    def _known_tz(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                ZoneInfo(v)  # unknown zone fails at config time, not once per row
            except (KeyError, ValueError) as e:
                raise ValueError(f"unknown timezone {v!r}") from e
        return v


def equipment_id(cfg: PartnerConfig, name: str) -> UUID:
    return uuid5(cfg.tenant_id, name)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(
    path: Path, cols: tuple[str, ...], cfg: PartnerConfig, extra: dict[str, str] | None = None
) -> Iterator[tuple[int, dict]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        head = {c: cfg.columns.get(c, c) for c in cols} | (extra or {})
        missing = [h for h in head.values() if h not in (rd.fieldnames or [])]
        if missing:
            raise ValueError(f"{path.name}: missing columns {missing}")
        for n, row in enumerate(rd, start=2):
            yield n, {c: (row[h] or "").strip() for c, h in head.items()}


def _ts(v: str, cfg: PartnerConfig) -> datetime:
    d = datetime.strptime(v, cfg.ts_format) if cfg.ts_format else datetime.fromisoformat(v)
    if d.tzinfo is not None or not cfg.tz:
        return d
    zone = ZoneInfo(cfg.tz)
    aware = d.replace(tzinfo=zone)
    if aware.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != d:
        raise ValueError(f"nonexistent local time {v} in {cfg.tz} (DST spring-forward)")
    if d.replace(tzinfo=zone, fold=0).utcoffset() != d.replace(tzinfo=zone, fold=1).utcoffset():
        raise ValueError(f"ambiguous local time {v} in {cfg.tz} (DST fall-back)")
    return aware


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
    wide = cfg.wide_params
    if wide:
        absent = [p for p in wide if p not in cfg.units]
        if absent:
            raise ValueError(f"wide metrology needs a unit for {absent} in PartnerConfig.units")
        with path.open(newline="", encoding="utf-8-sig") as f:
            has_site = cfg.columns.get("site", "site") in (next(csv.reader(f), []))
        # a per-wafer export has no site column: site 0 stands for the whole wafer
        cols = tuple(
            c
            for c in METRO_COLS
            if c not in ("param", "value", "unit") and (has_site or c != "site")
        )
        rows = _rows(path, cols, cfg, {f"\0{p}": h for p, h in wide.items()})
    else:
        rows = _rows(path, METRO_COLS, cfg)
    for n, r in rows:
        try:
            if wide:
                vals = {k[1:]: r.pop(k) for k in [k for k in r if k.startswith("\0")]}
                _need(r)
                for param, v in vals.items():
                    if not v:  # a blank cell is "not measured", not an error
                        continue
                    recs.append(_meas(cfg, r, param, v, cfg.units[param]))
            else:
                _need(r)
                recs.append(_meas(cfg, r, r["param"], r["value"], r["unit"]))        
        except ValueError as e:
            rej.append((f"{path.name}:{n}", str(e)[:200]))
    return recs, rej


def _meas(cfg: PartnerConfig, r: dict, param: str, value: str, unit: str) -> Measurement:
    return Measurement(
        tenant_id=cfg.tenant_id,
        lot_id=r["lot_id"],
        wafer_id=r["wafer_id"],
        step=r["step"],
        param=param,
        site=int(r.get("site", 0)),
        value=float(value),
        unit=unit,
        ts=_ts(r["ts"], cfg),
    )


def _latest_visits(
    track: list[TrackEvent], meas: list[Measurement]
) -> tuple[list[TrackEvent], list[Measurement], list[tuple[str, str]]]:
    """Rework gives several visits per wafer/step; keep the last, return the rest with a reason."""
    last: dict[tuple[str, str], TrackEvent] = {}
    for t in sorted(track, key=lambda t: t.ts_out):
        last[(t.wafer_id, t.step)] = t
    kept = [t for t in track if last[(t.wafer_id, t.step)] is t]
    out = [
        (f"track {t.wafer_id}/{t.step}@{t.ts_in.isoformat()}", "superseded by a later visit")
        for t in track
        if last[(t.wafer_id, t.step)] is not t
    ]
    reworked = {k for k in last if sum((t.wafer_id, t.step) == k for t in track) > 1}
    keep_m = []
    for m in meas:  # a reading taken before the final visit began belongs to an earlier visit
        k = (m.wafer_id, m.step)
        if k in reworked and m.ts < last[k].ts_in:
            out.append(
                (f"metrology {m.wafer_id}/{m.step}/{m.param}@{m.ts.isoformat()}", "earlier visit")
            )
        else:
            keep_m.append(m)
    return kept, keep_m, out


@dataclass
class PartnerIngest:
    result: IngestResult
    sha256: dict[str, str]
    superseded: list[tuple[str, str]] = field(default_factory=list)  # rework rows left out


def ingest_partner_dir(data_dir: Path, cfg: PartnerConfig, sink: Sink) -> PartnerIngest:
    files = {n: data_dir / n for n in ("track.csv", "metrology.csv")}
    before = {n: sha256(p) for n, p in files.items()}  # FileNotFoundError if a file is absent
    track, rej_t = load_track(files["track.csv"], cfg)
    meas, rej_m = load_metrology(files["metrology.csv"], cfg)
    track, meas, superseded = _latest_visits(track, meas)
    res = IngestResult()
    res.rejected = [*rej_t, *rej_m]
    for rec in (*track, *meas):
        _emit(rec, sink, res)
    if {n: sha256(p) for n, p in files.items()} != before:
        raise RuntimeError("partner input changed while it was being read")
    return PartnerIngest(res, before, superseded)
