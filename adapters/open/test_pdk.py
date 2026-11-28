import pytest

from adapters.open.pdk import PDK_ROOT, PDKS, get_pdk


def test_table_is_consistent():
    assert set(PDKS) == {"sky130", "gf180", "ihp_sg13g2"}
    for key, p in PDKS.items():
        assert p.key == key
        assert p.liberty.startswith(PDK_ROOT + "/") and p.liberty.endswith(".lib")
        assert len(p.tiehi.split()) == 2 and len(p.tielo.split()) == 2 and len(p.buf.split()) == 3
        assert p.drc_metrics and p.lvs_metrics


def test_librelane_names_match_pinned_pdk_families():
    assert get_pdk("sky130").librelane_name == "sky130A"
    assert get_pdk("gf180").librelane_name == "gf180mcuD"  # A-C are unsupported by LibreLane
    assert get_pdk("ihp_sg13g2").librelane_name == "ihp-sg13g2"


def test_ihp_signs_off_drc_with_klayout_only():
    assert get_pdk("ihp_sg13g2").drc_metrics == ("klayout_drc_count",)
    assert "drc_count" in get_pdk("sky130").drc_metrics  # Magic


def test_unknown_pdk_rejected():
    with pytest.raises(ValueError):
        get_pdk("tsmc5")


def test_runner_default_image_and_lock_agree_and_pin_all_three_pdks():
    from pathlib import Path

    from adapters.open.runner import DEFAULT_IMAGE

    lock = dict(
        line.split("=", 1)
        for line in (Path(__file__).parents[2] / "images/tools.lock.env").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    assert lock["IMAGE_TAG"] == DEFAULT_IMAGE
    for k in ("SKY130_PDK_HASH", "GF180_PDK_HASH", "IHP_PDK_HASH"):
        assert len(lock[k]) == 40
