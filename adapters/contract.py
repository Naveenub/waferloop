"""Tool adapter contract (blueprint section 8). Agents never see raw commands."""

from typing import Literal, Protocol

from pydantic import BaseModel, Field


class StageResult(BaseModel):
    status: Literal["ok", "fail", "error"]
    exit_code: int
    artifacts: dict[str, str] = Field(default_factory=dict)  # kind -> s3 uri
    metrics: dict[str, float] = Field(default_factory=dict)
    violations: list[dict] = Field(default_factory=list)
    log_uri: str = ""
    tool_version: str = ""


class FlowBackend(Protocol):
    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult: ...
    def place_route(self, netlist: str, cfg: dict) -> StageResult: ...
    def sta(self, db: str, cfg: dict) -> StageResult: ...
    def drc(self, gds: str, cfg: dict) -> StageResult: ...
    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult: ...
    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult: ...
    def formal(self, rtl: list[str], props: str, cfg: dict) -> StageResult: ...
