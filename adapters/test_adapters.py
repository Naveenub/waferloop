import pytest
from pydantic import ValidationError

from adapters.contract import StageResult
from adapters.manifest import config_hash, run_manifest
from adapters.open.parsers import parse_magic_drc, parse_netgen_lvs, parse_sta


def test_config_hash_is_order_independent():
    assert config_hash({"a": 1, "b": 2}) == config_hash({"b": 2, "a": 1})
    assert config_hash({"a": 1}) != config_hash({"a": 2})


def test_manifest_contains_hash():
    m = run_manifest({"rtl": "sha:1"}, {"yosys": "0.45"}, {"util": 0.5})
    assert m["config_hash"] == config_hash({"util": 0.5})


def test_sta_parse():
    assert parse_sta("wns -0.42\ntns -3.10") == {"wns_ns": -0.42, "tns_ns": -3.10}


def test_magic_drc_parse():
    text = "Metal1 spacing < 0.14um\n 10.0 20.0 11.0 21.0\n 30.0 40.0 31.0 41.0\n"
    v = parse_magic_drc(text)
    assert len(v) == 2 and v[0]["rule"].startswith("Metal1")


def test_lvs_parse():
    assert parse_netgen_lvs("Circuits match uniquely.")
    assert not parse_netgen_lvs("Netlists do not match.")


def test_stage_result_validates_status():
    with pytest.raises(ValidationError):
        StageResult(status="maybe", exit_code=0)


def test_yosys_log_and_stat_parse():
    from adapters.open.parsers import parse_yosys_log, parse_yosys_stat

    log = (
        "a.v:12: ERROR: syntax error, unexpected ';'\nERROR: Module `foo' not found!\nWarning: x\n"
    )
    v = parse_yosys_log(log)
    assert v[0]["file"] == "a.v" and v[0]["line"] == 12 and v[1]["line"] == 0
    stat = "   12 cells\n   Chip area for module '\\top': 345.6\n"
    assert parse_yosys_stat(stat, "top") == {"area_um2": 345.6, "cell_count": 12.0}


def test_librelane_metrics_skip_missing():
    from adapters.open.parsers import parse_librelane_metrics

    m = parse_librelane_metrics({"timing__setup__ws": -0.2, "power__total": 0.002, "x": 1})
    assert m == {"wns_ns": -0.2, "power_mw": 2.0}
