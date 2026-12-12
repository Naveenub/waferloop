"""AnalogBackend: ngspice, Xschem netlisting, Magic DRC, Netgen LVS, OpenRAM, on the tool image.

Everything goes through the sandboxed Runner. Magic/Netgen/OpenRAM run via `ll` (the image's frozen
LibreLane env). Commands were exercised on the host against the real tools; none has run inside the
tool image yet (see docs/phase-4-checklist.md).
Magic/Netgen paths and Tcl follow the open_pdks sky130A layout under /opt/pdk.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapters.contract import StageResult
from adapters.open.backend import _INFRA_EXITS, OpenBackend, _err, _local_path, _read
from adapters.open.parsers import parse_netgen_lvs, parse_wl_drc, parse_wl_meas, wl_meas_tamper

PDK = "/opt/pdk/sky130A"
MAGICRC = f"{PDK}/libs.tech/magic/sky130A.magicrc"
NETGEN_SETUP = f"{PDK}/libs.tech/netgen/sky130A_setup.tcl"
XSCHEMRC = f"{PDK}/libs.tech/xschem/xschemrc"
_SRAM_DRC_TOTAL = re.compile(r"Total DRC errors found:\s*(\d+)")
_CELL = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
MAX_BYTES = 64 * 1024 * 1024
MAX_VIOLATIONS = 200


class SpiceCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nonce: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    timeout_s: int = Field(default=300, ge=5, le=3600)


class XschemCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout_s: int = Field(default=120, ge=5, le=1800)


class DrcCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top: str
    timeout_s: int = Field(default=900, ge=10, le=7200)


# Magic extracts fixed-width resistors (res_*_0p69 ...) with l only: the width is in the model name,
# so a reference w= is a spurious netgen property error.
_FIXED_W_RES = re.compile(r"(^X.*sky130_fd_pr__res_\w+_\d+p\d+\b.*?)\s+w=\S+", re.M)


class LvsCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top: str
    ref_top: str | None = None  # subckt name in the reference netlist, defaults to `top`
    timeout_s: int = Field(default=900, ge=10, le=7200)


class OpenRamRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout_s: int = Field(default=3600, ge=60, le=14400)
    signoff: bool = (
        False  # also run OpenRAM's own DRC/LVS scripts (config needs check_lvsdrc = True)
    )


def _stage(job: Path, src: str, name: str) -> Path | None:
    f = _local_path(src)
    if not f.is_file() or f.stat().st_size > MAX_BYTES:
        return None
    shutil.copyfile(f, job / name)
    return job / name


class AnalogBackend(OpenBackend):
    def spice(self, netlist: str, cfg: dict) -> StageResult:
        """Run one ngspice deck. Returns the nonce-tagged measurements as metrics."""
        try:
            c = SpiceCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad spice cfg: {e.errors()[0]['msg']}", "bad_input")
        job = self._job("spice")
        if _stage(job, netlist, "deck.cir") is None:
            return _err("deck not found or too large", "bad_input")
        (job / ".spiceinit").write_text("set ngbehavior=hsa\nset ng_nomodcheck\noption noinit\n")
        out = self.runner.run(["ngspice", "-b", "/work/deck.cir"], job, c.timeout_s, "sim.log")
        sim_log = _read(job / "sim.log")
        meas = parse_wl_meas(sim_log, c.nonce)
        tamper = wl_meas_tamper(sim_log, c.nonce)
        art = {"log": (job / "sim.log").as_uri(), "deck": (job / "deck.cir").as_uri()}
        if out.timed_out or (out.exit_code in _INFRA_EXITS):
            kind = "timeout" if out.timed_out else "tool_error"
            return StageResult(
                status="error",
                exit_code=out.exit_code,
                artifacts=art,
                log_uri=art["log"],
                violations=[{"kind": kind, "severity": "error", "message": "ngspice did not run"}],
            )
        if tamper:
            return StageResult(
                status="fail",
                exit_code=out.exit_code,
                artifacts=art,
                violations=[{"kind": "tamper", "severity": "error", "message": ", ".join(tamper)}],
                log_uri=art["log"],
                tool_version="ngspice",
            )
        ok = out.exit_code == 0 and bool(meas)
        return StageResult(
            status="ok" if ok else "fail",
            exit_code=out.exit_code,
            artifacts=art,
            metrics=meas,
            violations=[]
            if ok
            else [{"kind": "sim_error", "severity": "error", "message": "no measurements"}],
            log_uri=art["log"],
            tool_version="ngspice",
        )

    def xschem_netlist(self, sch: str, cfg: dict) -> StageResult:
        try:
            c = XschemCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad xschem cfg: {e.errors()[0]['msg']}", "bad_input")
        job = self._job("xschem")
        if _stage(job, sch, "in.sch") is None:
            return _err("schematic not found or too large", "bad_input")
        argv = [
            "xschem", "-n", "-s", "-q", "--no_x",
            "--preinit", "set PDK_ROOT /opt/pdk", "--rcfile", XSCHEMRC,
            "-o", "/work", "--netlist_filename", "top.spice", "/work/in.sch",
        ]  # fmt: skip
        out = self.runner.run(argv, job, c.timeout_s, "xschem.log")
        art = {"log": (job / "xschem.log").as_uri()}
        if out.exit_code == 0 and (job / "top.spice").is_file():
            art["netlist"] = (job / "top.spice").as_uri()
            return StageResult(
                status="ok", exit_code=0, artifacts=art, log_uri=art["log"], tool_version="xschem"
            )
        return StageResult(
            status="error" if out.exit_code in _INFRA_EXITS or out.timed_out else "fail",
            exit_code=out.exit_code,
            artifacts=art,
            log_uri=art["log"],
            violations=[{"kind": "netlist_error", "severity": "error", "message": "xschem failed"}],
            tool_version="xschem",
        )

    def drc(self, gds: str, cfg: dict) -> StageResult:
        try:
            c = DrcCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad drc cfg: {e.errors()[0]['msg']}", "bad_input")
        if not _CELL.match(c.top):
            return _err("invalid top cell name", "bad_input")
        job = self._job("drc")
        if _stage(job, gds, "in.gds") is None:
            return _err("GDS not found or too large", "bad_input")
        (job / "drc.tcl").write_text(
            "\n".join(
                [
                    "gds read /work/in.gds",
                    f"if {{[lsearch -exact [cellname list allcells] {c.top}] < 0}} {{",
                    '  puts "WL_DRC_FATAL no top cell"',
                    "  quit -noprompt",
                    "}",
                    f"load {c.top}",
                    "select top cell",
                    "drc euclidean on",
                    "drc style drc(full)",
                    "drc check",
                    "drc catchup",
                    "set tot 0",
                    "foreach {why boxes} [drc listall why] {",
                    '  foreach b $boxes { puts "WL_DRC $why | $b"; incr tot }',
                    "}",
                    'puts "WL_DRC_COUNT $tot"',
                    "quit -noprompt",
                    "",
                ]
            )
        )
        argv = ["ll", "magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/drc.tcl"]
        out = self.runner.run(argv, job, c.timeout_s, "drc.log")
        dlog = _read(job / "drc.log")
        count, viol = parse_wl_drc(dlog)
        if "WL_DRC_FATAL" in dlog or "couldn't be read" in dlog or "Cannot open" in dlog:
            count = None  # a layout that did not load must never look clean
        art = {"log": (job / "drc.log").as_uri(), "script": (job / "drc.tcl").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": art, "log_uri": art["log"]}
        if out.timed_out or out.exit_code in _INFRA_EXITS or count is None:
            # Magic never reported a count: do not read that as "clean".
            return StageResult(
                status="error",
                violations=[{"kind": "tool_error", "severity": "error", "message": "no DRC count"}],
                **base,
            )
        return StageResult(
            status="ok" if count == 0 and not viol else "fail",
            metrics={"drc_count": float(count)},
            violations=viol[:MAX_VIOLATIONS],  # count above is the true total; macros can have 1e5+
            tool_version="magic",
            **base,
        )

    def lvs(self, gds: str, netlist: str, cfg: dict) -> StageResult:
        try:
            c = LvsCfg(**cfg)
        except ValidationError as e:
            return _err(f"bad lvs cfg: {e.errors()[0]['msg']}", "bad_input")
        ref_top = c.ref_top or c.top
        if not (_CELL.match(c.top) and _CELL.match(ref_top)):
            return _err("invalid cell name", "bad_input")
        job = self._job("lvs")
        if _stage(job, gds, "in.gds") is None or _stage(job, netlist, "ref.spice") is None:
            return _err("GDS or reference netlist not found or too large", "bad_input")
        ref = job / "ref.spice"
        ref.write_text(_FIXED_W_RES.sub(r"\1", ref.read_text()))
        (job / "extract.tcl").write_text(
            "\n".join(
                [
                    "gds read /work/in.gds",
                    f"load {c.top}",
                    "extract do local",
                    "extract all",
                    "ext2spice lvs",
                    f"ext2spice -o /work/{c.top}_extracted.spice",
                    "quit -noprompt",
                    "",
                ]
            )
        )
        argv = ["ll", "magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/extract.tcl"]
        ex = self.runner.run(argv, job, c.timeout_s, "extract.log")
        art = {"extract_log": (job / "extract.log").as_uri()}
        ext = job / f"{c.top}_extracted.spice"
        if ex.timed_out or ex.exit_code in _INFRA_EXITS or not ext.is_file():
            return StageResult(
                status="error",
                exit_code=ex.exit_code,
                artifacts=art,
                log_uri=art["extract_log"],
                violations=[
                    {"kind": "tool_error", "severity": "error", "message": "extract failed"}
                ],
            )
        art["extracted"] = ext.as_uri()
        ng = ["ll", "netgen", "-batch", "lvs", f"/work/{c.top}_extracted.spice {c.top}",
              f"/work/ref.spice {ref_top}", NETGEN_SETUP, "/work/lvs.rpt"]  # fmt: skip
        out = self.runner.run(ng, job, c.timeout_s, "netgen.log")
        report = _read(job / "lvs.rpt")
        art["report"] = (job / "lvs.rpt").as_uri()
        match = out.exit_code == 0 and parse_netgen_lvs(report)
        base = {"exit_code": out.exit_code, "artifacts": art, "log_uri": art["extract_log"]}
        if out.timed_out or out.exit_code in _INFRA_EXITS or not report:
            return StageResult(
                status="error",
                violations=[
                    {"kind": "tool_error", "severity": "error", "message": "netgen failed"}
                ],
                **base,
            )
        return StageResult(
            status="ok" if match else "fail",
            metrics={"lvs_match": 1.0 if match else 0.0},
            violations=[]
            if match
            else [{"kind": "lvs", "severity": "error", "message": "netlists do not match"}],
            tool_version="magic+netgen",
            **base,
        )

    def openram(self, config: str, cfg: dict) -> StageResult:
        try:
            c = OpenRamRun(**cfg)
        except ValidationError as e:
            return _err(f"bad openram cfg: {e.errors()[0]['msg']}", "bad_input")
        job = self._job("openram")
        if _stage(job, config, "config.py") is None:
            return _err("config not found or too large", "bad_input")
        (job / "out").mkdir()
        argv = [
            "ll", "env", "PDK_ROOT=/opt/pdk", "OPENRAM_HOME=/opt/openram/compiler",
            "OPENRAM_TECH=/opt/openram/technology", "PYTHONPATH=/opt/openram/compiler",
            "/usr/bin/python3", "/opt/openram/sram_compiler.py", "/work/config.py",
        ]  # fmt: skip
        if not c.signoff:
            argv.append("-n")  # -n forces check_lvsdrc off, overriding the config; no scripts then
        out = self.runner.run(argv, job, c.timeout_s, "openram.log")
        art = {"log": (job / "openram.log").as_uri()}
        for kind, pat in (
            ("gds", "*.gds"),
            ("lef", "*.lef"),
            ("netlist", "*.lvs.sp"),
            ("lib", "*.lib"),
        ):
            if found := sorted((job / "out").glob(pat)):
                art[kind] = found[0].as_uri()
        ok = out.exit_code == 0 and "gds" in art
        if ok and c.signoff:
            return self._sram_signoff(job, art, c.timeout_s, out.exit_code)
        return StageResult(
            status="ok" if ok else ("error" if out.exit_code in _INFRA_EXITS else "fail"),
            exit_code=out.exit_code,
            artifacts=art,
            log_uri=art["log"],
            violations=[]
            if ok
            else [{"kind": "tool_error", "severity": "error", "message": "no macro produced"}],
            tool_version="openram",
        )

    def _sram_signoff(self, job: Path, art: dict, timeout_s: int, exit_code: int) -> StageResult:
        """Run the DRC/LVS scripts OpenRAM wrote next to the macro (`check_lvsdrc = True`).

        These are OpenRAM's own flow (PDK magicrc and netgen setup, bitcells as blackbox cells), not
        the stock `drc(full)` deck of `drc()`. A missing script, log line or report is never clean.

        OpenRAM's DRC script reports `Total DRC errors found: 0` for a cell that never loaded (the
        `.mag` that `run_ext.sh` should have written is absent, so `load` makes an empty cell). So a
        count is only accepted with the evidence that the macro was read, extracted, expanded and
        checked: every step marker in the Magic log, in order, the `.mag` and extracted `.spice`
        present, and the total printed after the last `drc catchup`.
        """
        out_dir = job / "out"
        name = Path(art["gds"]).stem
        base = {
            "exit_code": exit_code,
            "artifacts": art,
            "log_uri": art["log"],
            "tool_version": "openram",
        }

        def fail(kind: str, msg: str, status: str = "error") -> StageResult:
            return StageResult(
                status=status,
                violations=[{"kind": kind, "severity": "error", "message": msg}],
                **base,
            )

        if not all((out_dir / f"run_{s}.sh").is_file() for s in ("ext", "drc", "lvs")):
            return fail(
                "tool_error", "OpenRAM wrote no DRC/LVS scripts (config needs check_lvsdrc = True)"
            )
        steps = (
            ("sram_drc.log", "sh ./run_ext.sh && sh ./run_drc.sh"),
            ("sram_lvs.log", "sh ./run_lvs.sh"),
        )
        for log_name, cmd in steps:
            r = self.runner.run(
                ["ll", "sh", "-c", f"cd /work/out && {cmd}"], job, timeout_s, log_name
            )
            art[log_name.removesuffix(".log")] = (job / log_name).as_uri()
            if r.timed_out or r.exit_code != 0:
                return fail(
                    "tool_error", f"{log_name.split('.')[0]} did not complete (exit {r.exit_code})"
                )
        dlog = _read(job / "sram_drc.log")
        if problem := _sram_drc_evidence(dlog, name, out_dir):
            return fail("tool_error", f"OpenRAM DRC is not trustworthy: {problem}")
        totals = _SRAM_DRC_TOTAL.findall(dlog)
        report = _read(out_dir / f"{name}.lvs.report")
        if not totals or not report:
            return fail("tool_error", "no DRC total or LVS report from OpenRAM's scripts")
        art["lvs_report"] = (out_dir / f"{name}.lvs.report").as_uri()
        drc, match = int(totals[-1]), parse_netgen_lvs(report)
        viol = []
        if drc:
            viol.append(
                {"kind": "drc", "severity": "error", "message": f"{drc} DRC errors (OpenRAM Magic)"}
            )
        if not match:
            viol.append({"kind": "lvs", "severity": "error", "message": "netlists do not match"})
        return StageResult(
            status="ok" if not viol else "fail",
            metrics={"sram_drc_count": float(drc), "sram_lvs_match": 1.0 if match else 0.0},
            violations=viol,
            **base,
        )

    def sram_lvs_negative_control(self, macro: StageResult, timeout_s: int = 3600) -> StageResult:
        """Re-run OpenRAM's LVS script against a reference with one device removed.

        `ok` means the wrong reference was rejected by a completed comparison (so the LVS in
        `macro` is not vacuous); `fail` means it still matched; `error` means the control could not
        be built or run. Only the files the LVS script needs are copied, into a sibling dir.
        """
        if "gds" not in macro.artifacts:
            return _err("no macro to control", "bad_input")
        out_dir = _local_path(macro.artifacts["gds"]).parent
        name = _local_path(macro.artifacts["gds"]).stem
        script = out_dir / "run_lvs.sh"
        m = _SRAM_LVS_CMD.search(_read(script)) if script.is_file() else None
        if not m or m["top"] != name:
            return _err("cannot read the reference netlist from run_lvs.sh", "tool_error")
        ref = Path(m["ref"])
        if ref.is_absolute():
            try:
                ref = out_dir / ref.relative_to("/work/out")
            except ValueError:
                return _err("reference netlist is outside /work/out", "tool_error")
        else:
            ref = out_dir / ref
        mutated = drop_first_device(_read(ref)) if ref.is_file() else None
        if mutated is None:
            return _err("no device to remove from the reference netlist", "tool_error")
        neg = out_dir.parent / "out_neg"
        neg.mkdir(exist_ok=True)
        for f in (f"{name}.spice", m["setup"], "run_lvs.sh"):
            src = out_dir / f
            if not src.is_file():
                return _err(f"{f} missing from the macro output", "tool_error")
            shutil.copyfile(src, neg / f)
        sp_text = (neg / "run_lvs.sh").read_text().replace("/work/out/", "/work/out_neg/")
        (neg / "run_lvs.sh").write_text(sp_text)
        (neg / ref.name).write_text(mutated)
        r = self.runner.run(
            ["ll", "sh", "-c", "cd /work/out_neg && sh ./run_lvs.sh"],
            out_dir.parent,
            timeout_s,
            "sram_lvs_neg.log",
        )
        rep = _read(neg / f"{name}.lvs.report")
        art = {"report": (neg / f"{name}.lvs.report").as_uri()}
        if r.timed_out or r.exit_code != 0 or "Final result:" not in rep:
            # a crash or a missing comparison would also "fail" LVS, which proves nothing
            return StageResult(
                status="error",
                exit_code=r.exit_code,
                artifacts=art,
                violations=[
                    {
                        "kind": "tool_error",
                        "severity": "error",
                        "message": "control did not compare",
                    }
                ],
            )
        return StageResult(
            status="ok" if not parse_netgen_lvs(rep) else "fail",
            exit_code=r.exit_code,
            artifacts=art,
            metrics={"sram_lvs_negative_match": 1.0 if parse_netgen_lvs(rep) else 0.0},
        )


# Magic steps OpenRAM's run_ext.sh / run_drc.sh announce, in the order they must appear.
_SRAM_DRC_STEPS = (
    "Finished reading gds",
    "Finished loading cell",
    "Finished extract",
    "Finished ext2spice",
    "Finished expanding",
    "Finished drc check",
    "Finished drc catchup",
)
_SRAM_DRC_BAD = re.compile(
    r"Cannot open|couldn't be read|No such file or directory|Unable to", re.I
)
# run_lvs.sh: lvs {NAME.spice NAME} {REF NAME} SETUP NAME.lvs.report -full -json
_SRAM_LVS_CMD = re.compile(
    r"lvs\s+\{(?P<top>\S+)\.spice\s+(?P=top)\}\s+\{(?P<ref>\S+)\s+(?P=top)\}\s+(?P<setup>\S+)\s+"
)
_SRAM_BLACKBOX = re.compile(r"^cp\s+\S*/maglef_lib/(\S+)\.mag\s+\.\s*$", re.M)


def _sram_drc_evidence(log: str, name: str, out_dir: Path) -> str | None:
    """Why a `Total DRC errors found: N` line cannot be trusted, or None when it can."""
    if m := _SRAM_DRC_BAD.search(log):
        return f"Magic reported {m[0]!r}"
    pos = -1
    for step in _SRAM_DRC_STEPS:
        at = log.find(step, pos + 1)
        if at < 0:
            return f"{step!r} missing or out of order"
        pos = at
    if f"Finished loading cell {name}" not in log:
        return f"the macro {name!r} was never loaded"
    for f in (f"{name}.mag", f"{name}.spice"):
        p = out_dir / f
        if not p.is_file() or p.stat().st_size == 0:
            return f"{f} was not written by run_ext.sh"
    last = max((m.start() for m in _SRAM_DRC_TOTAL.finditer(log)), default=-1)
    if last < log.rfind("Finished drc catchup"):
        return "the total was printed before the last drc catchup"
    return None


def sram_blackbox_cells(out_dir: Path) -> list[str]:
    """Cells OpenRAM's DRC script copies in as blackbox (`maglef`) bitcells; not checked inside."""
    script = out_dir / "run_drc.sh"
    return sorted(set(_SRAM_BLACKBOX.findall(_read(script)))) if script.is_file() else []


def drop_first_device(sp: str) -> str | None:
    """Same netlist minus the first device of the last subckt; None if it has none."""
    lines = sp.splitlines()
    start = max((i for i, ln in enumerate(lines) if ln.lower().startswith(".subckt")), default=-1)
    for i in range(start + 1, len(lines)):
        ln = lines[i]
        if ln.lower().startswith(".ends"):
            return None
        if ln[:1] in "XxMm":
            j = i + 1
            while j < len(lines) and lines[j].startswith("+"):
                j += 1
            return "\n".join(lines[:i] + lines[j:]) + "\n"
    return None
