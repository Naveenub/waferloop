"""Render one ngspice deck per corner from the testbench template.

Template tokens: @MODELS@ @NETLIST@ @TEMP@ @VDD@ @NONCE@. The block netlist is linted first: it may
only define subckts, params and models, so it cannot add control blocks, shell escapes, includes or
an early `.end`.
"""

from __future__ import annotations

import re

from analog_flow.spec import AnalogSpec, Corner

_ALLOWED_DOT = {".subckt", ".ends", ".param", ".model"}


class NetlistLintError(ValueError):
    pass


def lint_netlist(text: str) -> None:
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("*", "+")):
            continue
        if line.startswith("."):
            head = line.split()[0].lower()
            if head not in _ALLOWED_DOT:
                raise NetlistLintError(f"line {n}: directive {head} not allowed in a block netlist")
        elif not re.match(r"^[A-Za-z][A-Za-z0-9_.$]*\s", line + " "):
            raise NetlistLintError(f"line {n}: not a device line")
        if re.search(r"[;`$]|\bshell\b|\bsystem\b|\bexec\b", line, re.I) and not line.startswith(
            "*"
        ):
            # `$` only appears in comments or inline-comment syntax in valid netlists we accept
            raise NetlistLintError(f"line {n}: forbidden token")


def render_deck(spec: AnalogSpec, corner: Corner, template: str, nonce: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{16,64}", nonce):
        raise ValueError("bad nonce")
    models = [f".include {p}" for p in spec.includes] + [f".lib {spec.lib} {corner.process}"]
    out = template
    for token, value in (
        ("@MODELS@", "\n".join(models)),
        ("@NETLIST@", f".include {spec.netlist}"),
        ("@TEMP@", repr(float(corner.temp_c))),
        ("@VDD@", repr(float(corner.vdd))),
        ("@NONCE@", nonce),
    ):
        if token not in out:
            raise ValueError(f"template is missing {token}")
        out = out.replace(token, value)
    return out
