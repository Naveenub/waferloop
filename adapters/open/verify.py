"""OpenBackend verification stages: `formal` (SymbiYosys) and `simulate` (Verilator + coverage).

Verdicts come only from the tools' own output. `formal` never reports "ok" unless sby printed
`DONE (PASS`; `simulate` never reports "ok" unless the run exited 0 *and* the testbench printed the
pass marker. Anything unrecognised is an "error", never a pass.

Both stages need tools the P0 image may not carry yet (sby + a solver; g++ and make for Verilator
--binary). If a tool is missing the stage returns status "error" with kind `tool_error`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapters.contract import StageResult
from adapters.open.common import IDENT, INFRA_EXITS, err, new_job, read_text, stage_files
from adapters.open.parsers import (
    parse_lcov,
    parse_sby_log,
    parse_verilator_log,
    parse_yosys_log,
)
from adapters.open.runner import Runner

PASS_MARKER = "WL_TEST_PASS"  # a self-checking testbench prints this just before $finish
_ENGINES = {
    "smtbmc_boolector": "smtbmc boolector",
    "smtbmc_z3": "smtbmc z3",
    "abc_pdr": "abc pdr",
}
_STAGED_PREFIX = re.compile(r"^(?:.*/)?\d{3}_")


class FormalCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top: str
    mode: Literal["prove", "bmc", "cover"] = "prove"
    depth: int = Field(default=20, ge=1, le=500)
    engine: Literal["smtbmc_boolector", "smtbmc_z3", "abc_pdr"] = "smtbmc_boolector"
    timeout_s: int = Field(default=600, ge=10, le=7200)


class SimCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top: str  # design under test; only its files count towards coverage
    tb_top: str = "tb"
    timeout_s: int = Field(default=600, ge=10, le=3600)


def _orig(name: str) -> str:
    """`src/003_alu.v` -> `alu.v` (what the caller and the agents know the file as)."""
    return _STAGED_PREFIX.sub("", name)


class VerifyStages:
    runner: Runner
    work_root: Path

    # ---- formal --------------------------------------------------------------------------
    def formal(self, rtl: list[str], props: str, cfg: dict) -> StageResult:
        try:
            c = FormalCfg(**cfg)
        except ValidationError as e:
            return err(f"bad formal cfg: {e.errors()[0]['msg']}", "bad_input")
        if not IDENT.match(c.top):
            return err("invalid top module name", "bad_input")
        if c.engine == "abc_pdr" and c.mode != "prove":
            return err("engine abc_pdr only supports mode=prove", "bad_input")
        if not rtl:
            return err("no RTL files given", "bad_input")

        job = new_job(self.work_root, "formal")
        staged, bad = stage_files(job, "src", [*rtl, props])
        if bad:
            return bad
        names = [Path(s).name for s in staged]
        sby = "\n".join(
            [
                "[options]",
                f"mode {c.mode}",
                f"depth {c.depth}",
                # abc pdr counterexamples are converted to traces with an SMT solver; sby's default
                # (yices) is not in the image, z3 is (a real run died with "yices-smt2 not found").
                # sby 0.58 only accepts `aigsmt` in bmc/prove/live; in cover mode it is an
                # "Unused option" error, so every vacuity check would end as tool_error.
                *(["aigsmt z3"] if c.mode != "cover" else []),
                "",
                "[engines]",
                _ENGINES[c.engine],
                "",
                "[script]",
                *[f"read -formal -sv {n}" for n in names],
                f"prep -top {c.top}",
                "",
                "[files]",
                *staged,
                "",
            ]
        )
        (job / "prop.sby").write_text(sby)
        out = self.runner.run(["sby", "-f", "/work/prop.sby"], job, c.timeout_s, "formal.log")
        log = read_text(job / "formal.log")
        artifacts = {"log": (job / "formal.log").as_uri(), "sby": (job / "prop.sby").as_uri()}
        for trace in sorted((job / "prop").glob("engine_*/trace*.vcd"))[:1]:
            artifacts["trace"] = trace.as_uri()
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}

        if out.timed_out:
            return StageResult(
                status="error",
                violations=[{"kind": "timeout", "severity": "error", "message": "sby timed out"}],
                tool_version="sby",
                **base,
            )
        p = parse_sby_log(log)
        verdict, violations = p["verdict"], p["violations"]
        metrics: dict[str, float] = {"depth": float(c.depth)}
        if c.mode == "cover":
            metrics |= {
                "cover_reached": float(p["reached"]),
                "cover_unreached": float(p["unreached"]),
            }

        if verdict == "PASS":
            metrics["proof_complete"] = 1.0 if c.mode == "prove" else 0.0
            return StageResult(status="ok", metrics=metrics, tool_version="sby", **base)
        if verdict == "FAIL":
            if not violations:
                violations = [
                    {"kind": "formal_cex", "severity": "error", "message": "sby reported FAIL"}
                ]
            if p["cex_step"] is not None:
                metrics["cex_step"] = float(p["cex_step"])
            return StageResult(
                status="fail", metrics=metrics, violations=violations, tool_version="sby", **base
            )
        if verdict in ("UNKNOWN", "TIMEOUT"):
            violations = [
                *violations,
                {
                    "kind": "formal_inconclusive",
                    "severity": "error",
                    "message": f"sby verdict {verdict} (engine {c.engine}, depth {c.depth})",
                },
            ]
            return StageResult(
                status="fail", metrics=metrics, violations=violations, tool_version="sby", **base
            )
        # ERROR or no verdict. A diagnosable front-end error (bad property syntax) is "fail";
        # infrastructure or an unrecognised log is "error".
        diag = [v for v in parse_yosys_log(log) if v["severity"] == "error"]
        if verdict == "ERROR" and diag and out.exit_code not in INFRA_EXITS:
            return StageResult(status="fail", violations=diag, tool_version="sby", **base)
        return StageResult(
            status="error",
            violations=[
                {
                    "kind": "tool_error",
                    "severity": "error",
                    "message": f"sby exited {out.exit_code} with verdict {verdict}",
                }
            ],
            tool_version="sby",
            **base,
        )

    # ---- simulation + coverage -----------------------------------------------------------
    def simulate(self, rtl: list[str], tb: str, cfg: dict) -> StageResult:
        try:
            c = SimCfg(**cfg)
        except ValidationError as e:
            return err(f"bad sim cfg: {e.errors()[0]['msg']}", "bad_input")
        if not (IDENT.match(c.top) and IDENT.match(c.tb_top)):
            return err("invalid top or tb_top module name", "bad_input")
        if not rtl:
            return err("no RTL files given", "bad_input")

        job = new_job(self.work_root, "sim")
        src, bad = stage_files(job, "src", rtl)
        if bad:
            return bad
        tbf, bad = stage_files(job, "tb", [tb])
        if bad:
            return bad
        # Everything interpolated is validated (tb_top) or generated (staged paths).
        # --binary's generated main() does not write coverage.dat in Verilator 5.020 (checked on a real
        # run), so own the main: run to $finish, then write coverage explicitly. tb_top is IDENT-checked.
        (job / "main.cpp").write_text(
            f'#include "V{c.tb_top}.h"\n#include <memory>\n'
            "int main(int argc, char** argv) {\n"
            "  const std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};\n"
            "  ctx->commandArgs(argc, argv);\n"
            f"  const std::unique_ptr<V{c.tb_top}> top{{new V{c.tb_top}{{ctx.get()}}}};\n"
            "  while (!ctx->gotFinish()) {\n"
            "    top->eval();\n"
            "    if (!top->eventsPending()) break;\n"
            "    ctx->time(top->nextTimeSlot());\n"
            "  }\n"
            "  top->final();\n"
            '  ctx->coveragep()->write("coverage.dat");\n'
            "  return ctx->gotError() ? 1 : 0;\n"
            "}\n"
        )
        (job / "sim.sh").write_text(
            "\n".join(
                [
                    "cd /work",
                    'echo "== WL_BUILD =="',
                    "verilator --cc --exe --build --timing --assert --coverage -Wno-fatal"
                    f" --top-module {c.tb_top} -Mdir obj_dir -o sim main.cpp {' '.join(src + tbf)}"
                    ' || { rc=$?; echo "== WL_BUILD_FAILED:$rc =="; exit $rc; }',
                    'echo "== WL_RUN =="',
                    "./obj_dir/sim",  # main.cpp writes coverage.dat into cwd
                    "rc=$?",
                    'echo "== WL_RUN_EXIT:$rc =="',
                    "[ -f coverage.dat ] && verilator_coverage --write-info coverage.info"
                    " coverage.dat",
                    "exit $rc",
                    "",
                ]
            )
        )
        out = self.runner.run(["bash", "/work/sim.sh"], job, c.timeout_s, "sim.log")
        log = read_text(job / "sim.log")
        artifacts = {"log": (job / "sim.log").as_uri(), "script": (job / "sim.sh").as_uri()}
        base = {"exit_code": out.exit_code, "artifacts": artifacts, "log_uri": artifacts["log"]}

        if out.timed_out:
            return StageResult(
                status="error",
                violations=[
                    {"kind": "timeout", "severity": "error", "message": "simulation timed out"}
                ],
                tool_version="verilator",
                **base,
            )
        diags = parse_verilator_log(log)
        if "== WL_BUILD_FAILED" in log or "== WL_RUN ==" not in log:
            for v in diags:
                v["kind"] = "sim_build_error"
                v["file"] = _orig(v["file"])
            if not diags or out.exit_code in INFRA_EXITS:
                diags.append(
                    {
                        "kind": "tool_error",
                        "severity": "error",
                        "message": f"verilator build exited {out.exit_code} without a diagnosis",
                    }
                )
                return StageResult(
                    status="error", violations=diags, tool_version="verilator", **base
                )
            return StageResult(status="fail", violations=diags, tool_version="verilator", **base)

        metrics: dict[str, float] = {}
        holes: list[dict] = []
        info = job / "coverage.info"
        if info.is_file():
            artifacts["coverage"] = info.as_uri()
            cov = parse_lcov(read_text(info), include="src/")
            (lc, lt), (bc, bt) = cov["lines"], cov["branches"]
            if lt:
                metrics["line_cov_pct"] = 100.0 * lc / lt
            if bt:
                metrics["branch_cov_pct"] = 100.0 * bc / bt
            if lt + bt:
                metrics["coverage_pct"] = 100.0 * (lc + bc) / (lt + bt)
                metrics["cov_points_total"] = float(lt + bt)
                metrics["cov_points_hit"] = float(lc + bc)
            holes = [
                {
                    "kind": "coverage_hole",
                    "severity": "warning",
                    "file": _orig(h["file"]),
                    "line": h["line"],
                    "message": f"uncovered {h['type']}"
                    + (f" {h['branch']}" if "branch" in h else ""),
                }
                for h in cov["holes"]
            ]

        passed = out.exit_code == 0 and PASS_MARKER in log
        if passed:
            return StageResult(
                status="ok", metrics=metrics, violations=holes, tool_version="verilator", **base
            )
        if out.exit_code in INFRA_EXITS:
            return StageResult(
                status="error",
                metrics=metrics,
                violations=[
                    {
                        "kind": "tool_error",
                        "severity": "error",
                        "message": "simulator could not run",
                    }
                ],
                tool_version="verilator",
                **base,
            )
        fails = [{**v, "kind": "test_failed"} for v in diags] or [
            {
                "kind": "test_failed" if out.exit_code else "test_no_pass_marker",
                "severity": "error",
                "message": f"simulation exited {out.exit_code}"
                + ("" if out.exit_code else f" without printing {PASS_MARKER}"),
            }
        ]
        return StageResult(
            status="fail",
            metrics=metrics,
            violations=[*fails, *holes],
            tool_version="verilator",
            **base,
        )
