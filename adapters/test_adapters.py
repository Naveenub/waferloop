import pytest
from pydantic import ValidationError

from adapters.contract import StageResult
from adapters.manifest import config_hash, gds_digest, run_manifest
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


def _rec(rtype: int, dtype: int, payload: bytes = b"") -> bytes:
    return (4 + len(payload)).to_bytes(2, "big") + bytes([rtype, dtype]) + payload


def _gds(stamp: int = 1, x: int = 100) -> bytes:
    ts = bytes([0, stamp]) * 12  # modification + access dates
    return b"".join(
        [
            _rec(0x00, 0x02, b"\x02\x58"),  # HEADER
            _rec(0x01, 0x02, ts),  # BGNLIB
            _rec(0x02, 0x06, b"lib\x00"),  # LIBNAME
            _rec(0x05, 0x02, ts),  # BGNSTR
            _rec(0x06, 0x06, b"top\x00"),  # STRNAME
            _rec(0x10, 0x03, x.to_bytes(4, "big")),  # XY: the geometry
            _rec(0x07, 0x00),  # ENDSTR
            _rec(0x04, 0x00),  # ENDLIB
        ]
    )


def test_gds_digest_ignores_dates_but_not_geometry(tmp_path):
    a, b, c = (tmp_path / n for n in "abc")
    a.write_bytes(_gds(stamp=1))
    b.write_bytes(_gds(stamp=9) + bytes(2048))  # re-dated and zero-padded, as a writer may
    c.write_bytes(_gds(stamp=1, x=101))
    assert a.read_bytes() != b.read_bytes()
    assert gds_digest(a) == gds_digest(b)
    assert gds_digest(a) != gds_digest(c)


def test_gds_digest_rejects_malformed_streams(tmp_path):
    good = _gds()
    for name, data in {
        "no_endlib": good[: -len(_rec(0x04, 0x00))],
        "truncated": good[:-2],
        "zero_length_record": good[:6] + bytes(4) + good[6:],
        "trailing_data": good + b"junk",
    }.items():
        f = tmp_path / name
        f.write_bytes(data)
        with pytest.raises(ValueError):
            gds_digest(f)
