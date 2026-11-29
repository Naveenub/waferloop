"""Mutation score for a testbench: how many small RTL bugs does it catch?

Each mutant flips one operator or constant in the RTL (comments and strings are not touched) and is
run through `simulate` with the testbench under test. Per mutant:
  killed    the run failed (the testbench noticed the bug)
  survived  the run passed (the bug went unnoticed, or the mutant is equivalent to the original)
  invalid   the mutant did not build or the tool errored; excluded from the score
score = killed / (killed + survived); None when nothing valid ran. Equivalent mutants count as
survivors, so thresholds below 1.0 are expected. Callers must pass a testbench that already passes
on the unmutated RTL, otherwise every mutant is "killed".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend

# (pattern, replacement). Lookarounds keep `<=` (non-blocking assign), `->`, `+:`, `~&` intact.
OPERATORS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p), r)
    for p, r in (
        (r"(?<![=!<>])==(?!=)", "!="),
        (r"!=(?!=)", "=="),
        (r"&&", "||"),
        (r"\|\|", "&&"),
        (r"(?<![&])&(?![&])", "|"),
        (r"(?<![|])\|(?![|])", "&"),
        (r"(?<![+])\+(?![+=:])", "-"),
        (r"(?<![\-<])-(?![\->=:])", "+"),
        (r"(?<![<=])<(?![<=])", ">="),
        (r"(?<![>\-=])>(?![>=])", "<="),
        (r"(?<![~^])\^(?![~^])", "&"),
        (r"(?<!>)>>(?![>=])", "<<"),
        (r"(?<!<)<<(?![<=])", ">>"),
        (r"!(?!=)", ""),  # drop a logical not
        (r"~(?![&|^])", ""),  # drop a bitwise not
        (r"\b1'b0\b", "1'b1"),
        (r"\b1'b1\b", "1'b0"),
    )
)
_COMMENT_OR_STRING = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"", re.S)


@dataclass(frozen=True)
class Mutant:
    file: str
    start: int
    old: str
    new: str
    line: int


@dataclass
class MutationResult:
    killed: int = 0
    survived: int = 0
    invalid: int = 0
    survivors: list[Mutant] = field(default_factory=list)

    @property
    def score(self) -> float | None:
        valid = self.killed + self.survived
        return self.killed / valid if valid else None


def _blank(text: str) -> str:
    """Comments and strings replaced by spaces, same length, newlines kept (offsets stay valid)."""
    return _COMMENT_OR_STRING.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def find_mutants(sources: dict[str, str]) -> list[Mutant]:
    out: list[Mutant] = []
    for name in sorted(sources):
        text = sources[name]
        code = _blank(text)
        found: dict[int, Mutant] = {}
        for pat, repl in OPERATORS:
            for m in pat.finditer(code):
                found.setdefault(
                    m.start(),
                    Mutant(name, m.start(), m[0], repl, text.count("\n", 0, m.start()) + 1),
                )
        out += [found[k] for k in sorted(found)]
    return out


def select(mutants: list[Mutant], n: int) -> list[Mutant]:
    """Evenly spaced and deterministic, so a rerun scores the same mutants."""
    if n <= 0:
        return []
    if len(mutants) <= n:
        return mutants
    return [mutants[i * len(mutants) // n] for i in range(n)]


def apply(sources: dict[str, str], m: Mutant) -> dict[str, str]:
    t = sources[m.file]
    return {**sources, m.file: t[: m.start] + m.new + t[m.start + len(m.old) :]}


def mutation_score(
    backend: FlowBackend,
    sources: dict[str, str],
    tb_path: str,
    work_dir: Path,
    cfg: dict,
    authorize: Authorizer = deny_all,
    agent: str = "mutation",
    max_mutants: int = 10,
) -> MutationResult:
    res = MutationResult()
    for i, m in enumerate(select(find_mutants(sources), max_mutants), 1):
        d = work_dir / f"mut_{i:02d}"
        d.mkdir(parents=True, exist_ok=True)
        paths = []
        for name, text in apply(sources, m).items():
            (d / Path(name).name).write_text(text)
            paths.append(str(d / Path(name).name))
        r = dispatch(
            backend, agent, "simulate", {"rtl": paths, "tb": tb_path, "cfg": cfg}, authorize
        )
        if r.status == "error" or any(v.get("kind") == "sim_build_error" for v in r.violations):
            res.invalid += 1
        elif r.status == "ok":
            res.survived += 1
            res.survivors.append(m)
        else:
            res.killed += 1
    return res
