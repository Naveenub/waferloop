"""OpenBackend: Yosys, LibreLane/OpenROAD, OpenSTA, Magic, KLayout, Netgen, Verilator, SymbiYosys.

Wired: `synthesize` (Yosys) and `place_route` (LibreLane Classic flow from floorplan to GDS);
`adapters.open.flow.run_flow` chains the two.
Still raising NotImplementedError: sta, drc, lvs, simulate, formal.

All commands run through a `Runner` (default: DockerRunner on the pinned image, sandboxed).
Artifact URIs are `file://` paths under `work_root` until the S3 store exists (P0 cluster item);
the StageResult contract (kind -> uri) does not change when they become `s3://`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapters.contract import StageResult
from adapters.open.parsers import (
    parse_librelane_log,
    parse_librelane_metrics,
    parse_yosys_log,
    parse_yosys_stat,
)
from adapters.open.runner import DockerRunner, Runner

SKY130_LIB = "/opt/pdk/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
TIEHI = "sky130_fd_sc_hd__conb_1 HI"
TIELO = "sky130_fd_sc_hd__conb_1 LO"
BUF = "sky130_fd_sc_hd__buf_2 A X"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_INFRA_EXITS = {125, 126, 127}  # docker could not start / run the command
MAX_RTL_BYTES = 8 * 1024 * 1024


class SynthCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clock_period_ns: float | None = Field(default=None, gt=0)
    timeout_s: int = Field(default=900, ge=10, le=7200)


class PnrCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    design_name: str
    clock_port: str | None = "clk"  # None: purely combinational block, no clock
    clock_period_ns: float = Field(gt=0)
    core_util: int = Field(default=40, ge=5, le=90)
    target_density_pct: int = Field(default=50, ge=5, le=95)
    timeout_s: int = Field(default=7200, ge=60, le=14400)


def _err(msg: str, kind: str = "backend_error") -> StageResult:
    return StageResult(
        status="error",
        exit_code=-1,
        violations=[{"kind": kind, "severity": "error", "message": msg}],
    )


def _local_path(p: str) -> Path:
    return Path(p[len("file://") :] if p.startswith("file://") else p)


def _read(path: Path) -> str:
    return path.read_text(errors="replace") if path.is_file() else ""


class OpenBackend:
    def __init__(self, runner: Runner | None = None, work_root: Path | str | None = None) -> None:
        self.runner: Runner = runner or DockerRunner()
        self.work_root = Path(
            work_root or os.environ.get("WAFERLOOP_WORK_ROOT", "work/flow")
        ).resolve()

    def _job(self, stage: str) -> Path:
        job = self.work_root / f"{stage}-{uuid.uuid4().hex[:12]}"
        job.mkdir(parents=True)
        return job

    # ---- synthesis -------------------------------------------------------------------------
    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult:
        try:
            c = SynthCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad synth cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _IDENT.match(top):
            return _err("invalid top module name", "bad_input")
        if not rtl:
            return _err("no RTL files given", "bad_input")

        job = self._job("synth")
        src = job / "src"
        src.mkdir()
        staged: list[str] = []
        total = 0
        for i, p in enumerate(rtl):
            f = _local_path(p)
            if not f.is_file():
                return _err(f"RTL file not found: {f.name}", "bad_input")
            total += f.stat().st_size
            if total > MAX_RTL_BYTES:
                return _err("RTL exceeds size limit", "bad_input")
            name = f"{i:03d}_{_UNSAFE.sub('_', f.name)}"
            shutil.copyfile(f, src / name)
            staged.append(f"/work/src/{name}")

        # Everything interpolated into the script is validated above (top) or generated (paths).
        script = [f"read_verilog -sv {' '.join(staged)}"]
        script += [
            f"hierarchy -check -top {top}",
            f"synth -top {top} -flatten",
            "opt -purge",
            f"dfflibmap -liberty {SKY130_LIB}",
            "abc -liberty {}{}".format(
                SKY130_LIB, f" -D {int(c.clock_period_ns * 1000)}" if c.clock_period_ns else ""
            ),
            "opt_clean -purge",
            # Same post-abc sequence as LibreLane's own synthesis: tie cells instead of constant
            # assigns, split vector nets, buffer direct wire-to-wire assigns. OpenROAD's Verilog
            # reader cannot take the `assign x = 1'h0;` form.
            f"hilomap -hicell {TIEHI} -locell {TIELO}",
            "splitnets",
            "opt_clean -purge",
            f"insbuf -buf {BUF}",
            f"tee -o /work/stat.rpt stat -liberty {SKY130_LIB}",
            f"write_verilog -noattr -noexpr -nohex -nodec /work/{top}.synth.v",
        ]
        (job / "synth.ys").write_text("\n".join(script) + "\n")

        out = self.runner.run(["yosys", "-s", "/work/synth.ys"], job, c.timeout_s, "synth.log")
        log = _read(job / "synth.log")
        netlist = job / f"{top}.synth.v"
        artifacts = {"log": (job / "synth.log").as_uri(), "script": (job / "synth.ys").as_uri()}

        if out.timed_out:
            return StageResult(
                status="error",
                exit_code=out.exit_code,
                artifacts=artifacts,
                log_uri=artifacts["log"],
                violations=[{"kind": "timeout", "severity": "error", "message": "yosys timed out"}],
            )
        violations = parse_yosys_log(log)
        if out.exit_code == 0 and netlist.is_file():
            artifacts["netlist"] = netlist.as_uri()
            artifacts["stat"] = (job / "stat.rpt").as_uri()
            return StageResult(
                status="ok",
                exit_code=0,
                artifacts=artifacts,
                metrics=parse_yosys_stat(_read(job / "stat.rpt"), top),
                violations=[v for v in violations if v["severity"] != "error"],
                log_uri=artifacts["log"],
                tool_version="yosys",
            )
        # Tool ran and rejected the design with a diagnosis -> "fail" (fixable by an agent);
        # no diagnosis, or docker itself failed -> "error" (infrastructure, not the design).
        has_diag = any(v["severity"] == "error" for v in violations)
        if not has_diag:
            violations.append(
                {
                    "kind": "tool_error",
                    "severity": "error",
                    "message": f"yosys exited {out.exit_code} without a diagnosable error",
                }
            )
        return StageResult(
            status="fail" if has_diag and out.exit_code not in _INFRA_EXITS else "error",
            exit_code=out.exit_code,
            artifacts=artifacts,
            violations=violations,
            log_uri=artifacts["log"],
            tool_version="yosys",
        )

    # ---- place and route -----------------------------------------------------------------
    def place_route(self, netlist: str, cfg: dict) -> StageResult:
        try:
            c = PnrCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad pnr cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _IDENT.match(c.design_name) or (c.clock_port and not _IDENT.match(c.clock_port)):
            return _err("invalid design_name or clock_port", "bad_input")
        nl = _local_path(netlist)
        if not nl.is_file():
            return _err(f"netlist not found: {nl.name}", "bad_input")
        if nl.stat().st_size > MAX_RTL_BYTES:
            return _err("netlist exceeds size limit", "bad_input")

        job = self._job("pnr")
        (job / "src").mkdir()
        name = f"{c.design_name}.nl.v"
        shutil.copyfile(nl, job / "src" / name)
        # LibreLane accepts JSON configs (YAML superset). Start from the synthesized netlist:
        # skip Yosys.Synthesis and resume at floorplan with an initial state that carries `nl`.
        config: dict[str, Any] = {
            "DESIGN_NAME": c.design_name,
            "VERILOG_FILES": [f"dir::src/{name}"],
            "CLOCK_PORT": c.clock_port,
            "CLOCK_PERIOD": c.clock_period_ns,
            "FP_CORE_UTIL": c.core_util,
            "PL_TARGET_DENSITY_PCT": c.target_density_pct,
        }
        (job / "config.json").write_text(json.dumps(config, indent=2))
        (job / "state_in.json").write_text(json.dumps({"nl": f"/work/src/{name}", "metrics": {}}))

        argv = [
            "librelane", "--pdk", "sky130A", "--manual-pdk", "--pdk-root", "/opt/pdk",
            "--run-tag", "pnr", "--from", "OpenROAD.Floorplan",
            "--with-initial-state", "state_in.json", "config.json",
        ]  # fmt: skip
        out = self.runner.run(argv, job, c.timeout_s, "flow.log")
        log = _read(job / "flow.log")
        final = job / "runs" / "pnr" / "final"
        artifacts = {"log": (job / "flow.log").as_uri(), "config": (job / "config.json").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}

        if out.timed_out:
            return StageResult(
                status="error",
                violations=[{"kind": "timeout", "severity": "error", "message": "flow timed out"}],
                **base,
            )
        metrics: dict[str, float] = {}
        if (final / "metrics.json").is_file():
            try:
                metrics = parse_librelane_metrics(json.loads((final / "metrics.json").read_text()))
            except (json.JSONDecodeError, OSError):
                metrics = {}
        for kind, sub, pat in (("gds", "gds", "*.gds"), ("odb", "odb", "*.odb")):
            if found := sorted((final / sub).glob(pat)):
                artifacts[kind] = found[0].as_uri()
        if (final / "metrics.json").is_file():
            artifacts["metrics"] = (final / "metrics.json").as_uri()

        violations = parse_librelane_log(log)
        for key, kind in (
            ("drc_count", "drc"),
            ("klayout_drc_count", "drc"),
            ("lvs_error_count", "lvs"),
        ):
            if metrics.get(key, 0) > 0:
                violations.append(
                    {"kind": kind, "severity": "error", "message": f"{key}={int(metrics[key])}"}
                )
        if metrics.get("wns_ns", 0.0) < 0:
            violations.append(
                {"kind": "timing", "severity": "error", "message": f"wns_ns={metrics['wns_ns']}"}
            )

        if out.exit_code in _INFRA_EXITS or ("gds" not in artifacts and not violations):
            violations.append(
                {
                    "kind": "tool_error",
                    "severity": "error",
                    "message": f"librelane exited {out.exit_code} with no GDS and no diagnosis",
                }
            )
            status = "error"
        elif out.exit_code == 0 and "gds" in artifacts and not violations:
            status = "ok"
        else:
            status = "fail"
        return StageResult(
            status=status,  # type: ignore[arg-type]
            metrics=metrics,
            violations=violations,
            tool_version="librelane",
            **base,
        )

    # ---- not yet wired -------------------------------------------------------------------
    def _todo(self, stage: str) -> StageResult:
        raise NotImplementedError(f"OpenBackend.{stage} not wired to tool image yet")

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
