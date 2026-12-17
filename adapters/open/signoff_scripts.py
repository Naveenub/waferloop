"""Tcl/shell text for the signoff stages, with no third-party imports.

`signoff.py` (the backend) and `tools/signoff_smoke.py` (the real-image check, `make image-signoff-smoke`) build their Magic, Netgen and OpenROAD scripts here, so the smoke exercises exactly the text the backend
runs. Do not copy these strings into another module: a copy would let the smoke pass while the backend ran something else.

Everything is parameterised by paths and names the caller has already validated (`IDENT` for cell names).
"""

from __future__ import annotations

DRC_FATAL = "WL_DRC_FATAL"
STA_DONE = "WL_STA_DONE"
# Log fragments that mean the layout did not load. A report written after one of these is never trusted.
LOAD_FAILURES = (DRC_FATAL, "couldn't be read", "Cannot open", "Error while reading")
SKY130_WIRE_RC = ("met2", "met5")  # (signal, clock) layers, as in the sky130hd flow scripts


def sta_tcl(
    *,
    odb: str,
    liberty: str,
    sdc: str | None = None,
    clock_port: str | None = None,
    clock_period_ns: float | None = None,
    spef: str | None = None,
) -> str:
    tcl = [f"read_db {odb}", f"read_liberty {liberty}"]
    if sdc:
        tcl.append(f"read_sdc {sdc}")
    elif clock_port:
        tcl.append(f"create_clock -name clk -period {clock_period_ns} [get_ports {clock_port}]")
    if spef:
        tcl.append(f"read_spef {spef}")
    else:
        # estimate_parasitics needs a wire RC; without one OpenROAD estimates nothing useful.
        tcl.append(f"set_wire_rc -signal -layer {SKY130_WIRE_RC[0]}")
        tcl.append(f"set_wire_rc -clock -layer {SKY130_WIRE_RC[1]}")
        tcl.append("estimate_parasitics -placement")
    tcl += [
        "report_wns",
        "report_tns",
        "report_worst_slack -max",
        "report_worst_slack -min",
        "report_checks -path_delay max -group_path_count 3 -format full",
        f"puts {STA_DONE}",
        "exit",
    ]
    return "\n".join(tcl) + "\n"


def drc_tcl(*, gds: str, top: str, report: str = "/work/drc.rpt") -> str:
    """Same sequence as LibreLane's scripts/magic/drc.tcl, writing the same report format.

    `drc catchup` is required: `drc check` only queues areas, so listing first can report 0. A top cell missing from the 
    GDS would load as an empty cell (count 0): quit with no COUNT line instead, which maps to tool_error.
    """
    return "\n".join(
        [
            "crashbackups disable",
            "locking disable",
            "units internal",
            "gds noduplicates true",
            "gds readonly true",
            f"gds read {gds}",
            f"if {{[lsearch -exact [cellname list allcells] {top}] < 0}} {{",
            f'  puts "{DRC_FATAL} no top cell"',
            "  quit -noprompt",
            "}",
            f"set fout [open {report} w]",
            "set oscale [cif scale out]",
            f"load {top}",
            "select top cell",
            "drc euclidean on",
            "drc style drc(full)",
            "drc check",
            "drc catchup",
            "set drcresult [drc listall why]",
            "set count 0",
            f'puts $fout "{top}"',
            'puts $fout "----------------------------------------"',
            "foreach {errtype coordlist} $drcresult {",
            "  puts $fout $errtype",
            '  puts $fout "----------------------------------------"',
            "  foreach coord $coordlist {",
            "    set a [expr {$oscale * [lindex $coord 0]}]",
            "    set b [expr {$oscale * [lindex $coord 1]}]",
            "    set c [expr {$oscale * [lindex $coord 2]}]",
            "    set d [expr {$oscale * [lindex $coord 3]}]",
            '    puts $fout [format " %.3fum %.3fum %.3fum %.3fum" $a $b $c $d]',
            "    incr count",
            "  }",
            '  puts $fout "----------------------------------------"',
            "}",
            'puts $fout "\\[INFO\\] COUNT: $count"',
            "close $fout",
            "quit -noprompt",
            "",
        ]
    )


def extract_tcl(
    *, gds: str, top: str, cell_spice: str | None, out_spice: str, ext_dir: str = "/work/ext"
) -> str:
    lines = ["crashbackups disable", "locking disable", "drc off", f"gds read {gds}"]
    if cell_spice:
        lines.append(f"readspice {cell_spice}")
    lines += [
        f"load {top} -dereference",
        f"file mkdir {ext_dir}",
        f"cd {ext_dir}",
        "extract do local",
        "extract no capacitance",
        "extract no coupling",
        "extract no resistance",
        "extract no adjust",
        "extract unique notopports",
        "extract",
        "ext2spice lvs",
        f"ext2spice -o {out_spice}",
        "quit -noprompt",
        "",
    ]
    return "\n".join(lines)


def netgen_verilog_lvs_tcl(
    *, spice: str, top: str, cell_spice: str, netlist: str, setup: str, report: str
) -> str:
    return "\n".join(
        [
            f"set circuit1 [readnet spice {spice}]",
            "set circuit2 [readnet verilog /dev/null]",
            f"readnet spice {cell_spice} $circuit2",
            f"readnet verilog {netlist} $circuit2",
            f'lvs "$circuit1 {top}" "$circuit2 {top}" {setup} {report} -blackbox',
            "quit",
            "",
        ]
    )


def lvs_sh(*, magicrc: str, top: str) -> str:
    return "\n".join(
        [
            "cd /work",
            f"magic -dnull -noconsole -rcfile {magicrc} /work/extract.tcl || exit $?",
            f"[ -s /work/{top}.spice ] || exit 4",
            "netgen -batch source /work/lvs.tcl",
            "",
        ]
    )
