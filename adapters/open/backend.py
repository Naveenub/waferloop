"""OpenBackend: Yosys, LibreLane/OpenROAD, Verilator (lint + simulation); PDK-aware.

Wired: `lint` (Verilator), `synthesize` (Yosys), `place_route` (LibreLane Classic flow from
floorplan to GDS, which includes the Magic/KLayout DRC and Netgen LVS signoff steps). The P2 stages
come from mixins: `simulate` and `formal` (`verify.VerifyStages`), `sta`, `drc` and `lvs`
(`signoff.SignoffStages`). `adapters.open.flow.run_flow` chains synthesize and place_route.

All commands run through a `Runner` (default: DockerRunner on the pinned image, sandboxed).
Artifact URIs are `file://` paths under `work_root` until the S3 store exists; the StageResult
contract (kind -> uri) does not change when they become `s3://`.

PDK-specific constants live in `adapters.open.pdk`. `cfg["pdk"]` selects one (default sky130).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from adapters.contract import StageResult
from adapters.open.parsers import (
    log_tail,
    parse_librelane_log,
    parse_librelane_metrics,
    parse_magic_drc_report,
    parse_sim_log,
    parse_verilator_log,
    parse_yosys_log,
    parse_yosys_stat,
    signoff_flags,
)
from adapters.open.pdk import get_pdk
from adapters.open.runner import DockerRunner, Runner, RunOutcome
from adapters.open.signoff import SignoffStages
from adapters.open.verify import VerifyStages

LATCH_MAP_DIR = Path(__file__).parent / "latch_maps"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
_DEFINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}(=[A-Za-z0-9_.]{0,64})?$")
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_INFRA_EXITS = {125, 126, 127}  # docker could not start / run the command
MAX_RTL_BYTES = 8 * 1024 * 1024
MAX_INCLUDE_BYTES = 64 * 1024 * 1024
_OVERRIDE_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_OVERRIDE_STR = re.compile(r"^[A-Za-z0-9_.,+\- ]{0,128}$")  # no paths, no `dir::` references
_MAX_OVERRIDES = 64
_CORE_KEYS = frozenset(
    {"DESIGN_NAME", "VERILOG_FILES", "CLOCK_PORT", "CLOCK_PERIOD", "FP_CORE_UTIL",
     "PL_TARGET_DENSITY_PCT"}
)  # fmt: skip
# Checker switches that make LibreLane stop at the first DRC/LVS error; only `report_only` clears them.
_REPORT_ONLY_FLAGS = (
    "ERROR_ON_TR_DRC", "ERROR_ON_MAGIC_DRC", "ERROR_ON_KLAYOUT_DRC", "ERROR_ON_LVS_ERROR",
)  # fmt: skip
_MAX_DRC_ITEMS = 200
# (metric, kind, rule, severity): LVS classes are errors; antenna and electrical rules only warn.
_ITEMIZED = (
    *(
        (f"lvs_{c}", "lvs", c, "error")
        for c in (
            "unmatched_device", "unmatched_net", "unmatched_pin",
            "net_difference", "device_difference", "property_fail",
        )
    ),
    ("antenna_nets", "antenna", "nets", "warning"),
    ("route_antenna_count", "antenna", "route", "warning"),
    ("max_slew_count", "electrical", "max_slew", "warning"),
    ("max_cap_count", "electrical", "max_cap", "warning"),
)  # fmt: skip


class _Common(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pdk: str = "sky130"
    include_dirs: list[str] = Field(default_factory=list)  # host dirs, copied into the sandbox
    defines: list[str] = Field(default_factory=list)  # NAME or NAME=VALUE

    @field_validator("defines")
    @classmethod
    def _defines_ok(cls, v: list[str]) -> list[str]:
        for d in v:
            if not _DEFINE.match(d):
                raise ValueError(f"invalid define {d!r}")
        return v

    @field_validator("pdk")
    @classmethod
    def _pdk_ok(cls, v: str) -> str:
        get_pdk(v)
        return v


class LintCfg(_Common):
    timeout_s: int = Field(default=300, ge=10, le=3600)


class SimCfg(_Common):
    tb_top: str = "tb"
    timeout_s: int = Field(default=600, ge=10, le=7200)


class SynthCfg(_Common):
    clock_period_ns: float | None = Field(default=None, gt=0)
    frontend: Literal["yosys", "slang"] = "yosys"  # slang: SystemVerilog (packages, interfaces)
    timeout_s: int = Field(default=900, ge=10, le=7200)


class PnrCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pdk: str = "sky130"
    design_name: str
    clock_port: str | None = "clk"  # None: purely combinational block, no clock
    clock_period_ns: float = Field(gt=0)
    core_util: int | None = Field(default=None, ge=5, le=90)  # None: the PDK default
    target_density_pct: int | None = Field(default=None, ge=5, le=95)
    timeout_s: int = Field(default=7200, ge=60, le=14400)
    # report_only: keep going past DRC/LVS errors so the counts and itemized violations are
    # measurable. Only the signoff fixer's search runs use it; its confirming run does not.
    report_only: bool = False
    overrides: dict[str, Any] = Field(default_factory=dict)  # extra LibreLane variables

    @field_validator("pdk")
    @classmethod
    def _pdk_ok(cls, v: str) -> str:
        get_pdk(v)
        return v

    @field_validator("overrides")
    @classmethod
    def _overrides_ok(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(v) > _MAX_OVERRIDES:
            raise ValueError("too many overrides")
        for k, val in v.items():
            if not _OVERRIDE_KEY.match(k):
                raise ValueError(f"invalid override key {k!r}")
            if k in _CORE_KEYS:
                raise ValueError(f"override of core key {k}")
            if k.startswith("ERROR_ON_"):
                raise ValueError(f"override of checker switch {k}")
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                continue
            if isinstance(val, float):
                if val != val or val in (float("inf"), float("-inf")):
                    raise ValueError(f"non-finite override value for {k}")
                continue
            if not (isinstance(val, str) and _OVERRIDE_STR.match(val) and ".." not in val):
                raise ValueError(f"invalid override value for {k}")
        return v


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


def _dir_bytes(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file() and not f.is_symlink())


def _tool_status(out: RunOutcome, violations: list[dict]) -> str:
    """Tool ran and rejected the design with a diagnosis -> fail (an agent can fix it);
    no diagnosis, or docker itself failed -> error (infrastructure, not the design)."""
    has_diag = any(v["severity"] == "error" for v in violations)
    return "fail" if has_diag and out.exit_code not in _INFRA_EXITS else "error"


class OpenBackend(VerifyStages, SignoffStages):
    def __init__(self, runner: Runner | None = None, work_root: Path | str | None = None) -> None:
        self.runner: Runner = runner or DockerRunner()
        self.work_root = Path(
            work_root or os.environ.get("WAFERLOOP_WORK_ROOT", "work/flow")
        ).resolve()
        self._slang_builtin: bool | None = None

    def _yosys_has_builtin_slang(self) -> bool:
        """Yosys >= 0.67 ships slang built in; older builds need `plugin -i slang` (same gate as
        LibreLane's ys_common.py). An unreadable version is treated as old, so a missing plugin
        fails loudly in the Yosys log rather than silently."""
        if self._slang_builtin is None:
            job = self._job("probe")
            out = self.runner.run(["yosys", "-V"], job, 60, "ver.log")
            m = re.search(r"Yosys (\d+)\.(\d+)", _read(job / "ver.log"))
            self._slang_builtin = (
                bool(m) and out.exit_code == 0 and (int(m[1]), int(m[2])) >= (0, 67)
            )
        return self._slang_builtin

    def _job(self, stage: str) -> Path:
        job = self.work_root / f"{stage}-{uuid.uuid4().hex[:12]}"
        job.mkdir(parents=True)
        return job

    def _stage(
        self, job: Path, files: list[str], include_dirs: list[str], defines: list[str]
    ) -> tuple[list[str], list[str]] | StageResult:
        """Copy RTL and include dirs into job/src. Returns (sandbox paths, -D/-I flags)."""
        if not files:
            return _err("no RTL files given", "bad_input")
        src = job / "src"
        src.mkdir()
        staged: list[str] = []
        total = 0
        for i, p in enumerate(files):
            f = _local_path(p)
            if not f.is_file():
                return _err(f"RTL file not found: {f.name}", "bad_input")
            total += f.stat().st_size
            if total > MAX_RTL_BYTES:
                return _err("RTL exceeds size limit", "bad_input")
            name = f"{i:03d}_{_UNSAFE.sub('_', f.name)}"
            shutil.copyfile(f, src / name)
            staged.append(f"/work/src/{name}")
        flags = [f"-D{d}" for d in defines]
        inc_total = 0
        for i, d in enumerate(include_dirs):
            host = _local_path(d)
            if not host.is_dir():
                return _err(f"include dir not found: {host.name}", "bad_input")
            inc_total += _dir_bytes(host)
            if inc_total > MAX_INCLUDE_BYTES:
                return _err("include dirs exceed size limit", "bad_input")
            shutil.copytree(host, src / "inc" / str(i), symlinks=True)
            flags.append(f"-I/work/src/inc/{i}")
        return staged, flags

    # ---- lint ------------------------------------------------------------------------------
    def lint(self, rtl: list[str], top: str, cfg: dict) -> StageResult:
        try:
            c = LintCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad lint cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _IDENT.match(top):
            return _err("invalid top module name", "bad_input")
        job = self._job("lint")
        staged = self._stage(job, rtl, c.include_dirs, c.defines)
        if isinstance(staged, StageResult):
            return staged
        files, flags = staged
        argv = ["verilator", "--lint-only", "-Wno-fatal", "--top-module", top, *flags, *files]
        out = self.runner.run(argv, job, c.timeout_s, "lint.log")
        log_uri = (job / "lint.log").as_uri()
        base: dict[str, Any] = {
            "exit_code": out.exit_code,
            "artifacts": {"log": log_uri},
            "log_uri": log_uri,
            "tool_version": "verilator",
        }
        if out.timed_out:
            viol = [{"kind": "timeout", "severity": "error", "message": "verilator timed out"}]
            return StageResult(status="error", violations=viol, **base)
        violations = parse_verilator_log(_read(job / "lint.log"))
        if out.exit_code == 0 and not any(v["severity"] == "error" for v in violations):
            return StageResult(status="ok", violations=violations, **base)
        status = _tool_status(out, violations)
        if not any(v["severity"] == "error" for v in violations):
            msg = f"verilator exited {out.exit_code} without a diagnosable error"
            violations.append({"kind": "tool_error", "severity": "error", "message": msg})
        return StageResult(status=status, violations=violations, **base)  # type: ignore[arg-type]

    # ---- simulation ------------------------------------------------------------------------
    def _simulate_basic(self, rtl: list[str], tb: str, cfg: dict) -> StageResult:
        """Self-checking SystemVerilog testbench under Verilator (--binary --timing).

        Testbench contract: print `FAIL: <why>` per mismatch and `TEST PASSED` once at the end,
        then `$finish`. A run without the pass token is a failure (hang, early exit, no checks).
        """
        try:
            c = SimCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad sim cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _IDENT.match(c.tb_top):
            return _err("invalid testbench top name", "bad_input")
        job = self._job("sim")
        staged = self._stage(job, [*rtl, tb], c.include_dirs, c.defines)
        if isinstance(staged, StageResult):
            return staged
        files, flags = staged
        build = [
            "verilator", "--binary", "--timing", "-Wno-fatal", "--assert",
            "--top-module", c.tb_top, "--Mdir", "/work/obj", "-o", "sim", *flags, *files,
        ]  # fmt: skip
        cmd = " ".join(shlex.quote(a) for a in build) + " && /work/obj/sim"
        out = self.runner.run(["bash", "-c", cmd], job, c.timeout_s, "sim.log")
        log = _read(job / "sim.log")
        log_uri = (job / "sim.log").as_uri()
        base: dict[str, Any] = {
            "exit_code": out.exit_code,
            "artifacts": {"log": log_uri},
            "log_uri": log_uri,
            "tool_version": "verilator",
        }
        if out.timed_out:
            viol = [{"kind": "timeout", "severity": "error", "message": "simulation timed out"}]
            return StageResult(status="error", violations=viol, **base)
        passed, sim_viol = parse_sim_log(log)
        violations = [*parse_verilator_log(log), *sim_viol]
        if passed and out.exit_code == 0 and not any(v["severity"] == "error" for v in violations):
            return StageResult(status="ok", violations=violations, **base)
        if out.exit_code in _INFRA_EXITS:
            violations.append(
                {"kind": "tool_error", "severity": "error", "message": f"exit {out.exit_code}"}
            )
            return StageResult(status="error", violations=violations, **base)
        if not any(v["severity"] == "error" for v in violations):
            msg = "no `TEST PASSED` from testbench (hang, early finish, or no checks)"
            violations.append({"kind": "sim_fail", "severity": "error", "message": msg})
        return StageResult(status="fail", violations=violations, **base)

    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult:
        """A cfg naming the DUT (`top`) is the P2 coverage run (`WL_TEST_PASS`, lcov holes); any
        other cfg is the P1 pass/fail run (`TEST PASSED`)."""
        if "top" in cfg:
            return VerifyStages.simulate(self, rtl, tb, cfg)
        return self._simulate_basic(rtl, tb, cfg)

    # ---- synthesis -------------------------------------------------------------------------
    def synthesize(self, rtl: list[str], top: str, cfg: dict) -> StageResult:
        try:
            c = SynthCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad synth cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _IDENT.match(top):
            return _err("invalid top module name", "bad_input")
        pdk = get_pdk(c.pdk)

        job = self._job("synth")
        staged = self._stage(job, rtl, c.include_dirs, c.defines)
        if isinstance(staged, StageResult):
            return staged
        files, flags = staged

        # Everything interpolated into the script is validated above (top, defines) or generated.
        if c.frontend == "slang":
            script = [] if self._yosys_has_builtin_slang() else ["plugin -i slang"]
            script.append(f"read_slang --top {top} {' '.join(flags)} {' '.join(files)}")
        else:
            # -DNAME / -I<dir> attached, as LibreLane's own ys_common.py passes them.
            script = [f"read_verilog -sv {' '.join(flags)} {' '.join(files)}"]
        # Same dont-use set LibreLane applies, so synthesis cannot pick cells that P&R/DRC reject.
        dont_use = "".join(f" -dont_use {cell}" for cell in pdk.excluded_cells)
        script += [
            f"hierarchy -check -top {top}",
            f"synth -top {top} -flatten",
            "opt -purge",
        ]
        if pdk.latch_map:
            # Same as LibreLane's SYNTH_LATCH_MAP step, before dfflibmap: without it a latch
            # (e.g. ibex's prim_clock_gating) stays a `$_DLATCH_*_` that OpenROAD cannot read.
            shutil.copyfile(LATCH_MAP_DIR / pdk.latch_map, job / "latch_map.v")
            script += ["techmap -map /work/latch_map.v", "simplemap"]
        script += [
            f"dfflibmap -liberty {pdk.liberty}{dont_use}",
            "abc -liberty {}{}{}".format(
                pdk.liberty,
                f" -D {int(c.clock_period_ns * 1000)}" if c.clock_period_ns else "",
                dont_use,
            ),
            "opt_clean -purge",
            # Same post-abc sequence as LibreLane's own synthesis: tie cells instead of constant
            # assigns, split vector nets, buffer direct wire-to-wire assigns. OpenROAD's Verilog
            # reader cannot take the `assign x = 1'h0;` form.
            # LibreLane default (SYNTH_TIE_UNDEFINED=low): undriven bits tie low rather than float,
            # since a floating input pin is a critical disconnected pin and aborts the flow.
            "setundef -zero",
            f"hilomap -hicell {pdk.tiehi} -locell {pdk.tielo}",
            "splitnets",
            "opt_clean -purge",
            f"insbuf -buf {pdk.buf}",
            f"tee -o /work/stat.rpt stat -liberty {pdk.liberty}",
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
        status = _tool_status(out, violations)  # before the placeholder below is appended
        if not any(v["severity"] == "error" for v in violations):
            violations.append(
                {
                    "kind": "tool_error",
                    "severity": "error",
                    "message": f"yosys exited {out.exit_code} without a diagnosable error",
                }
            )
        return StageResult(
            status=status,  # type: ignore[arg-type]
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
        pdk = get_pdk(c.pdk)

        job = self._job("pnr")
        (job / "src").mkdir()
        name = f"{c.design_name}.nl.v"
        shutil.copyfile(nl, job / "src" / name)
        # LibreLane accepts JSON configs (YAML superset). Start from the synthesized netlist:
        # an initial state carries `nl`, and the flow resumes at Yosys.JsonHeader with only
        # Yosys.Synthesis skipped. JsonHeader cannot be skipped: it alone produces the `json_h`
        # that Odb.SetPowerConnections requires, so resuming at floorplan fails there.
        config: dict[str, Any] = {
            **c.overrides,  # validated: cannot name a core key or an ERROR_ON_* switch
            "DESIGN_NAME": c.design_name,
            "VERILOG_FILES": [f"dir::src/{name}"],
            "CLOCK_PORT": c.clock_port,
            "CLOCK_PERIOD": c.clock_period_ns,
            "FP_CORE_UTIL": c.core_util or pdk.default_core_util,
            "PL_TARGET_DENSITY_PCT": c.target_density_pct or pdk.default_density_pct,
        }
        if c.report_only:
            config |= dict.fromkeys(_REPORT_ONLY_FLAGS, False)
        (job / "config.json").write_text(json.dumps(config, indent=2))
        (job / "state_in.json").write_text(json.dumps({"nl": f"/work/src/{name}", "metrics": {}}))

        argv = [
            "librelane", "--pdk", pdk.librelane_name, "--manual-pdk", "--pdk-root", "/opt/pdk",
            "--run-tag", "pnr", "--from", "Yosys.JsonHeader", "--skip", "Yosys.Synthesis",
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
        for key, kind, rule, sev in _ITEMIZED:
            if metrics.get(key, 0) > 0:
                violations.append(
                    {"kind": kind, "rule": rule, "severity": sev,
                     "message": f"{key}={int(metrics[key])}"}
                )  # fmt: skip
        reports = sorted((job / "runs" / "pnr").glob("*magic-drc/reports/drc.magic.rpt"))
        if reports:
            violations += parse_magic_drc_report(_read(reports[-1]))[:_MAX_DRC_ITEMS]
        if metrics.get("wns_ns", 0.0) < 0:
            violations.append(
                {"kind": "timing", "severity": "error", "message": f"wns_ns={metrics['wns_ns']}"}
            )
        if "gds" in artifacts:
            # A GDS is only DRC/LVS-clean if the PDK's required checks actually reported zero.
            # Absent metrics (a skipped signoff step) must not read as clean.
            drc_ok, lvs_ok = signoff_flags(metrics, pdk.drc_metrics, pdk.lvs_metrics)
            metrics["drc_clean"], metrics["lvs_clean"] = float(drc_ok), float(lvs_ok)
            missing = [k for k in (*pdk.drc_metrics, *pdk.lvs_metrics) if k not in metrics]
            if missing:
                violations.append(
                    {
                        "kind": "signoff_missing",
                        "severity": "error",
                        "message": "signoff metrics not reported: " + ", ".join(missing),
                    }
                )

        errors = [v for v in violations if v["severity"] == "error"]
        if out.exit_code in _INFRA_EXITS or ("gds" not in artifacts and not errors):
            violations.append(
                {
                    "kind": "tool_error",
                    "severity": "error",
                    "message": f"librelane exited {out.exit_code} with no GDS and no diagnosis; "
                    f"log ends:\n{log_tail(log)}",
                }
            )
            status = "error"
        elif out.exit_code == 0 and "gds" in artifacts and not errors:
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
