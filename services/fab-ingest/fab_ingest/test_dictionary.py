import copy
import tomllib

import pytest

from fab_ingest.dictionary import DEFAULT_PATH, DataDictionary, DictionaryError

RAW = tomllib.loads(DEFAULT_PATH.read_text())


def _bad(mutate) -> None:
    raw = copy.deepcopy(RAW)
    mutate(raw)
    with pytest.raises(DictionaryError):
        DataDictionary.from_dict(raw)


def test_default_file_is_the_demo_layout():
    d = DataDictionary.default()
    assert d.fields(1001) == ("clock", "lot_id", "wafer_id", "step", "recipe_id", "chamber")
    assert d.fields(1002) == ("clock", "wafer_id", "chamber")
    assert d.events[1001].role == "process_start" and d.trid("pressure_mTorr") == 2


def test_invalid_dictionaries_are_rejected():
    _bad(lambda r: r["events"][0].update(vids=[2, 3, 4, 5, 6]))  # no clock
    _bad(lambda r: r["events"][0].update(vids=[1, 2, 3, 4, 5, 99]))  # undeclared VID
    _bad(lambda r: r["events"][1].update(vids=[1, 6]))  # process_end lacks wafer_id
    _bad(lambda r: r["events"][1].update(rptid=1001))  # shared RPTID
    _bad(lambda r: r["events"][1].update(role=None))  # no process_end event
    _bad(lambda r: r["events"][1].update(role="bogus"))
    _bad(lambda r: r["events"].append(dict(r["events"][0])))  # duplicate CEID
    _bad(lambda r: r["variables"].update({"7": "lot_id"}))  # two VIDs, one name
    _bad(lambda r: r["trace"].update({"3": "rf_power_W"}))  # two TRIDs, one param
    _bad(lambda r: r.pop("events"))
