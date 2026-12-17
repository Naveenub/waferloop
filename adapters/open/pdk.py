"""Per-PDK constants for OpenBackend (blueprint section 2: SKY130, GF180MCU, IHP SG13G2).

Everything the Yosys script and the LibreLane invocation need that differs between PDKs lives here, so backend.py has no 
PDK literals. `PDK_ROOT` is where the tool image bakes the open_pdks installs.

Sources, checked 2026-11-28 against the versions LibreLane 3.0.17 pins (`pdk_hashes.yaml`):
- sky130, gf180: open_pdks `<pdk>/openlane/<std cell lib>/config.tcl` at the pinned hash (LIB_SYNTH path under 
  `libs.ref/<lib>/lib/`, SYNTH_TIEHI/TIELO/MIN_BUF ports).
- ihp_sg13g2: IHP-Open-PDK `ihp-sg13g2/libs.tech/librelane/` `config.tcl` and `sg13g2_stdcell/config.tcl` (liberty, tie 
  cells, buffer).
- Signoff: LibreLane's Classic flow runs Magic.DRC, KLayout.DRC and Netgen.LVS by default, and all three PDKs ship the 
  tech files for all three (IHP: magicrc/tech, KLayout DRC deck, netgen setup).
Verified 2026-11-29 against the ciel-releases packages for the pinned hashes (sky130_fd_sc_hd, gf180mcu_fd_sc_mcu7t5v0, 
sg13g2_stdcell): the three liberty paths below exist in those trees, and the tie/buffer cells and pins match (sky130 
conb_1 HI/LO, buf_2 A X; gf180 tieh Z, tiel ZN, buf_1 I Z; IHP tiehi L_HI, tielo L_LO, buf_1 A X). Not yet confirmed on a 
built image: that `ciel enable` with default libraries installs those three libraries (the build writes the paths to 
/opt/pdk-liberty.txt for a diff, and fails at the `ls` if one is missing).
"""

from __future__ import annotations

from dataclasses import dataclass

from adapters.open.pdk_excluded_cells import (
    GF180_EXCLUDED_CELLS,
    IHP_SG13G2_EXCLUDED_CELLS,
    SKY130_EXCLUDED_CELLS,
)

PDK_ROOT = "/opt/pdk"


@dataclass(frozen=True)
class Pdk:
    key: str  # name used in suites, configs and the DB (`project.pdk`)
    librelane_name: str  # value of `librelane --pdk`
    liberty: str  # typical-corner liberty for Yosys dfflibmap/abc/stat
    tiehi: str  # "<cell> <pin>" as taken by Yosys hilomap
    tielo: str
    buf: str  # "<cell> <in> <out>" as taken by Yosys insbuf
    # StageResult metric keys that must be present AND zero for the GDS to count as DRC-clean / LVS-clean. Absent means 
    # "not checked", which is never clean.
    drc_metrics: tuple[str, ...]
    lvs_metrics: tuple[str, ...] = ("lvs_error_count",)
    # Dont-use cells LibreLane drops from the liberty (SYNTH_/PNR_EXCLUDED_CELL_FILE).
    excluded_cells: tuple[str, ...] = ()
    # File under adapters/open/latch_maps/ mapping $_DLATCH_* to the PDK's latch cells (LibreLane's SYNTH_LATCH_MAP). None:
    # the PDK has no map we could verify, so latches stay unmapped and the # run fails loudly in synthesis (see 
    # `synthesize`) instead of reaching P&R. gf180's is ours (open_pdks ships none), written from the cell library; see 
    # the header of latch_maps/gf180.v.
    latch_map: str | None = None
    default_core_util: int = 40
    default_density_pct: int = 50


PDKS: dict[str, Pdk] = {
    "sky130": Pdk(
        key="sky130",
        librelane_name="sky130A",
        liberty=f"{PDK_ROOT}/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib",
        tiehi="sky130_fd_sc_hd__conb_1 HI",
        tielo="sky130_fd_sc_hd__conb_1 LO",
        buf="sky130_fd_sc_hd__buf_2 A X",
        drc_metrics=("drc_count", "klayout_drc_count"),
        excluded_cells=SKY130_EXCLUDED_CELLS,
        latch_map="sky130.v",
    ),
    "gf180": Pdk(
        key="gf180",
        librelane_name="gf180mcuD",
        liberty=(
            f"{PDK_ROOT}/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0/lib/"
            "gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib"
        ),
        tiehi="gf180mcu_fd_sc_mcu7t5v0__tieh Z",
        tielo="gf180mcu_fd_sc_mcu7t5v0__tiel ZN",
        buf="gf180mcu_fd_sc_mcu7t5v0__buf_1 I Z",
        drc_metrics=("drc_count", "klayout_drc_count"),
        excluded_cells=GF180_EXCLUDED_CELLS,
        latch_map="gf180.v",
        default_core_util=35,
        default_density_pct=45,
    ),
    "ihp_sg13g2": Pdk(
        key="ihp_sg13g2",
        librelane_name="ihp-sg13g2",
        liberty=f"{PDK_ROOT}/ihp-sg13g2/libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib",
        tiehi="sg13g2_tiehi L_HI",
        tielo="sg13g2_tielo L_LO",
        buf="sg13g2_buf_1 A X",
        # IHP ships a Magic tech file, so Magic.DRC runs by default (it is not KLayout-only).
        drc_metrics=("drc_count", "klayout_drc_count"),
        excluded_cells=IHP_SG13G2_EXCLUDED_CELLS,
        latch_map="ihp_sg13g2.v",
        default_core_util=35,
        default_density_pct=45,
    ),
}


def get_pdk(key: str) -> Pdk:
    try:
        return PDKS[key]
    except KeyError:
        raise ValueError(f"unknown pdk {key!r}; expected one of {sorted(PDKS)}") from None
