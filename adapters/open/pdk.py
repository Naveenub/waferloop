"""Per-PDK constants for OpenBackend (blueprint section 2: SKY130, GF180MCU, IHP SG13G2).

Everything the Yosys script and the LibreLane invocation need that differs between PDKs lives here,
so backend.py has no PDK literals. `PDK_ROOT` is where the tool image bakes the open_pdks installs.

Verified against upstream on 2026-11-27: LibreLane 3.0.17 pdk_hashes.yaml pins; IHP liberty file
name (IHP-Open-PDK `ihp-sg13g2/libs.ref/sg13g2_stdcell/lib`). NOT yet verified against a built
image: the GF180 liberty path, tie/buffer cell pins, and which signoff metrics each PDK reports.
The image build prints every PDK's liberty files (see images/tools-sky130.Dockerfile); fix any
path here from that listing, and `adapters/open/test_pdk.py` keeps the table consistent.
"""

from __future__ import annotations

from dataclasses import dataclass

PDK_ROOT = "/opt/pdk"


@dataclass(frozen=True)
class Pdk:
    key: str  # name used in suites, configs and the DB (`project.pdk`)
    librelane_name: str  # value of `librelane --pdk`
    liberty: str  # typical-corner liberty for Yosys dfflibmap/abc/stat
    tiehi: str  # "<cell> <pin>" as taken by Yosys hilomap
    tielo: str
    buf: str  # "<cell> <in> <out>" as taken by Yosys insbuf
    # StageResult metric keys that must be present AND zero for the GDS to count as DRC-clean /
    # LVS-clean. Absent means "not checked", which is never clean.
    drc_metrics: tuple[str, ...]
    lvs_metrics: tuple[str, ...] = ("lvs_error_count",)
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
    ),
    "gf180": Pdk(
        key="gf180",
        librelane_name="gf180mcuD",
        liberty=(
            f"{PDK_ROOT}/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0/liberty/"
            "gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib"
        ),
        tiehi="gf180mcu_fd_sc_mcu7t5v0__tieh Z",
        tielo="gf180mcu_fd_sc_mcu7t5v0__tiel ZN",
        buf="gf180mcu_fd_sc_mcu7t5v0__buf_2 I Z",
        drc_metrics=("drc_count", "klayout_drc_count"),
        default_core_util=35,
        default_density_pct=45,
    ),
    "ihp_sg13g2": Pdk(
        key="ihp_sg13g2",
        librelane_name="ihp-sg13g2",
        liberty=f"{PDK_ROOT}/ihp-sg13g2/libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib",
        tiehi="sg13g2_tiehi L_HI",
        tielo="sg13g2_tielo L_LO",
        buf="sg13g2_buf_2 A X",
        # Magic has no IHP tech file in LibreLane 3.0.17; KLayout is the DRC signoff.
        drc_metrics=("klayout_drc_count",),
        default_core_util=35,
        default_density_pct=45,
    ),
}


def get_pdk(key: str) -> Pdk:
    try:
        return PDKS[key]
    except KeyError:
        raise ValueError(f"unknown pdk {key!r}; expected one of {sorted(PDKS)}") from None
