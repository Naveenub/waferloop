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
