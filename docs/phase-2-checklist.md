# Phase 2 checklist: verify and signoff

Exit criteria (blueprint section 2): coverage and formal agents beat the baseline on the eval set; the signoff fixer closes >= 50% of DRC/LVS violations unaided.

**Status: code, tests and eval gates are in; the exit criteria are NOT met yet.** Nothing here has run against the real tool image (the P0 image build and baseline are still pending). The 164 unit tests and `python -m eval.p2 --dry-run` use fakes, so they prove the plumbing and the gate arithmetic, not performance.

## Measured results

`make eval-p2` rewrites the block below from `eval/reports/p2_report.json` (`python -m eval.p2_record`). It refuses dry-run and old reports, and writes "unmeasured" instead of a verdict when any stage ended as `tool_error`, fewer than 3 cases started dirty, or the agent arms ran without `ARGS=--llm`. It reads "Not recorded yet." until a run on the built image (Magic, OpenROAD, SKY130 PDK) has written it.

<!-- p2-results:begin -->
Exit criteria (fixer closes >=50% of DRC/LVS violations; coverage and formal agents beat baseline): unmeasured. Not recorded yet.
<!-- p2-results:end -->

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

- Verdicts and counts come from tools. `formal` is "ok" only on sby `DONE (PASS`; `simulate` only on exit 0 plus              `WL_TEST_PASS`; an unrecognised log is "error", never a pass.
- Fixer allowlist: no check can be switched off, no `ERROR_ON_*`, no ignored cells, and the clock period/port are             immutable. Out-of-range or unknown keys are rejected and recorded.
- A clean fixer result needs a confirming run with the flow's own signoff checkers enabled.
- Formal: the LLM may only append `assert`/`cover` lemmas, never `assume`/`restrict`, never edit the seed. Counterexample     on the seed is final. Cover statements must be reachable (vacuity check). When the ladder ends without a verdict, one       deeper BMC run on the seed properties (no lemmas) decides only a counterexample; a clean bounded run is `bounded`, never    `proved`, and never counts as decided in the eval.
- Coverage: credit only from passing runs; a failing seed is escalated, never "fixed"; coverage can not go down.              `--mutants N` on the eval also scores the seed and the final testbench (a drop means checks were weakened).
- Sweeps are bounded by runs, wall clock and patience.

To measure only the fixer criterion (it needs the image's Magic, OpenROAD, KLayout and Netgen, not sby, Verilator or a model), run `make eval-p2-fixer`. It writes the same block; the coverage, formal and false-proof rows read "arm not run". The rate counts only closures the confirming run (flow checkers on) agreed with; a report-only zero that fails to confirm closes nothing. If fewer than 3 stressed cases start dirty the row stays "unmeasured": retune `core_util`/`target_density_pct` in `signoff_cases` rather than lowering `min_dirty_signoff_cases`.

## Before the gates mean anything

0. `make image-signoff-smoke` (a prerequisite of `eval-p2` and `eval-p2-fixer`, so it cannot be skipped) runs the backend's     own Magic DRC/extract, Netgen and OpenROAD STA scripts (`adapters/open/signoff_scripts.py`) on the real image with           controls: clean met1 square = DRC 0, 0.05 um-wide met1 = itemized violation with a micron-scale box, extracted netlist       matches itself and does not match a changed-width copy, STA reads real `report_wns`/`report_worst_slack` output at 10 ns     (met) and 0.05 ns (wns < 0). **Written, not run**: no image was available when it was added, so the                          Magic/extract/LVS/OpenSTA lines below stay "unproven" until it prints all PASS (`eval/reports/signoff_smoke.json`). It       does not cover the Verilog-netlist LVS of a routed block (`OpenBackend.lvs`); `make eval-p2` still decides that. The         stages now refuse to judge incomplete output: STA needs the setup, hold and wns lines plus its end marker (a missing         hold line used to read as met), DRC and LVS logs saying the layout did not load are `tool_error`, and an LVS report with     no verdict line is `tool_error` rather than a mismatch. STA also sets the wire RC before `estimate_parasitics`.
1. Build the image with `make image`. `NIXPKGS_FORMAL_REV` is now pinned in `images/tools.lock.env` (the nixpkgs rev            LibreLane 3.0.17 pins; sby 0.58 exists there) and `make image` refuses an empty value. The build fails unless                `/opt/tool-versions.txt` lists g++, make, verilator and sby. Still unbuilt: the Nix layer was written, not run.
2. First real run of each new stage. Run once against real tools outside the image (Verilator 5.020, yosys 0.33 + matching      sby, z3, netgen 1.5.133; `adapters/open/test_real_tools.py` repeats it whenever the tools are on PATH). It found five        defects, all fixed here:
   - sby: the `DONE (...)` regex rejected the `/` in `[/work/prop]`, so **every** verdict was `None`; smtbmc prove mode tags      lines `engine_0.basecase:` / `engine_0.induction:`, and an induction-step failure is not a counterexample (a true, non-      k-inductive property would have been reported as one); `abc pdr` counterexamples need an SMT solver for trace                conversion and sby defaults to yices (`aigsmt z3` is now in the `.sby`).
   - Verilator: 5.020 rejects `+verilator+coverage+file+`, and the `--binary` main() never writes `coverage.dat` (every           coverage metric was empty); the stage now builds with its own `main.cpp` that writes it. The lcov `SF:` path is              `src/...` as assumed; 5.020 emits line records only, no `BRDA`, so `branch_cov_pct` is absent there and `coverage_pct`       is line coverage.
   - Netgen: real mismatch reports say `NET mismatches:` / `DEVICE mismatches:`, which the class table missed, so real LVS        failures all fell into the generic `mismatch` class and the class-aware fixer rungs never fired. A second real run           (Verilator 5.020, yosys 0.33 + sby from its `yosys-0.33` tag, z3, netgen 1.5.133; 31 tests in `test_real_tools.py` and       `test_real_tool_formats.py`) found two fixture defects, both fixed: `coverage/pwm8.v` had lost the `+` in                    `cnt <= cnt + 8'd1` (Verilator build error), and `gray4_bug.v` sat in `coverage/` while the suite and the test read          `formal/gray4_bug.v`. Pairing matters: sby 0.58 against Yosys 0.33 crashes in the `abc pdr` engine                           (`KeyError: 'asserts'`, a verdict of `None`), so use the sby release that matches the Yosys in the image. Still NOT          run: Magic `drc listall why` / extract (needs the sky130 tech and Magic 8.3.x from the image), the Netgen LVS on a real      extracted netlist with `sky130A_setup.tcl` (only a toy match/mismatch was run), the `.sby` with the image's sby 0.58 +       Yosys 0.62, Verilator from the Nix closure, and OpenROAD `report_wns` output. Static review of the three signoff             invocations (no tools were run) aligned `signoff.drc`/`signoff.lvs` with the dev-verified `analog.py` ones: DRC now          runs `drc catchup` before `drc listall why` (without it the list can be empty, a false clean) and refuses a top cell         missing from the GDS; the extract calls `ext2spice -o` on the loaded cell instead of `<top>.ext`. These are still            unproven on the image: run `make eval-p2` and read the three stages' logs (`drc.log`, `lvs.log`, `sta.log`).
     Debian's package installs Netgen as `netgen-lvs`; the image's Nix build provides `netgen`.
3. Run `make eval-p2` (fetches the three signoff blocks via `make flow-uart_tx flow-fifo_sync flow-alu32`, then
   `python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml`; `ARGS=--llm` adds the gateway proposers, and is needed       for the coverage and formal criteria to be measured). It then records the result in the block above. A real run first        does a preflight and exits 2 without running if sby/Verilator/solvers are missing from the image, block sources were not     fetched, or the suite has fewer than 3 signoff cases. The gates then fail if fewer than 3 cases actually start dirty, or     if any stage ends as `tool_error` (`no_tool_errors`).

## Known limits

- The LVS playbook is class-aware (`signoff_fix.LVS_RUNGS`): net mismatches (shorts/opens) get stronger global-route margin    and detailed-route effort, device/pin mismatches get tighter tap spacing, `property_fail` (device sizing) gets nothing and   escalates. These are heuristics inside the fixer allowlist; no closure rate has been measured, and LVS masking knobs stay    forbidden.
- Mutation score (`agents/testbench/mutation.py`) gates `TestbenchAgent` (opt-in) and is reported by the P2 eval with          `--mutants N` (off by default: one simulation per mutant). It is reported, not a P2 gate. Its operator set is small          (operators, shifts, negation, 1-bit constants) and equivalent mutants count as survivors. Use it to compare testbenches,     not as proof of verification.
- Formal has a BMC fallback, but BMC only bounds the search: an undecided property ends as `bounded` (no counterexample up     to `bounded_depth`) or `inconclusive`, never `proved`. The one-run baseline in the eval runs without it.
- 11 coverage cases and 16 formal cases ship (ALU, counters, FIFO, arbiter, CRC, gray4, lfsr8, pwm8, plus four larger blocks   of 100-180 lines: `uart_core` (baud generator, transmitter, 16x-oversampling receiver with parity, framing, break and        overrun), `fifo16`, `spi_master` (all four modes) and `axil_regs` (AXI4-Lite register file with SLVERR/DECERR and byte       strobes)). Every formal verdict matches its `expect` under both `smtbmc z3` and `abc pdr`, and every coverage seed passes    and leaves holes (line coverage 43-91%; the four larger seeds: 86, 71, 91 and 71%). The formal wrappers instantiate          shallow configurations (short frames, narrow buses) because z3 on this image is slow on deep or XOR-heavy models;            `uart_core` has no formal case for that reason (z3 needed minutes), so it is a coverage block only. The older cases are      still tiny (tens of lines); the four new ones are the first with real structure. The >= 50% fixer closure rate remains       **unmeasured**: it needs Magic/OpenROAD and the sky130 PDK on the real image (`make eval-p2`), and nothing here fabricates   a number for it. Larger signoff blocks (the `signoff_cases` are still the three pinned smoke blocks) are still to add        before trusting the gate.
- The EDA MCP server enforces `agents.policy` (default deny; pinned `WL_MCP_AGENT`, the request's `agent` field is not         trusted). `wl_verify.policy` now reads the same table, so eval and the server cannot disagree. The fab MCP server now        enforces `mcp_fab.policy` too (pinned `WL_MCP_AGENT`, default deny).
