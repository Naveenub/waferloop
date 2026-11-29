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


def test_every_pdk_requires_magic_and_klayout_drc_and_lvs():
    # LibreLane's Classic flow runs Magic.DRC, KLayout.DRC and Netgen.LVS for all three PDKs.
    for p in PDKS.values():
        assert p.drc_metrics == ("drc_count", "klayout_drc_count")
        assert p.lvs_metrics == ("lvs_error_count",)


def test_liberty_paths_match_upstream_layout():
    # open_pdks / IHP-Open-PDK configs: libs.ref/<lib>/lib/<lib>__<corner>.lib
    assert get_pdk("gf180").liberty.endswith(
        "/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0/lib/gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib"
    )
    assert get_pdk("sky130").liberty.endswith(
        "/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
    )
    assert get_pdk("ihp_sg13g2").liberty.endswith(
        "/ihp-sg13g2/libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib"
    )


def test_tie_and_buffer_cells_match_upstream_pdk_configs():
    g, i, s = get_pdk("gf180"), get_pdk("ihp_sg13g2"), get_pdk("sky130")
    assert (g.tiehi, g.tielo, g.buf) == (
        "gf180mcu_fd_sc_mcu7t5v0__tieh Z",
        "gf180mcu_fd_sc_mcu7t5v0__tiel ZN",
        "gf180mcu_fd_sc_mcu7t5v0__buf_1 I Z",
    )
    assert (i.tiehi, i.tielo, i.buf) == (
        "sg13g2_tiehi L_HI",
        "sg13g2_tielo L_LO",
        "sg13g2_buf_1 A X",
    )
    assert (s.tiehi, s.tielo, s.buf) == (
        "sky130_fd_sc_hd__conb_1 HI",
        "sky130_fd_sc_hd__conb_1 LO",
        "sky130_fd_sc_hd__buf_2 A X",
    )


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


def test_excluded_cells_are_pdk_local_and_never_the_tie_or_buffer_cells():
    for key, p in PDKS.items():
        assert p.excluded_cells and len(set(p.excluded_cells)) == len(p.excluded_cells)
        used = {p.tiehi.split()[0], p.tielo.split()[0], p.buf.split()[0]}
        assert not used & set(p.excluded_cells), key
    assert all(c.startswith("sky130_fd_sc_hd__") for c in get_pdk("sky130").excluded_cells)
    assert all(c.startswith("gf180mcu_fd_sc_mcu7t5v0__") for c in get_pdk("gf180").excluded_cells)
    assert all(c.startswith("sg13g2_") for c in get_pdk("ihp_sg13g2").excluded_cells)
    # spot checks against the 3.0.17 lists: scan flops (all), a DRC-excluded cell per PDK
    assert "sky130_fd_sc_hd__sdfxtp_1" in get_pdk("sky130").excluded_cells
    assert "sky130_fd_sc_hd__buf_16" in get_pdk("sky130").excluded_cells
    assert "gf180mcu_fd_sc_mcu7t5v0__oai33_2" in get_pdk("gf180").excluded_cells
    assert "sg13g2_dfrbp_2" in get_pdk("ihp_sg13g2").excluded_cells
