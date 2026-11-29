# Phase 2 checklist: verify and signoff

Exit criteria (blueprint section 2): coverage and formal agents beat the baseline on the eval set; the signoff fixer 
closes >= 50% of DRC/LVS violations unaided.

**Status: code, tests and eval gates are in; the exit criteria are NOT met yet.** Nothing here has run against the real 
tool image (the P0 image build and baseline are still pending). The 164 unit tests and `python -m eval.p2 --dry-run` 
use fakes, so they prove the plumbing and the gate arithmetic, not performance.

## What exists

| Piece | Where |
|---|---|
| `formal` (SymbiYosys), `simulate` (Verilator + lcov coverage) | `adapters/open/verify.py` |
| `sta` (OpenROAD), `drc` (Magic), `lvs` (Magic + Netgen) | `adapters/open/signoff.py` |
| Itemized DRC (rule + bbox), LVS classes, `report_only` and `overrides` in `place_route` | `adapters/open/backend.py` |
| Parsers: sby, Verilator, lcov, Magic DRC report, OpenSTA slack | `adapters/open/parsers.py` |
| Signoff fixer loop + deterministic playbook | `services/verify/wl_verify/signoff_fix.py` |
| Fixer allowlist (what a fixer may change) | `services/verify/wl_verify/knobs.py` |
| Coverage-closure loop, formal loop, PPA sweep | `coverage.py`, `formal.py`, `ppa_sweep.py` |
| LLM roles (fixer proposer, testbench writer, lemma writer) | `llm.py` |
| Agent-to-tool policy | `policy.py` |
| Eval + gates | `eval/p2.py`, `eval/suites/p2_verify_signoff.yaml`, `eval/p2_cases/` |

## Guardrails (each has a test)

- Verdicts and counts come from tools. `formal` is "ok" only on sby `DONE (PASS`; `simulate` only on exit 0 plus               `WL_TEST_PASS`; an unrecognised log is "error", never a pass.
- Fixer allowlist: no check can be switched off, no `ERROR_ON_*`, no ignored cells, and the clock period/port are immutable.
  Out-of-range or unknown keys are rejected and recorded.
- A clean fixer result needs a confirming run with the flow's own signoff checkers enabled.
- Formal: the LLM may only append `assert`/`cover` lemmas, never `assume`/`restrict`, never edit the seed. Counterexample
  on the seed is final. Cover statements must be reachable (vacuity check).
- Coverage: credit only from passing runs; a failing seed is escalated, never "fixed"; coverage can not go down.
- Sweeps are bounded by runs, wall clock and patience.

## Before the gates mean anything

1. Build the image with `make image`. `NIXPKGS_FORMAL_REV` is now pinned in `images/tools.lock.env` (the nixpkgs rev
   LibreLane 3.0.17 pins; sby 0.58 exists there) and `make image` refuses an empty value. The build fails unless
   `/opt/tool-versions.txt` lists g++, make, verilator and sby. Still unbuilt: the Nix layer was written, not run.
2. First real run of each new stage; the invocations were written from the LibreLane 3.0.17 sources and from memory of
   sby/Verilator/Netgen, not executed:
   - `sby` log lines (`Assert failed in`, `DONE (...)`) and `.sby` layout;
   - `verilator --binary -o sim` and `verilator_coverage --write-info` (does the lcov `SF:` path contain `src/`? does it
     emit `BRDA`?);
   - Magic `drc listall why` report written by `drc.tcl` and the Magic extract + Netgen LVS scripts (LVS wants the powered
     netlist, artifact `pnl`);
   - `report_wns` output format (`wns max -0.1` handled, plain `wns -0.1` too).
3. Run `make eval-p2` (fetches the three signoff blocks via `make flow-uart_tx flow-fifo_sync flow-alu32`, then
   `python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml`; `ARGS=--llm` adds the gateway proposers). A real run
   first does a preflight and exits 2 without running if sby/Verilator/solvers are missing from the image, block sources
   were not fetched, or the suite has fewer than 3 signoff cases. The gates then fail if fewer than 3 cases actually start
   dirty, or if any stage ends as `tool_error` (`no_tool_errors`).

## Known limits

- LVS has no config-level fix in the playbook beyond routing effort; expect low LVS closure.
- Mutation score exists (`agents/testbench/mutation.py`, opt-in gate on `TestbenchAgent`), but its operator set is small
  (operators, shifts, negation, 1-bit constants) and equivalent mutants count as survivors. Use it to compare testbenches,
  not as proof of verification.
- Formal has no BMC fallback: an undecided property ends as `inconclusive`.
- Only 1 coverage case and 3 formal cases ship, all tiny. Add real blocks before trusting the gate.
- The EDA MCP server enforces `agents.policy` (default deny). `wl_verify.policy` now reads the same table, so eval and the
  server cannot disagree. The fab MCP server (`mcp/fab/mcp_fab/server.py`) still authorizes everything; that is outside P2.
