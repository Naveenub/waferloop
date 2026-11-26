"""OpenBackend: Yosys, LibreLane/OpenROAD, OpenSTA, Magic, KLayout, Netgen, Verilator, SymbiYosys.

P0 stub. Each method raises until its tool image is wired up (first-30-days item 4).
"""

from adapters.contract import StageResult


class OpenBackend:
    def _todo(self, stage: str) -> StageResult:
        raise NotImplementedError(f"OpenBackend.{stage} not wired to tool image yet")

    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult:
        return self._todo("synthesize")

    def place_route(self, netlist: str, cfg: dict) -> StageResult:
        return self._todo("place_route")

    def sta(self, db: str, cfg: dict) -> StageResult:
        return self._todo("sta")

    def drc(self, gds: str, cfg: dict) -> StageResult:
        return self._todo("drc")

    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult:
        return self._todo("lvs")

    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult:
        return self._todo("simulate")

    def formal(self, rtl: list[str], props: str, cfg: dict) -> StageResult:
        return self._todo("formal")
