"""OpenBackend signoff stages: `sta` (OpenROAD/OpenSTA), `drc` (Magic), `lvs` (Magic + Netgen).

These re-check artifacts independently of the flow that produced them, so a fixer's claim ("DRC clean now") is confirmed 
by a second tool invocation rather than taken from the flow's own summary. Report formats are the ones LibreLane itself 
produces and parses, so one parser serves both.

Status semantics match the other stages: "ok" only on a clean tool verdict, "fail" when the tool ran and found problems, 
"error" for infrastructure or an unparseable run.

First real run must confirm the Magic/Netgen invocations against the pinned image (see docs/phase-2-checklist.md); until 
then the unit tests cover parsing and status mapping only.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapters.contract import StageResult
from adapters.open.common import (
    CORNER_LIBS,
    IDENT,
    INFRA_EXITS,
    MAX_RTL_BYTES,
    PDK,
    PDK_ROOT,
    SKY130_LIB_DIR,
    err,
    local_path,
    new_job,
    read_text,
)
from adapters.open.parsers import (
    parse_magic_drc_report,
    parse_netgen_lvs,
    parse_netgen_lvs_report,
    parse_sta,
)
from adapters.open.runner import Runner
from adapters.open.signoff_scripts import (
    LOAD_FAILURES,
    STA_DONE,
    drc_tcl,
    extract_tcl,
    lvs_sh,
    netgen_verilog_lvs_tcl,
    sta_tcl,
)

MAGICRC = f"{PDK_ROOT}/{PDK}/libs.tech/magic/{PDK}.magicrc"
NETGEN_SETUP = f"{PDK_ROOT}/{PDK}/libs.tech/netgen/{PDK}_setup.tcl"
CELL_SPICE = f"{PDK_ROOT}/{PDK}/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
_COUNT = re.compile(r"\[INFO\] COUNT:\s*(\d+)")


class StaCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corner: Literal["tt", "ss", "ff"] = "tt"
    sdc: str | None = None  # file path; if absent a single clock is built from the two fields below
    clock_port: str | None = "clk"
    clock_period_ns: float | None = Field(default=None, gt=0)
    spef: str | None = None  # if absent, parasitics are estimated from placement
    timeout_s: int = Field(default=900, ge=10, le=3600)


class SignoffCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top: str
    timeout_s: int = Field(default=1800, ge=10, le=7200)


def _stage(job: Path, name: str, src: str) -> str | StageResult:
    f = local_path(src)
    if not f.is_file():
        return err(f"file not found: {f.name}", "bad_input")
    if f.stat().st_size > 8 * MAX_RTL_BYTES:  # layouts are bigger than RTL
        return err("input exceeds size limit", "bad_input")
    (job / "in").mkdir(exist_ok=True)
    shutil.copyfile(f, job / "in" / name)
    return f"/work/in/{name}"


def _tool_error(base: dict, msg: str, tool: str) -> StageResult:
    return StageResult(
        status="error",
        violations=[{"kind": "tool_error", "severity": "error", "message": msg}],
        tool_version=tool,
        **base,
    )


class SignoffStages:
    runner: Runner
    work_root: Path

    # ---- STA -------------------------------------------------------------------------------
    def sta(self, db: str, cfg: dict) -> StageResult:
        try:
            c = StaCfg(**cfg)
        except ValidationError as e:
            return err(f"bad sta cfg: {e.errors()[0]['msg']}", "bad_input")
        if c.clock_port and not IDENT.match(c.clock_port):
            return err("invalid clock_port", "bad_input")
        if not c.sdc and not (c.clock_period_ns or c.clock_port is None):
            return err("give an sdc file or clock_period_ns", "bad_input")

        job = new_job(self.work_root, "sta")
        odb = _stage(job, "design.odb", db)
        if isinstance(odb, StageResult):
            return odb
        sdc_path = None
        if c.sdc:
            sdc_path = _stage(job, "design.sdc", c.sdc)
            if isinstance(sdc_path, StageResult):
                return sdc_path
        spef_path = None
        if c.spef:
            spef_path = _stage(job, "design.spef", c.spef)
            if isinstance(spef_path, StageResult):
                return spef_path
        (job / "sta.tcl").write_text(
            sta_tcl(
                odb=odb,
                liberty=f"{SKY130_LIB_DIR}/{CORNER_LIBS[c.corner]}",
                sdc=sdc_path,
                clock_port=c.clock_port,
                clock_period_ns=c.clock_period_ns,
                spef=spef_path,
            )
        )
        out = self.runner.run(
            ["openroad", "-no_splash", "-exit", "/work/sta.tcl"], job, c.timeout_s, "sta.log"
        )
        log = read_text(job / "sta.log")
        artifacts = {"log": (job / "sta.log").as_uri(), "script": (job / "sta.tcl").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}
        if out.timed_out:
            return _tool_error(base, "openroad timed out", "openroad")
        m = parse_sta(log)
        # Every figure the verdict uses must have been printed: a missing hold line used to read as 0.0 (met), and a
        # script that stopped early (no end marker) must not be judged on whatever it printed before.
        need = {"wns_ns", "setup_ws_ns", "hold_ws_ns"}
        if (
            out.exit_code != 0
            or not need <= m.keys()
            or not re.search(rf"^{STA_DONE}\s*$", log, re.M)
        ):
            missing = ",".join(sorted(need - m.keys())) or "end marker"
            return _tool_error(
                base,
                f"openroad exited {out.exit_code}; incomplete STA output (missing {missing})",
                "openroad",
            )
        violations = []
        if m["wns_ns"] < 0:
            violations.append(
                {
                    "kind": "timing",
                    "rule": "setup",
                    "severity": "error",
                    "message": f"wns_ns={m['wns_ns']}",
                }
            )
        if m["hold_ws_ns"] < 0:
            violations.append(
                {
                    "kind": "timing",
                    "rule": "hold",
                    "severity": "error",
                    "message": f"hold_ws_ns={m['hold_ws_ns']}",
                }
            )
        return StageResult(
            status="fail" if violations else "ok",
            metrics=m,
            violations=violations,
            tool_version="openroad",
            **base,
        )

    # ---- DRC -------------------------------------------------------------------------------
    def drc(self, gds: str, cfg: dict) -> StageResult:
        try:
            c = SignoffCfg(**cfg)
        except ValidationError as e:
            return err(f"bad drc cfg: {e.errors()[0]['msg']}", "bad_input")
        if not IDENT.match(c.top):
            return err("invalid top cell name", "bad_input")
        job = new_job(self.work_root, "drc")
        g = _stage(job, "design.gds", gds)
        if isinstance(g, StageResult):
            return g
        (job / "drc.tcl").write_text(drc_tcl(gds=g, top=c.top))
        out = self.runner.run(
            ["magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/drc.tcl"],
            job,
            c.timeout_s,
            "drc.log",
        )
        artifacts = {"log": (job / "drc.log").as_uri(), "script": (job / "drc.tcl").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}
        rpt = read_text(job / "drc.rpt")
        count = _COUNT.search(rpt)
        dlog = read_text(job / "drc.log")
        # A layout that did not load must never look clean, whatever the report says (analog.py does the same).
        if (
            out.timed_out
            or out.exit_code in INFRA_EXITS
            or not count
            or any(f in dlog for f in LOAD_FAILURES)
        ):
            return _tool_error(
                base, f"magic DRC produced no report (exit {out.exit_code})", "magic"
            )
        artifacts["report"] = (job / "drc.rpt").as_uri()
        n = int(count[1])
        violations = parse_magic_drc_report(rpt)
        return StageResult(
            status="ok" if n == 0 and not violations else "fail",
            metrics={"drc_count": float(n)},
            violations=violations,
            tool_version="magic",
            **base,
        )

    # ---- LVS -------------------------------------------------------------------------------
    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult:
        """`netlist` must be the powered Verilog netlist (LibreLane's `pnl`), not the plain one."""
        try:
            c = SignoffCfg(**cfg)
        except ValidationError as e:
            return err(f"bad lvs cfg: {e.errors()[0]['msg']}", "bad_input")
        if not IDENT.match(c.top):
            return err("invalid top cell name", "bad_input")
        job = new_job(self.work_root, "lvs")
        g = _stage(job, "design.gds", gds)
        if isinstance(g, StageResult):
            return g
        nl = _stage(job, "netlist.v", netlist)
        if isinstance(nl, StageResult):
            return nl
        (job / "extract.tcl").write_text(
            extract_tcl(gds=g, top=c.top, cell_spice=CELL_SPICE, out_spice=f"/work/{c.top}.spice")
        )
        (job / "lvs.tcl").write_text(
            netgen_verilog_lvs_tcl(
                spice=f"/work/{c.top}.spice",
                top=c.top,
                cell_spice=CELL_SPICE,
                netlist=nl,
                setup=NETGEN_SETUP,
                report="/work/lvs.rpt",
            )
        )
        (job / "lvs.sh").write_text(lvs_sh(magicrc=MAGICRC, top=c.top))
        out = self.runner.run(["bash", "/work/lvs.sh"], job, c.timeout_s, "lvs.log")
        artifacts = {"log": (job / "lvs.log").as_uri(), "script": (job / "lvs.tcl").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}
        rpt = read_text(job / "lvs.rpt")
        llog = read_text(job / "lvs.log")
        # No verdict line = netgen did not compare anything (empty or truncated report): not a pass, not a mismatch.
        has_verdict = any(
            v in rpt for v in ("Circuits match", "do not match", "Final result:", "mismatch")
        )
        if (
            out.timed_out
            or out.exit_code in INFRA_EXITS
            or not has_verdict
            or any(f in llog for f in LOAD_FAILURES)
        ):
            return _tool_error(base, f"LVS produced no verdict (exit {out.exit_code})", "netgen")
        artifacts["report"] = (job / "lvs.rpt").as_uri()
        clean = parse_netgen_lvs(rpt)
        if clean and out.exit_code != 0:  # a match from a run that then failed is not trusted
            return _tool_error(
                base, f"netgen exited {out.exit_code} after a match report", "netgen"
            )
        return StageResult(
            status="ok" if clean else "fail",
            metrics={"lvs_clean": 1.0 if clean else 0.0},
            violations=[]
            if clean
            else parse_netgen_lvs_report(rpt)
            or [
                {
                    "kind": "lvs",
                    "rule": "mismatch",
                    "severity": "error",
                    "message": "netlists differ",
                }
            ],
            tool_version="netgen",
            **base,
        )
