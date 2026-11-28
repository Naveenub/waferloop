"""Analog block spec: where the netlist and testbench live, the corner grid, and the limits.

Limits are the block's own acceptance numbers. A metric with no measured value fails closed.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
_REL = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
_ABS_LIB = re.compile(r"^/opt/pdk/[A-Za-z0-9_./-]+$")


def _safe_rel(p: str) -> str:
    if not _REL.match(p) or ".." in Path(p).parts:
        raise ValueError(f"unsafe relative path: {p!r}")
    return p


class Limit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min: float | None = None
    max: float | None = None
    unit: str = ""

    @model_validator(mode="after")
    def _bounds(self) -> Limit:
        if self.min is None and self.max is None:
            raise ValueError("limit needs min or max")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("limit min > max")
        return self

    def margin(self, v: float) -> float:
        """Distance to the nearest bound; negative means out of spec."""
        m = [v - self.min] if self.min is not None else []
        m += [self.max - v] if self.max is not None else []
        return min(m)


class Corner(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    process: str
    temp_c: float
    vdd: float


class AnalogSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: str
    top: str  # subckt name in `netlist`
    netlist: str  # block netlist, relative to the spec dir
    testbench: str  # testbench template, relative to the spec dir
    surrogate: bool = False  # True: CI smoke on the surrogate models, never a PDK result
    lib: str  # model library: /opt/pdk/... (in the tool image) or a staged relative path
    includes: list[str] = Field(default_factory=list)  # staged files `.include`d before the lib
    spiceinit: Literal["none", "sky130"] = "none"
    processes: list[str]
    temps_c: list[float]
    vdds: list[float]
    limits: dict[str, Limit]
    timeout_s: int = Field(default=120, ge=5, le=3600)
    spec_dir: Path | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _check(self) -> AnalogSpec:
        for n in (self.block, self.top, *self.limits):
            if not _NAME.match(n.lower()):
                raise ValueError(f"bad name {n!r}")
        for p in (self.netlist, self.testbench, *self.includes):
            _safe_rel(p)
        if not (_ABS_LIB.match(self.lib) or _REL.match(self.lib)):
            raise ValueError("lib must be /opt/pdk/... or a safe relative path")
        if self.lib.startswith("/") is False:
            _safe_rel(self.lib)
        for p in self.processes:
            if not re.fullmatch(r"[a-z]{2,4}", p):
                raise ValueError(f"bad process {p!r}")
        if not (self.processes and self.temps_c and self.vdds and self.limits):
            raise ValueError("processes, temps_c, vdds and limits must be non-empty")
        if not self.surrogate and not self.lib.startswith("/opt/pdk/"):
            raise ValueError("a non-surrogate spec must use the PDK in the tool image")
        return self

    @classmethod
    def from_yaml(cls, path: str | Path) -> AnalogSpec:
        p = Path(path).resolve()
        spec = cls(**yaml.safe_load(p.read_text()))
        spec.spec_dir = p.parent
        return spec

    def corners(self) -> list[Corner]:
        out = []
        for proc, t, v in itertools.product(self.processes, self.temps_c, self.vdds):
            tag = f"{proc}_{'m' if t < 0 else 'p'}{abs(int(t))}c_{int(round(v * 100))}v"
            out.append(Corner(name=tag, process=proc, temp_c=t, vdd=v))
        return out

    def staged_files(self) -> list[str]:
        """Relative files copied into each corner's work dir."""
        files = [self.netlist, *self.includes]
        if not self.lib.startswith("/"):
            files.append(self.lib)
        return list(dict.fromkeys(files))
