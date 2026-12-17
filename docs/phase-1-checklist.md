# Phase 1: Design MVP

Scope (blueprint section 2): RTL to GDS on SKY130, GF180MCU and IHP SG13G2 via LibreLane. Agents: spec, RTL, testbench, 
flow-tuner. Exit: 20 benchmark blocks, >= 70% reach DRC/LVS-clean GDS with no human edits.

## Done in code (unit-tested with fake backends; no tool image was available when written)
- [x] PDK table: `adapters/open/pdk.py`; `cfg["pdk"]` on lint, simulate, synthesize, place_route
- [x] `lint` (Verilator) and `simulate` (Verilator `--binary --timing`, `TEST PASSED` contract)
- [x] Synthesis: include dirs, defines, `frontend: slang` for SystemVerilog
- [x] "Clean" is tool-derived: a GDS plus every PDK-required DRC and LVS metric present and zero. An absent metric
      (skipped signoff step) is never clean (`signoff_missing` violation)
- [x] Agents: spec (human approval gate), RTL (lint gate), testbench (simulation gate, failures go back to the RTL),
      flow-tuner (bounded sweep, deterministic ladder or LLM proposer, clamped)
- [x] Design graph: `agents/graphs/design_flow.py` (source-block and spec-block paths)
- [x] Policy: `agents/policy.py` per-agent tool allowlist and call caps; the MCP server no longer authorizes everything
- [x] Eval: `eval/suites/p1_rtl_to_gds.yaml` (20 blocks x 3 PDKs, per-PDK gate at 0.70), runner, pinned-source fetcher,
      JSON report. CI validates the suite with `python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run`           (`make ci` does not run it)
- [x] 15 new blocks elaborated with Yosys at their pinned revs and file lists

## Checked against upstream sources (2026-11-28), no image build
- [x] GF180 liberty is under `lib/`, not `liberty/` (this was wrong and is fixed); tie cells `tieh Z` / `tiel ZN` and buffer
      `buf_1 I Z` match open_pdks at LibreLane 3.0.17's pinned hash
- [x] IHP liberty, tie cells (`L_HI`/`L_LO`) and buffer (`buf_1 A X`) match IHP-Open-PDK
- [x] IHP signoff: it ships Magic, KLayout (DRC and LVS) and netgen setups, and Classic runs Magic.DRC, KLayout.DRC and
      Netgen.LVS by default, so every PDK now requires the same three metrics (the earlier "KLayout only" assumption for
      IHP was wrong)
- [x] Slang: `plugin -i slang` fails on Yosys >= 0.67 (slang is built in). The backend now probes `yosys -V` once and only
      loads the plugin on older builds (LibreLane's own gate)
- [x] ibex: with the suite's pinned file list, include dirs, defines and shim, `read_slang` plus `hierarchy -check; proc;
      flatten; check` pass with 0 errors on Yosys 0.71. One pinned `source_edits` entry is needed (yosys-slang rejects a
      net-reading variable initializer in `ibex_top.sv`). It is exact-match, applied once, and counted in each result

## Still unverified (needs `make image` and hours of compute)
- [x] Liberty paths, tie cells and buffers in `adapters/open/pdk.py` checked against the pinned ciel release packages
      (no differences; image not built for this check)
- [ ] Build the multi-PDK image; confirm `/opt/pdk-liberty.txt` lists exactly the three `pdk.py` liberty paths (i.e.
      `ciel enable` default libraries include the three std cell libs)
      The build now enforces this: `images/check_pdk_liberty.py` runs as a layer after `ciel enable` and fails `make image`
      unless the list equals the `pdk.py` liberty paths (checked offline against the Dockerfile `ls` by
      `adapters/open/test_pdk_liberty_check.py`). `make image-verify` repeats the check on the built image. Tick this box
      when `make image` and `make image-verify` have passed
- [x] Yosys version inside LibreLane 3.0.17's closure: 0.62 (flake.nix pins nix-eda 6.11.0, whose yosys.nix defaults to the
      v0.62 release; no override). Read from upstream sources, image not built; `make image` now fails if `yosys -V`
      differs (`YOSYS_VERSION` in `tools.lock.env`)
- [x] Re-run the ibex `read_slang` + `hierarchy -check; proc; flatten; check` pass on Yosys 0.62 (2026-12-02, YoWASP
      Yosys 0.62 git 7326bb7d6, built-in yosys-slang 05dc50c, `-j 1` because the wasm build cannot spawn threads): same
      file list, include dirs, `-DSYNTHESIS` and shim as the suite, 0 errors, 0 warnings, 0 check problems. It passes both
      with and without the `ibex_top.sv` `source_edits` entry, so on this slang rev the edit is not needed; it stays pinned
      (exact-match, harmless) until the 446240c plugin is checked
- [ ] Repeat that pass in the built image with the plugin LibreLane's closure ships (`plugin -i slang`, nix-eda pins rev
      446240c). The 0.62 pass above used a different yosys-slang rev and does not carry over to 446240c. If it passes
      unedited there, drop the `source_edits` entry from `p1_rtl_to_gds.yaml`
      Run `make ibex-slang-check` (`tools/flows/ibex_slang_check.py`: pinned ibex, no `source_edits`, in the built image,
      `check -assert`). Exit 0 (it only passes when the output names rev 446240c): drop the entry (and the note in
      `tools/flows/ibex/config.yaml`). Exit 1 or 2 (rev not confirmed): keep it. Not run: needs the image
- [ ] Synthesis and P&R of every block on every PDK; `make eval-p1` (needs Docker, the built image and `WL_GATEWAY_URL` for        the second pass; it runs `eval.harness` once without and once with an LLM, then `eval.p1_baseline` writes the per-PDK        rates into `docs/baseline.md`; the recorder rejects a report whose `llm` flag does not match its arm). Not run yet:          needs the image build first
- [x] Dont-use cells: LibreLane excludes some cells per PDK (`SYNTH_EXCLUDED_CELL_FILE`, `PNR_EXCLUDED_CELL_FILE`);
      P&R already applies them, but the backend's Yosys script mapped against the full liberty. `pdk.py` now carries each
      PDK's 3.0.17 list (sources and hashes in `pdk_excluded_cells.py`) and `synthesize` passes it as `-dont_use` to
      `dfflibmap` and `abc`. Not yet observed on a built image: that these cells were the cause of any routing or DRC
      failure, and a diff of the lists against the image's installed copies
- [ ] If a PDK misses 70%, fix the cause (config, tuner ladder, RTL fixes), not the threshold Causes found without the             image (2026-12-11), fixed in `synthesize`: (1) ibex on sky130 left one `$_DLATCH_N_` (pinned                                 `syn/rtl/prim_clock_gating.v`) unmapped, Yosys 0.62 + slang; now mapped via `adapters/open/latch_maps/` (sky130,             ihp_sg13g2: copied from open_pdks / IHP-Open-PDK at the pinned hashes; gf180: written here, checked at gate level by         `adapters/open/test_gf180_latch_map.py`, P&R not run), before `dfflibmap` as LibreLane does. (2) no `setundef -zero`         before `hilomap` (LibreLane default `SYNTH_TIE_UNDEFINED=low`). The other 19 blocks synthesize on sky130 with no             leftover internal cells and no undriven nets (Yosys 0.33, no `-dont_use`). gf180 had no latch map (open_pdks ships           none at the pinned hash), so a latch design failed on gf180. `latch_maps/gf180.v` now maps all ten `$_DLATCH_*` types        to `latq_1`, `latrnq_1` and `latsnq_1`, with pins and polarity read from the cell library (E active high, RN/SETN            active low; negative-enable and active-high reset/set go through an inverter). Checked on Yosys 0.72: a design with          every latch type maps to those cells, `hierarchy -check` and `check -assert` pass against the library's cell ports.          Not checked on the image: the installed PDK path of the maps, and that P&R keeps the cells. From LibreLane 3.0.17            source: `Checker.DisconnectedPins` is not deferred, so it aborts with no `final/`; the ladder then lowers density,           which cannot fix it. `make eval-p1` now lists non-clean runs by cause in `docs/baseline.md`. No PDK rate is measured         yet.

## Public benchmarks and 100-block growth (2026-12-11)
- [x] `eval/hdl_bench.py`: VerilogEval spec-to-RTL and RTLLM, pass@1. Reference RTL passes 153/156 and 46/50 on host
      Verilator 5.020
- [x] `eval/suites/rtl_to_gds_100.yaml`: 80 added blocks elaborate with `check -assert` on host Yosys 0.33
- [ ] `make eval-hdl ARGS=--golden` on the tool image, then the first model run; set the thresholds from it
- [ ] `make eval-100` (300 runs; needs the image). The P1 exit gate stays on the 20-block suite

## Deferred items, now built (not yet exercised on the tool image)
- [x] Temporal wrapper: `services/design/design_wf/workflow.py`, one workflow per (block, pdk), one heartbeating activity          per design-graph node (state in the LangGraph checkpointer: Postgres with `tenant_id`, else worker memory; policy call       caps apply per stage), workflow id = idempotency key. The end-to-end test needs the Temporal test server download; it        skips offline. Run a worker against `infra/k3s/temporal.yaml` before relying on it
- [x] RAG over standards for the spec agent: `agents/spec/rag.py` (BM25 over `*.md`/`*.txt` in `WL_STANDARDS_DIR`). No             standards text ships: supply the excerpts you are licensed to use. Retrieval is lexical; swap in Qdrant embeddings if        recall on your corpus is poor
- [x] Testbench gates: `TestbenchAgent(min_coverage=..., min_mutation=...)`, off by default (None). Mutation score is in           `agents/testbench/mutation.py`. Coverage needs `coverage_pct` from `simulate`; the gate fails closed without it (see         the P2 coverage wiring note in `phase-2-checklist.md`). Pick thresholds from a baseline run, not from this file
- [x] LLM cost metering: `rtl_fix.gateway.CostMeter` (LiteLLM `x-litellm-response-cost` header, else `WL_PRICE_IN_PER_MTOK`        / `WL_PRICE_OUT_PER_MTOK`). `BlockResult.cost_usd` is the metered spend; calls with no price source are counted in           `unpriced_llm_calls` and add 0.0, so treat the total as a lower bound then
- [x] Spec-to-RTL benchmark: `eval/suites/p1_spec_to_rtl.yaml` (6 cases, reference testbenches the agent never sees) and           `make eval-spec`. The golden RTL passes every reference testbench under Verilator and each reference testbench kills         >= 60% of golden-RTL mutants (`eval/test_spec_bench.py`). Six cases is a seed, not the 20-block P1 suite. `--golden`         on the tool image and the first model run are still to do
