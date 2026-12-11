"""Per-tool SECS/GEM data dictionary: which CEID/RPTID/VID/TRID a tool really uses.

The demo wire layout (CEID 1001/1002, one report per event, clock first) is only the *default*.
A real tool's dictionary comes from its manual or vendor simulator and is loaded from TOML, one per
equipment, so the collector decodes by the tool's own layout instead of a hardcoded convention:

    [variables]            # VID -> canonical field name; "clock" is mandatory in every report
    1 = "clock"
    [[events]]
    ceid = 1001
    name = "ProcessStart"
    role = "process_start"  # process_start | process_end | omit for informational events
    rptid = 1001            # the report the host defines (S2F33) and links (S2F35) to this CEID
    vids = [1, 2, 3, 4, 5, 6]   # positional order of the report's values
    [time]                 # needed only if the tool's timestamps carry no offset
    utc_offset = "+05:30"  # the tool clock's offset
    [trace]                # TRID -> parameter name
    1 = "rf_power_W"

Anything not in the dictionary is rejected (dead-lettered) by the collector, never guessed.
"""

import tomllib
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from fab_ingest.gem import ROLE_PROCESS_END, ROLE_PROCESS_START

CLOCK = "clock"
REQUIRED_FIELDS = {
    ROLE_PROCESS_START: ("lot_id", "wafer_id", "step", "recipe_id", "chamber"),
    ROLE_PROCESS_END: ("wafer_id", "chamber"),
}


class DictionaryError(ValueError):
    pass


@dataclass(frozen=True)
class EventDef:
    ceid: int
    name: str
    rptid: int
    vids: tuple[int, ...]
    role: str | None = None


@dataclass(frozen=True)
class DataDictionary:
    variables: dict[int, str]
    events: dict[int, EventDef]
    trace: dict[int, str]
    tz: tzinfo | None = None

    def parse_time(self, text: str) -> datetime:
        """ISO-8601, or GEM's YYMMDDhhmmss / YYYYMMDDhhmmsscc; no offset needs `[time]`."""
        text = text.strip()
        fmt = {12: "%y%m%d%H%M%S", 16: "%Y%m%d%H%M%S%f"}.get(len(text)) if text.isdigit() else None
        ts = datetime.strptime(text, fmt) if fmt else datetime.fromisoformat(text)
        if ts.tzinfo is None:
            if self.tz is None:
                raise ValueError(f"time {text!r} has no offset: set [time] utc_offset")
            ts = ts.replace(tzinfo=self.tz)
        return ts    

    def fields(self, ceid: int) -> tuple[str, ...]:
        """Field names of the event's report, in wire order."""
        return tuple(self.variables[v] for v in self.events[ceid].vids)

    def trid(self, param: str) -> int:
        for k, v in self.trace.items():
            if v == param:
                return k
        raise KeyError(param)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DataDictionary":
        try:
            variables = {int(k): str(v) for k, v in raw["variables"].items()}
            trace = {int(k): str(v) for k, v in raw.get("trace", {}).items()}
            events = {}
            for e in raw["events"]:
                d = EventDef(
                    int(e["ceid"]),
                    str(e["name"]),
                    int(e["rptid"]),
                    tuple(int(v) for v in e["vids"]),
                    e.get("role"),
                )
                if d.ceid in events:
                    raise DictionaryError(f"duplicate CEID {d.ceid}")
                events[d.ceid] = d
            offset = raw.get("time", {}).get("utc_offset")
            tz = None if offset is None else datetime.strptime(offset, "%z").tzinfo
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            if isinstance(exc, DictionaryError):
                raise
            raise DictionaryError(f"malformed data dictionary: {exc!r}") from exc
        dd = cls(variables, events, trace, tz)
        dd._validate()
        return dd

    @classmethod
    def from_toml(cls, path: str | Path) -> "DataDictionary":
        with open(path, "rb") as f:
            return cls.from_dict(tomllib.load(f))

    @classmethod
    def default(cls) -> "DataDictionary":
        return cls.from_toml(DEFAULT_PATH)

    def _validate(self) -> None:
        if len(set(self.variables.values())) != len(self.variables):
            raise DictionaryError("two VIDs share one field name")
        if len(set(self.trace.values())) != len(self.trace):
            raise DictionaryError("two TRIDs share one parameter name")
        rptids = [e.rptid for e in self.events.values()]
        if len(set(rptids)) != len(rptids):
            raise DictionaryError("two events share one RPTID")
        roles = [e.role for e in self.events.values() if e.role]
        for r in (ROLE_PROCESS_START, ROLE_PROCESS_END):
            if roles.count(r) != 1:
                raise DictionaryError(f"need exactly one event with role {r!r}")
        for e in self.events.values():
            if e.role not in (None, ROLE_PROCESS_START, ROLE_PROCESS_END):
                raise DictionaryError(f"CEID {e.ceid}: unknown role {e.role!r}")
            missing = [v for v in e.vids if v not in self.variables]
            if missing:
                raise DictionaryError(f"CEID {e.ceid}: VIDs {missing} are not declared")
            names = self.fields(e.ceid)
            if CLOCK not in names:
                raise DictionaryError(f"CEID {e.ceid}: report has no {CLOCK!r} variable")
            if len(set(names)) != len(names):
                raise DictionaryError(f"CEID {e.ceid}: a field appears twice in its report")
            need = [f for f in REQUIRED_FIELDS.get(e.role or "", ()) if f not in names]
            if need:
                raise DictionaryError(f"CEID {e.ceid} ({e.role}): report lacks {need}")


DEFAULT_PATH = Path(__file__).resolve().parent.parent / "dictionaries" / "default.toml"
