"""OpenRAM config for a SKY130 SRAM macro: validates inputs, emits the config text.

This module only writes the config. `analog_flow.sram.compile_sram` renders it and runs OpenRAM
(a pinned git checkout under /opt/openram, via `AnalogBackend.openram`; `pip install openram` is
broken and is not used). On the host a 16x16 macro builds to GDS/LEF/SPICE.
Smaller word counts fail OpenRAM's even-column check.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class OpenRamCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    word_size: int = Field(ge=1, le=128)
    num_words: int = Field(ge=16, le=16384)
    num_rw_ports: int = Field(default=1, ge=1, le=1)
    write_size: int = Field(default=8, ge=1, le=128)
    tech_name: str = "sky130"
    nominal_corner_only: bool = True
    corners: list[str] = Field(default_factory=lambda: ["TT"])
    # True: OpenRAM writes run_ext.sh, run_drc.sh, run_lvs.sh for the macro; it does not run them.
    check_lvsdrc: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _NAME.match(v):
            raise ValueError("bad macro name")
        return v

    @field_validator("num_words")
    @classmethod
    def _pow2(cls, v: int) -> int:
        if v & (v - 1):
            raise ValueError("num_words must be a power of two")
        return v

    @field_validator("tech_name")
    @classmethod
    def _tech(cls, v: str) -> str:
        if v != "sky130":
            raise ValueError("only sky130 is wired")
        return v


def render_config(c: OpenRamCfg, output_dir: str = "/work/out") -> str:
    """Keys follow OpenRAM 1.2.50's sky130 tiny config; use_nix=False (tools are on PATH)."""
    return "\n".join(
        [
            f"word_size = {c.word_size}",
            f"num_words = {c.num_words}",
            f"write_size = {c.write_size}",
            "words_per_row = 1",
            f"num_rw_ports = {c.num_rw_ports}",
            "num_r_ports = 0",
            "num_w_ports = 0",
            "num_spare_cols = 1",
            "num_spare_rows = 1",
            f'tech_name = "{c.tech_name}"',
            f"nominal_corner_only = {c.nominal_corner_only}",
            'route_supplies = "ring"',
            f"check_lvsdrc = {c.check_lvsdrc}",
            "uniquify = True",
            "use_nix = False",
            f'output_name = "{c.name}"',
            f'output_path = "{output_dir}"',
            "",
        ]
    )
